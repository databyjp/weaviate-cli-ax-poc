from __future__ import annotations

import socket
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import httpx

from weaviate_cli.errors import (
    CLIError,
    ExitCode,
    is_permission_denied_socket_error,
)
from weaviate_cli.managers.status_manager import McpProbeFn, probe_mcp_endpoint
from weaviate_cli.subprocess_runner import CommandRunner

from .docker_client import DockerClient, _default_command_runner
from .inspect import (
    ContainerSummary,
    _aggregate_state,
    _extract_primary_ports,
    _extract_project_metadata,
    _extract_weaviate_config,
    _public_service_view,
)
from .templates import (
    DEFAULT_GRPC_PORT,
    DEFAULT_HTTP_PORT,
    DEFAULT_POLL_INTERVAL_SECONDS,
    DEFAULT_READY_TIMEOUT_SECONDS,
    LOCAL_PROJECT_NAME,
    TRANSFORMERS_IMAGE,
    WEAVIATE_LATEST_IMAGE,
    VectorizerMode,
    render_default_compose_yaml,
)

PortChecker = Callable[[int], bool]
HttpReadyChecker = Callable[[str], int | None]
ProgressCallback = Callable[[str], None]


def _default_port_in_use(port: int) -> bool:
    """Return True if something is already listening on or bound to 127.0.0.1:<port>."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.25)
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            return True
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as binder:
        try:
            binder.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


def _default_http_ready_checker(url: str) -> int | None:
    try:
        response = httpx.get(url, timeout=2.0)
        return response.status_code
    except httpx.HTTPError as exc:
        if is_permission_denied_socket_error(exc):
            raise PermissionError(str(exc)) from exc
        return None


class LocalManager:
    """Manage one local Compose project; each mutation pins its own Docker client."""

    def __init__(
        self,
        *,
        project: str = LOCAL_PROJECT_NAME,
        runner: CommandRunner[[str | None]] | None = None,
        port_checker: PortChecker | None = None,
        http_ready_checker: HttpReadyChecker | None = None,
        mcp_probe: McpProbeFn | None = None,
        progress_callback: ProgressCallback | None = None,
        ready_timeout: float = DEFAULT_READY_TIMEOUT_SECONDS,
        poll_interval: float = DEFAULT_POLL_INTERVAL_SECONDS,
        sleep_fn: Callable[[float], None] = time.sleep,
        monotonic_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.project = project
        self._docker = DockerClient(
            project, _default_command_runner if runner is None else runner
        )
        self._port_checker: PortChecker = (
            _default_port_in_use if port_checker is None else port_checker
        )
        self._http_ready_checker: HttpReadyChecker = (
            _default_http_ready_checker
            if http_ready_checker is None
            else http_ready_checker
        )
        self._mcp_probe: McpProbeFn = (
            probe_mcp_endpoint if mcp_probe is None else mcp_probe
        )
        self._progress: ProgressCallback | None = progress_callback
        self.ready_timeout = ready_timeout
        self.poll_interval = poll_interval
        self._sleep = sleep_fn
        self._monotonic = monotonic_fn

    def _emit_progress(self, message: str) -> None:
        if self._progress is not None:
            self._progress(message)

    def _check_default_ports_available(self, docker: DockerClient) -> None:
        for label, port in (
            ("HTTP", DEFAULT_HTTP_PORT),
            ("gRPC", DEFAULT_GRPC_PORT),
        ):
            unmanaged = docker.find_unmanaged_containers_on_port(port)
            if unmanaged or self._port_checker(port):
                owner = (
                    f"Docker container '{', '.join(unmanaged)}'"
                    if unmanaged
                    else "another process"
                )
                raise CLIError(
                    code="PORT_IN_USE",
                    message=(
                        f"{label} port {port} on 127.0.0.1 is already in use by {owner} "
                        f"(not managed by 'weaviatectl local')."
                    ),
                    exit_code=ExitCode.CONNECTIVITY,
                    hint=(
                        f"Stop {owner}, or generate a custom Compose file with different "
                        "ports via 'weaviatectl local template > docker-compose.yml' and "
                        "start it with 'weaviatectl local start --compose-file docker-compose.yml'."
                    ),
                    details={
                        "port": port,
                        "unmanaged_containers": unmanaged,
                    },
                )

    def _default_images(self, vectorizer: VectorizerMode) -> list[tuple[str, str]]:
        images: list[tuple[str, str]] = [
            (WEAVIATE_LATEST_IMAGE, "~150 MB"),
        ]
        if vectorizer == "transformers":
            images.append((TRANSFORMERS_IMAGE, "~1.2 GB"))
        return images

    def _ensure_images_pulled(
        self,
        docker: DockerClient,
        images: Sequence[tuple[str, str]],
        *,
        force_pull: bool = False,
    ) -> None:
        for image, size_hint in images:
            if not force_pull:
                inspect = docker.run(["docker", "image", "inspect", image])
                if inspect.returncode == 0:
                    continue
                suffix = f" ({size_hint}, one-time download)" if size_hint else ""
                self._emit_progress(f"Pulling {image}{suffix}...")
            else:
                self._emit_progress(f"Pulling latest {image}...")
            pulled = docker.run(["docker", "pull", image])
            if pulled.returncode != 0:
                detail = (pulled.stderr or pulled.stdout).strip()
                raise CLIError(
                    code="IMAGE_PULL_FAILED",
                    message=f"Failed to pull Docker image '{image}': {detail}",
                    exit_code=ExitCode.CONNECTIVITY,
                    hint="Verify network access to cr.weaviate.io and Docker registry settings.",
                )

    @staticmethod
    def _check_startup_state(
        docker: DockerClient, containers: list[ContainerSummary]
    ) -> None:
        primary = [c for c in containers if c.service == "weaviate"] or containers
        if primary and all(not c.running for c in primary):
            logs = docker.collect_recent_logs(containers)
            raise CLIError(
                code="LOCAL_STARTUP_FAILED",
                message="Local Weaviate container exited before becoming ready.",
                exit_code=ExitCode.CONNECTIVITY,
                hint="Inspect startup errors with 'weaviatectl local logs'.",
                details={"logs": logs} if logs else None,
            )

    def _wait_for_ready(self, docker: DockerClient, http_port: int) -> None:
        ready_url = f"http://127.0.0.1:{http_port}/v1/.well-known/ready"
        deadline = self._monotonic() + self.ready_timeout
        while True:
            try:
                status_code = self._http_ready_checker(ready_url)
            except PermissionError as exc:
                raise CLIError(
                    code="LOCAL_READY_PROBE_BLOCKED",
                    message=(
                        f"Local Weaviate containers started, but probing {ready_url} "
                        "failed with Operation not permitted."
                    ),
                    exit_code=ExitCode.CONNECTIVITY,
                    hint=(
                        "The OS denied opening a local network connection. Check "
                        "firewall settings, or if running inside a restricted shell "
                        "or agent sandbox, allow localhost network access or verify "
                        "readiness outside the sandbox."
                    ),
                ) from exc
            if status_code == 200:
                return

            containers = docker.inspect_project_containers()
            self._check_startup_state(docker, containers)

            if self._monotonic() >= deadline:
                logs = docker.collect_recent_logs(containers)
                raise CLIError(
                    code="LOCAL_STARTUP_TIMEOUT",
                    message=(
                        f"Timed out after {int(self.ready_timeout)}s waiting for "
                        f"{ready_url} to report ready."
                    ),
                    exit_code=ExitCode.CONNECTIVITY,
                    hint=(
                        "Check startup progress with 'weaviatectl local logs' or "
                        "'weaviatectl local status'."
                    ),
                    details={"logs": logs} if logs else None,
                )

            self._sleep(self.poll_interval)

    def _build_status_payload(
        self,
        docker: DockerClient,
        containers: list[ContainerSummary],
        *,
        action: str | None = None,
        check_unmanaged_port: bool = False,
        show_env: bool = False,
    ) -> dict[str, Any]:
        warnings: list[str] = []
        state = _aggregate_state(containers)
        if not containers:
            if check_unmanaged_port:
                unmanaged = docker.find_unmanaged_containers_on_port(DEFAULT_HTTP_PORT)
                if unmanaged or self._port_checker(DEFAULT_HTTP_PORT):
                    owner = (
                        f"Docker container '{', '.join(unmanaged)}'"
                        if unmanaged
                        else "another process"
                    )
                    warnings.append(
                        f"No weaviatectl-managed local cluster exists, but {owner} is "
                        f"listening on 127.0.0.1:{DEFAULT_HTTP_PORT}."
                    )
            payload: dict[str, Any] = {
                "project": self.project,
                "state": "not_created",
                "mode": None,
                "vectorizer": None,
                "compose_file": None,
                "url": None,
                "grpc_url": None,
                "ready": False,
                "mcp": None,
                "config": None,
                "services": [],
                "warnings": warnings,
            }
            if action is not None:
                payload["action"] = action
            return payload

        meta = _extract_project_metadata(containers)
        http_port, grpc_port = _extract_primary_ports(containers)
        url = f"http://127.0.0.1:{http_port}" if http_port is not None else None
        grpc_url = f"127.0.0.1:{grpc_port}" if grpc_port is not None else None

        ready = False
        mcp_info: dict[str, Any] | None = None
        if state == "running" and url is not None:
            try:
                ready = self._http_ready_checker(f"{url}/v1/.well-known/ready") == 200
            except PermissionError:
                ready = False
                warnings.append(
                    f"Could not probe {url}/v1/.well-known/ready (Operation not permitted). "
                    "The container is running, but this process was not allowed to open a "
                    "local network connection; check firewall or sandbox network permissions."
                )
            if ready:
                mcp_info = self._mcp_probe(url, None)

        payload = {
            "project": self.project,
            "state": state,
            "mode": meta["mode"],
            "vectorizer": meta["vectorizer"],
            "compose_file": meta["compose_file"],
            "url": url,
            "grpc_url": grpc_url,
            "ready": ready,
            "mcp": mcp_info,
            "config": _extract_weaviate_config(containers),
            "services": [
                _public_service_view(c, show_env=show_env) for c in containers
            ],
            "warnings": warnings,
        }
        if action is not None:
            payload["action"] = action
        return payload

    def start(
        self,
        *,
        vectorizer: VectorizerMode = "transformers",
        compose_file: str | None = None,
        pull: bool = False,
    ) -> dict[str, Any]:
        """Start the local Weaviate stack (default mode or custom Compose file)."""
        resolved_compose: str | None = None
        if compose_file is not None:
            path = Path(compose_file)
            if not path.is_file():
                raise CLIError(
                    code="COMPOSE_FILE_NOT_FOUND",
                    message=f"Compose file '{compose_file}' does not exist.",
                    exit_code=ExitCode.USAGE,
                    hint="Generate a starter Compose file with 'weaviatectl local template > docker-compose.yml'.",
                )
            resolved_compose = str(path.resolve())

        docker = self._docker.pinned_to_local_host()
        containers, _, _ = docker.owned_mutation_targets("start")
        return self._start_on_local_host(
            docker, vectorizer, resolved_compose, containers, pull=pull
        )

    def _validate_existing_stack(
        self,
        existing: list[ContainerSummary],
        vectorizer: VectorizerMode,
        resolved_compose: str | None,
    ) -> str:
        meta = _extract_project_metadata(existing)
        requested_mode = "compose" if resolved_compose is not None else "default"

        if meta["mode"] != requested_mode:
            raise CLIError(
                code="LOCAL_CONFIG_MISMATCH",
                message=(
                    f"Local cluster already exists in '{meta['mode']}' mode, "
                    f"cannot start in '{requested_mode}' mode."
                ),
                exit_code=ExitCode.NOT_FOUND,
                hint="Check 'weaviatectl local status' and resume with the existing stack's vectorizer or original Compose file.",
            )

        if requested_mode == "default" and meta["vectorizer"] != vectorizer:
            raise CLIError(
                code="LOCAL_CONFIG_MISMATCH",
                message=(
                    f"Local cluster already exists with vectorizer='{meta['vectorizer']}', "
                    f"cannot start with vectorizer='{vectorizer}'."
                ),
                exit_code=ExitCode.NOT_FOUND,
                hint=f"Resume the existing stack with --vectorizer {meta['vectorizer']}.",
            )

        if (
            requested_mode == "compose"
            and meta["compose_file"]
            and resolved_compose
            and str(Path(meta["compose_file"]).resolve()) != resolved_compose
        ):
            raise CLIError(
                code="LOCAL_CONFIG_MISMATCH",
                message=(
                    f"Local cluster was created from '{meta['compose_file']}', "
                    f"cannot start from '{resolved_compose}'."
                ),
                exit_code=ExitCode.NOT_FOUND,
                hint="Resume the existing stack with --compose-file pointing to its original Compose file.",
            )

        return requested_mode

    def _start_default_stack(
        self,
        docker: DockerClient,
        vectorizer: VectorizerMode,
        *,
        pull: bool,
    ) -> None:
        self._ensure_images_pulled(
            docker, self._default_images(vectorizer), force_pull=pull
        )
        yaml_body = render_default_compose_yaml(vectorizer=vectorizer)
        self._emit_progress("Starting local Weaviate cluster...")
        docker.run_compose_up(stdin_yaml=yaml_body)

    def _start_on_local_host(
        self,
        docker: DockerClient,
        vectorizer: VectorizerMode,
        resolved_compose: str | None,
        existing: list[ContainerSummary],
        *,
        pull: bool = False,
    ) -> dict[str, Any]:
        action = "created"

        if existing:
            requested_mode = self._validate_existing_stack(
                existing, vectorizer, resolved_compose
            )
            state = _aggregate_state(existing)
            if requested_mode == "default" and not pull:
                if state == "running":
                    return self._build_status_payload(
                        docker, existing, action="already_running"
                    )
                # Running siblings may already own the published ports. Docker
                # checks for conflicts when binding the stopped services.
                stopped = [c.id for c in existing if not c.running]
                started = docker.run(["docker", "start", *stopped])
                if started.returncode != 0:
                    docker._raise_compose_or_port_error(started)
                action = "started"
            elif requested_mode == "default":
                self._start_default_stack(docker, vectorizer, pull=True)
                action = "updated" if state == "running" else "started"
            else:
                assert resolved_compose is not None
                docker.run_compose_up(compose_file=resolved_compose, pull=pull)
                action = "updated" if state == "running" else "started"
        else:
            if resolved_compose is None:
                self._check_default_ports_available(docker)
                self._start_default_stack(docker, vectorizer, pull=pull)
            else:
                self._emit_progress(
                    f"Starting local Weaviate stack from '{resolved_compose}'..."
                )
                docker.run_compose_up(compose_file=resolved_compose, pull=pull)

        containers = docker.inspect_project_containers()
        # An exited container can lose its published ports before the first probe.
        self._check_startup_state(docker, containers)
        http_port, _ = _extract_primary_ports(containers)
        if http_port is not None:
            self._wait_for_ready(docker, http_port)

        return self._build_status_payload(docker, containers, action=action)

    def status(self, *, show_env: bool = False) -> dict[str, Any]:
        """Inspect status of the managed local Weaviate stack."""
        docker = self._docker
        docker.ensure_docker_ready(require_compose=False)
        containers = docker.inspect_project_containers()
        return self._build_status_payload(
            docker, containers, check_unmanaged_port=True, show_env=show_env
        )

    def stop(self) -> dict[str, Any]:
        """Stop managed local containers while preserving persistent volumes."""
        docker = self._docker.pinned_to_local_host()
        containers, _, _ = docker.owned_mutation_targets("stop")
        return self._stop_containers(docker, containers)

    def _stop_containers(
        self, docker: DockerClient, containers: list[ContainerSummary]
    ) -> dict[str, Any]:
        if not containers:
            raise CLIError(
                code="LOCAL_NOT_FOUND",
                message="No weaviatectl-managed local cluster exists.",
                exit_code=ExitCode.NOT_FOUND,
                hint=(
                    "Start one with 'weaviatectl local start'. "
                    "External Weaviate containers are never modified."
                ),
            )

        running = [c for c in containers if c.running]
        if not running:
            return {
                "project": self.project,
                "state": "stopped",
                "action": "already_stopped",
                "stopped_services": [],
            }

        res = docker.run(["docker", "stop", *(c.id for c in running)])
        if res.returncode != 0:
            raise CLIError(
                code="DOCKER_ERROR",
                message=f"Failed to stop local containers: {(res.stderr or res.stdout).strip()}",
                exit_code=ExitCode.RUNTIME,
            )
        return {
            "project": self.project,
            "state": "stopped",
            "action": "stopped",
            "stopped_services": [c.service for c in running],
        }

    def logs(self, *, service: str = "weaviate", tail: int = 100) -> dict[str, Any]:
        """Return recent container logs for a service in the managed local stack."""
        docker = self._docker
        docker.ensure_docker_ready(require_compose=False)
        containers = docker.inspect_project_containers()
        if not containers:
            raise CLIError(
                code="LOCAL_NOT_FOUND",
                message="No weaviatectl-managed local cluster exists.",
                exit_code=ExitCode.NOT_FOUND,
                hint="Start one with 'weaviatectl local start'.",
            )

        target = next((c for c in containers if c.service == service), None)
        if target is None:
            available = ", ".join(sorted(c.service for c in containers))
            raise CLIError(
                code="LOCAL_SERVICE_NOT_FOUND",
                message=f"Service '{service}' was not found in the local cluster.",
                exit_code=ExitCode.NOT_FOUND,
                hint=f"Available services: {available}.",
            )

        res = docker.run(["docker", "logs", "--tail", str(tail), target.name])
        if res.returncode != 0:
            raise CLIError(
                code="DOCKER_ERROR",
                message=f"Failed to fetch logs for '{service}': {(res.stderr or res.stdout).strip()}",
                exit_code=ExitCode.RUNTIME,
            )
        parts = [p for p in (res.stdout, res.stderr) if p]
        combined = "\n".join(p.rstrip("\n") for p in parts)
        return {
            "project": self.project,
            "service": target.service,
            "container": target.name,
            "tail": tail,
            "logs": combined,
        }

    def destroy(self) -> dict[str, Any]:
        """Remove the owned project, refusing all removal if any ownership check fails."""
        docker = self._docker.pinned_to_local_host()
        targets = docker.owned_mutation_targets("destroy")
        return self._destroy_on_local_host(docker, *targets)

    def _destroy_on_local_host(
        self,
        docker: DockerClient,
        containers: list[ContainerSummary],
        networks: dict[str, str],
        volumes: dict[str, str],
    ) -> dict[str, Any]:
        if not containers and not networks and not volumes:
            warnings: list[str] = []
            unmanaged = docker.find_unmanaged_containers_on_port(DEFAULT_HTTP_PORT)
            if unmanaged:
                warnings.append(
                    f"External container '{', '.join(unmanaged)}' on port "
                    f"{DEFAULT_HTTP_PORT} is not managed by weaviatectl and was not modified."
                )
            return {
                "project": self.project,
                "destroyed": False,
                "already_absent": True,
                "removed_containers": [],
                "removed_networks": [],
                "removed_volumes": [],
                "warnings": warnings,
            }

        removed_containers: list[str] = []
        if containers:
            cnames = [c.name for c in containers]
            ids = [c.id for c in containers]
            rm_res = docker.run(["docker", "rm", "-f", *ids])
            if rm_res.returncode != 0:
                raise CLIError(
                    code="DOCKER_ERROR",
                    message=f"Failed to remove local containers: {(rm_res.stderr or rm_res.stdout).strip()}",
                    exit_code=ExitCode.RUNTIME,
                )
            removed_containers = cnames

        removed_networks: list[str] = []
        if networks:
            net_res = docker.run(["docker", "network", "rm", "--", *networks])
            if net_res.returncode != 0:
                raise CLIError(
                    "DOCKER_ERROR",
                    f"Failed to remove local networks: {(net_res.stderr or net_res.stdout).strip()}",
                )
            removed_networks = list(networks.values())

        removed_volumes: list[str] = []
        if volumes:
            vol_res = docker.run(["docker", "volume", "rm", "--", *volumes])
            if vol_res.returncode != 0:
                raise CLIError(
                    code="DOCKER_ERROR",
                    message=f"Failed to remove local volumes: {(vol_res.stderr or vol_res.stdout).strip()}",
                    exit_code=ExitCode.RUNTIME,
                )
            removed_volumes = list(volumes.values())

        return {
            "project": self.project,
            "destroyed": True,
            "already_absent": False,
            "removed_containers": removed_containers,
            "removed_networks": removed_networks,
            "removed_volumes": removed_volumes,
            "warnings": [],
        }
