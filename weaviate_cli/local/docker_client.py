from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.subprocess_runner import CommandResult, CommandRunner

from .inspect import (
    ContainerSummary,
    parse_container_summary,
)
from .templates import (
    COMPOSE_PROJECT_LABEL,
    MANAGED_LABEL,
    MODE_LABEL,
    SOURCE_FILE_LABEL,
)


def _default_command_runner(
    args: Sequence[str], stdin_text: str | None = None
) -> CommandResult:
    # Compose and its child processes must not reselect an ambient context
    # after startup has pinned the Docker socket on the command line.
    env = None
    if args[1:2] == ["--host"]:
        env = {**os.environ, "DOCKER_HOST": args[2]}
        env.pop("DOCKER_CONTEXT", None)
    completed = subprocess.run(
        list(args),
        env=env,
        input=stdin_text,
        capture_output=True,
        text=True,
        check=False,
    )
    return CommandResult(
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )


@dataclass(frozen=True)
class DockerClient:
    """Bind Docker commands and ownership checks to one project and daemon."""

    project: str
    runner: CommandRunner[[str | None]]
    host: str | None = None

    def pinned_to_local_host(self) -> DockerClient:
        return replace(self, host=self._local_docker_host())

    def run(
        self, args: Sequence[str], *, stdin_text: str | None = None
    ) -> CommandResult:
        try:
            if self.host is not None:
                args = [args[0], "--host", self.host, *args[1:]]
            return self.runner(args, stdin_text)
        except FileNotFoundError as exc:
            raise CLIError(
                code="DOCKER_UNAVAILABLE",
                message="Docker CLI ('docker') was not found on PATH.",
                exit_code=ExitCode.CONNECTIVITY,
                hint=(
                    "Install Docker Desktop, OrbStack, or Docker Engine and ensure "
                    "'docker' is available on PATH."
                ),
            ) from exc
        except OSError as exc:
            raise CLIError(
                code="DOCKER_UNAVAILABLE",
                message=f"Failed to execute Docker CLI: {exc}",
                exit_code=ExitCode.CONNECTIVITY,
                hint="Verify Docker is installed and accessible from this shell.",
            ) from exc

    def ensure_docker_ready(self, *, require_compose: bool = False) -> None:
        info = self.run(["docker", "info", "--format", "{{.ServerVersion}}"])
        if info.returncode != 0:
            detail = (info.stderr or info.stdout).strip().splitlines()
            first_line = detail[-1] if detail else "Docker daemon is not reachable."
            raise CLIError(
                code="DOCKER_UNAVAILABLE",
                message=f"Docker daemon is not available: {first_line}",
                exit_code=ExitCode.CONNECTIVITY,
                hint=(
                    "Start Docker Desktop, OrbStack, or the Docker daemon and ensure "
                    "this process has permission to access the Docker socket."
                ),
            )

        if require_compose:
            compose_ver = self.run(["docker", "compose", "version"])
            if compose_ver.returncode != 0:
                raise CLIError(
                    code="DOCKER_COMPOSE_UNAVAILABLE",
                    message="Docker Compose v2 ('docker compose') is not available.",
                    exit_code=ExitCode.CONNECTIVITY,
                    hint=(
                        "Install or enable the Docker Compose v2 plugin "
                        "(bundled with Docker Desktop and OrbStack)."
                    ),
                )

    def inspect_project_containers(self) -> list[ContainerSummary]:
        listed = self.run(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                f"label={COMPOSE_PROJECT_LABEL}={self.project}",
                "--format",
                "{{.ID}}",
            ]
        )
        if listed.returncode != 0:
            raise CLIError(
                code="DOCKER_ERROR",
                message=f"Failed to list local containers: {(listed.stderr or listed.stdout).strip()}",
                exit_code=ExitCode.RUNTIME,
            )
        ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
        if not ids:
            return []

        inspected = self.run(["docker", "inspect", *ids])
        if inspected.returncode != 0:
            raise CLIError(
                code="DOCKER_ERROR",
                message=f"Failed to inspect local containers: {(inspected.stderr or inspected.stdout).strip()}",
                exit_code=ExitCode.RUNTIME,
            )
        try:
            parsed = json.loads(inspected.stdout)
        except json.JSONDecodeError as exc:
            raise CLIError(
                code="DOCKER_ERROR",
                message=f"Could not parse 'docker inspect' output: {exc}",
                exit_code=ExitCode.RUNTIME,
            ) from exc

        if (
            not isinstance(parsed, list)
            or len(parsed) != len(ids)
            or not all(isinstance(item, dict) for item in parsed)
        ):
            raise CLIError("DOCKER_ERROR", "Incomplete container inspection.")
        return [parse_container_summary(item) for item in parsed]

    def find_unmanaged_containers_on_port(self, port: int) -> list[str]:
        res = self.run(
            [
                "docker",
                "ps",
                "--filter",
                f"publish={port}",
                "--format",
                '{{.Names}}\t{{.Label "com.docker.compose.project"}}',
            ]
        )
        if res.returncode != 0:
            return []
        names: list[str] = []
        for line in res.stdout.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            parts = stripped.split("\t", 1)
            cname = parts[0].strip()
            proj = parts[1].strip() if len(parts) > 1 else ""
            if cname and proj != self.project:
                names.append(cname)
        return names

    def collect_recent_logs(
        self, containers: list[ContainerSummary], *, tail: int = 25
    ) -> dict[str, str]:
        collected: dict[str, str] = {}
        for item in containers:
            res = self.run(["docker", "logs", "--tail", str(tail), item.name])
            combined = "\n".join(
                part.strip() for part in (res.stdout, res.stderr) if part.strip()
            )
            if combined:
                collected[item.service] = combined
        return collected

    def _local_docker_host(self) -> str:
        # Docker gives an explicit context precedence over DOCKER_HOST. Resolve
        # it once so a context switch cannot redirect later startup commands.
        context = os.environ.get("DOCKER_CONTEXT")
        host = os.environ.get("DOCKER_HOST")
        if context or not host:
            cmd = [
                "docker",
                "context",
                "inspect",
                "--format",
                '{{(index .Endpoints "docker").Host}}',
            ]
            if context:
                cmd.append(context)
            result = self.run(cmd)
            if result.returncode:
                raise CLIError(
                    "DOCKER_UNAVAILABLE",
                    "Cannot resolve the active Docker endpoint.",
                    exit_code=ExitCode.CONNECTIVITY,
                )
            host = result.stdout.strip()
        if not (host.startswith("unix:///") or host.startswith("npipe:////./pipe/")):
            raise CLIError(
                "NONLOCAL_DOCKER_ENDPOINT",
                "This operation requires a local Docker socket or named pipe.",
                exit_code=ExitCode.USAGE,
            )
        return host

    def run_compose_up(
        self,
        *,
        compose_file: str | None = None,
        stdin_yaml: str | None = None,
        pull: bool = False,
    ) -> None:
        cmd = ["docker", "compose", "-p", self.project, "-f", compose_file or "-"]
        if compose_file is not None:
            # Let Compose resolve interpolation, active profiles, and the implicit
            # default network. Only send ownership labels in the override file.
            config = self.run([*cmd, "config", "--format", "json"])
            if config.returncode:
                raise CLIError(
                    "INVALID_COMPOSE_FILE",
                    "Could not resolve the custom Compose configuration.",
                    exit_code=ExitCode.USAGE,
                )
            try:
                model = json.loads(config.stdout)
            except json.JSONDecodeError as exc:
                raise CLIError(
                    "DOCKER_ERROR", "Compose returned invalid configuration JSON."
                ) from exc
            labels = {MANAGED_LABEL: "true"}
            service_labels = {
                **labels,
                MODE_LABEL: "compose",
                SOURCE_FILE_LABEL: compose_file.replace("$", "$$"),
            }
            overlay = {
                "services": {
                    name: {"labels": service_labels} for name in model["services"]
                }
            }
            for kind in ("networks", "volumes"):
                overlay[kind] = {
                    name: {"labels": labels}
                    for name, spec in model.get(kind, {}).items()
                    if not spec.get("external")
                }
            stdin_yaml = json.dumps(overlay)
            cmd.extend(["-f", "-"])
        up_cmd = [*cmd, "up", "-d"]
        if pull:
            up_cmd.extend(["--pull", "always"])
        res = self.run(up_cmd, stdin_text=stdin_yaml)
        if res.returncode != 0:
            self._raise_compose_or_port_error(res)

    def _raise_compose_or_port_error(self, res: CommandResult) -> None:
        detail = (res.stderr or res.stdout).strip()
        lowered = detail.lower()
        if (
            "port is already allocated" in lowered
            or "address already in use" in lowered
        ):
            raise CLIError(
                code="PORT_IN_USE",
                message=f"Port conflict while starting local cluster: {detail}",
                exit_code=ExitCode.CONNECTIVITY,
                hint=(
                    "Stop the conflicting process or change published ports in a "
                    "custom Compose file ('weaviatectl local template > docker-compose.yml')."
                ),
            )
        raise CLIError(
            code="DOCKER_COMPOSE_FAILED",
            message=f"Failed to start local Docker stack: {detail}",
            exit_code=ExitCode.RUNTIME,
        )

    def _require_owner(self, kind: str, name: str, labels: Any) -> None:
        if (
            not isinstance(labels, dict)
            or labels.get(COMPOSE_PROJECT_LABEL) != self.project
            or labels.get(MANAGED_LABEL) != "true"
        ):
            raise CLIError(
                "LOCAL_OWNERSHIP_UNVERIFIED",
                f"Cannot verify CLI ownership of {kind} '{name}'. No resources were modified.",
                exit_code=ExitCode.NOT_FOUND,
                hint="Inspect the project manually. Unmarked legacy and unrelated resources are not adopted; clean them up manually if appropriate.",
            )

    def owned_mutation_targets(
        self, operation: Literal["start", "stop", "destroy"]
    ) -> tuple[list[ContainerSummary], dict[str, str], dict[str, str]]:
        """Verify all targets before mutation and keep the inspected daemon pinned until completion."""
        if self.host is None:
            raise RuntimeError("Ownership checks require a pinned Docker endpoint.")
        self.ensure_docker_ready(require_compose=operation == "start")
        containers = self.inspect_project_containers()
        for item in containers:
            self._require_owner("container", item.name, item.labels)
            if not re.fullmatch(r"[a-f0-9]{64}", item.id):
                raise CLIError(
                    "DOCKER_ERROR",
                    "Inspection did not return full container IDs; no resources were modified.",
                )
        if operation == "stop":
            return containers, {}, {}
        else:
            return (
                containers,
                self._owned_storage("network"),
                self._owned_storage("volume"),
            )

    def _owned_storage(self, kind: Literal["network", "volume"]) -> dict[str, str]:
        """Map verified network IDs or volume names to names for the removal receipt."""
        label_filter = f"label={COMPOSE_PROJECT_LABEL}={self.project}"
        # Network names need not be unique. Volumes have no separate Docker ID.
        listing = (
            ["--no-trunc", "--format", "{{.ID}}"]
            if kind == "network"
            else ["--format", "{{.Name}}"]
        )
        result = self.run(["docker", kind, "ls", "--filter", label_filter, *listing])
        if result.returncode != 0:
            raise CLIError(
                "DOCKER_ERROR",
                f"Failed to list local {kind}s: {(result.stderr or result.stdout).strip()}",
            )
        selected = result.stdout.splitlines()
        if not selected:
            return {}
        inspected = self.run(["docker", kind, "inspect", "--", *selected])
        if inspected.returncode:
            raise CLIError("DOCKER_ERROR", f"Could not inspect all project {kind}s.")
        resources: dict[str, str] = {}
        try:
            entries = json.loads(inspected.stdout)
        except json.JSONDecodeError as exc:
            raise CLIError("DOCKER_ERROR", f"Invalid {kind} inspection.") from exc
        if not isinstance(entries, list) or not all(
            isinstance(entry, dict) and isinstance(entry.get("Name"), str)
            for entry in entries
        ):
            raise CLIError("DOCKER_ERROR", f"Invalid {kind} inspection.")
        for entry in entries:
            name = entry["Name"]
            self._require_owner(kind, name, entry.get("Labels"))
            operand = entry.get("Id") if kind == "network" else name
            if not operand or (
                kind == "network" and not re.fullmatch(r"[a-f0-9]{64}", operand)
            ):
                raise CLIError(
                    "DOCKER_ERROR", f"Missing full {kind} identity for '{name}'."
                )
            resources[operand] = name
        if set(resources) != set(selected) or len(resources) != len(entries):
            raise CLIError("DOCKER_ERROR", f"Incomplete {kind} inspection.")
        return resources
