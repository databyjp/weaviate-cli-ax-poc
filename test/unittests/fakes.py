"""In-memory command runners for unit tests; importing this module needs no SDK."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from weaviate.rbac.models import Role
    from weaviate.users.users import UserDB

from weaviate_cli.local.templates import (
    COMPOSE_PROJECT_LABEL,
    COMPOSE_SERVICE_LABEL,
    LOCAL_PROJECT_NAME,
    MANAGED_LABEL,
    MODE_LABEL,
    SOURCE_FILE_LABEL,
    VECTORIZER_LABEL,
    WEAVIATE_LATEST_IMAGE,
)
from weaviate_cli.subprocess_runner import CommandResult


def make_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def wcloud_ok(data: Any) -> CommandResult:
    return CommandResult(0, json.dumps({"data": data}), "")


def wcloud_error(
    rc: int, code: str, message: str, *, details: dict | None = None
) -> CommandResult:
    error = {"code": code, "message": message, "details": details}
    return CommandResult(rc, json.dumps({"error": error}), "")


@dataclass
class FakeWcloud:
    """Route wcloud commands by noun and action; retain full argv for assertions."""

    routes: dict[
        tuple[str, str], CommandResult | Callable[[Sequence[str]], CommandResult]
    ]
    logged_in: bool = True
    calls: list[list[str]] = field(default_factory=list, init=False)

    def __call__(self, args: Sequence[str]) -> CommandResult:
        self.calls.append(list(args))
        _, noun, action, *_ = args
        route = self.routes.get((noun, action))
        if route is not None:
            return route(args) if callable(route) else route
        if (noun, action) == ("auth", "whoami"):
            if self.logged_in:
                return wcloud_ok({"user_id": "u1", "email": "dev@example.com"})
            return wcloud_error(3, "auth_required", "not logged in")
        raise AssertionError(f"Unexpected wcloud call: {args}")


def fake_named_vector(
    index_type: str = "hnsw", vectorizer: str | None = None
) -> SimpleNamespace:
    return SimpleNamespace(
        vector_index_config=SimpleNamespace(vector_index_type=lambda: index_type),
        vectorizer=SimpleNamespace(vectorizer=vectorizer),
    )


def fake_collection_config(
    *,
    properties: Sequence = (),
    references: Sequence = (),
    vectorizer: str | None = None,
    vector_config: dict | None = None,
    vector_index_type: str | None = None,
    mt_enabled: bool = False,
    factor: int = 1,
) -> SimpleNamespace:
    return SimpleNamespace(
        properties=list(properties),
        references=list(references),
        vectorizer=vectorizer,
        vector_config=vector_config,
        vector_index_type=vector_index_type,
        multi_tenancy_config=SimpleNamespace(enabled=mt_enabled),
        replication_config=SimpleNamespace(factor=factor),
    )


def make_role(name: str = "custom", **permission_families: list) -> Role:
    from weaviate.rbac.models import Role

    defaults = {
        f"{family}_permissions": []
        for family in [
            "alias",
            "cluster",
            "collections",
            "data",
            "roles",
            "users",
            "backups",
            "mcp",
            "nodes",
            "tenants",
            "replicate",
            "groups",
        ]
    }
    return Role(name=name, **{**defaults, **permission_families})


def make_db_user(
    user_id: str = "reader",
    *,
    role_names: Sequence[str] = (),
    active: bool = True,
    **audit: Any,
) -> UserDB:
    from weaviate.rbac.models import UserTypes
    from weaviate.users.users import UserDB

    return UserDB(
        user_id=user_id,
        role_names=list(role_names),
        user_type=UserTypes.DB_DYNAMIC,
        active=active,
        **audit,
    )


_PROJECT_FILTER = f"label={COMPOSE_PROJECT_LABEL}={LOCAL_PROJECT_NAME}"


def container_entry(
    name: str = "db",
    *,
    service: str = "weaviate",
    image: str = WEAVIATE_LATEST_IMAGE,
    running: bool = True,
    http_port: int | None = 8080,
    grpc_port: int | None = 50051,
    mode: str = "default",
    vectorizer: str = "transformers",
    compose_file: str | None = None,
    env: Sequence[str] = (),
) -> dict[str, Any]:
    """Build a docker inspect record with the given live port bindings and labels."""
    labels = {
        COMPOSE_PROJECT_LABEL: LOCAL_PROJECT_NAME,
        COMPOSE_SERVICE_LABEL: service,
        MANAGED_LABEL: "true",
        MODE_LABEL: mode,
    }
    if mode == "default":
        labels[VECTORIZER_LABEL] = vectorizer
    if compose_file is not None:
        labels[SOURCE_FILE_LABEL] = compose_file
    ports = {
        port: [{"HostIp": "127.0.0.1", "HostPort": str(host)}]
        for port, host in (("8080/tcp", http_port), ("50051/tcp", grpc_port))
        if host is not None
    }
    return {
        "Id": hashlib.sha256(name.encode()).hexdigest(),
        "Name": f"/{name}",
        "Config": {"Image": image, "Labels": labels, "Env": list(env)},
        "State": {"Status": "running" if running else "exited", "Running": running},
        "NetworkSettings": {"Ports": ports},
    }


@dataclass
class FakeDocker:
    """Serve DockerClient's project inventory; reject unexpected commands and hosts.

    Calls retain the original argv and stdin. The hook receives the command after
    host selection so a test can change inventory between lifecycle operations.
    """

    containers: list[dict[str, Any]] = field(default_factory=list)
    networks: list[dict[str, Any]] = field(default_factory=list)
    volumes: list[dict[str, Any]] = field(default_factory=list)
    cached_images: set[str] = field(default_factory=set)
    published_ports: dict[int, str] = field(default_factory=dict)
    compose_config_output: str | None = None
    logs: dict[str, str] = field(default_factory=dict)
    failures: dict[tuple[str, ...], CommandResult] = field(default_factory=dict)
    docker_version: str = "29.5.2"
    compose_version: str = "Docker Compose version 5.6.0"
    remote_host: str = "unix:///fixture/docker.sock"
    on_call: Callable[[list[str]], None] | None = None
    calls: list[tuple[list[str], str | None]] = field(default_factory=list, init=False)
    last_compose_stdin: str | None = field(default=None, init=False)

    mutations: list[list[str]] = field(default_factory=list, init=False)

    def __call__(self, args: Sequence[str], stdin_text: str | None) -> CommandResult:
        self.calls.append((list(args), stdin_text))
        binary, *command = args
        assert binary == "docker"
        if command[:2] == ["context", "inspect"]:
            return CommandResult(0, self.remote_host, "")
        if command[0] == "--host":
            _, host, *command = command
            assert host == self.remote_host
        if any(token in command for token in ("up", "rm", "start", "stop", "pull")):
            assert args[1] == "--host", f"Unpinned Docker mutation: {command}"
            self.mutations.append(command)
        if self.on_call is not None:
            self.on_call(command)
        for prefix, failure in self.failures.items():
            if tuple(command[: len(prefix)]) == prefix:
                return failure
        if command[0] in ("network", "volume"):
            return self._storage(command)
        return self._run(command, stdin_text)

    def _run(self, command: list[str], stdin_text: str | None) -> CommandResult:
        match command:
            case ["info", "--format", "{{.ServerVersion}}"]:
                output = self.docker_version
            case ["compose", "version"]:
                output = self.compose_version
            case ["ps", "-a", "--filter", str(label), "--format", "{{.ID}}"] if (
                label == _PROJECT_FILTER
            ):
                output = "\n".join(c["Id"] for c in self.containers)
            case ["ps", "--filter", str(port), "--format", _] if port.startswith(
                "publish="
            ):
                output = self.published_ports.get(
                    int(port.removeprefix("publish=")), ""
                )
            case ["inspect", *ids]:
                output = json.dumps([c for c in self.containers if c["Id"] in ids])
            case ["image", "inspect", image]:
                return CommandResult(0 if image in self.cached_images else 1, "", "")
            case ["pull", image]:
                self.cached_images.add(image)
                output = ""
            case ["compose", "-p", str(project), *options] if (
                project == LOCAL_PROJECT_NAME
            ):
                if "up" in options:
                    self.last_compose_stdin = stdin_text
                    output = ""
                else:
                    assert (
                        "config" in options and self.compose_config_output is not None
                    )
                    output = self.compose_config_output
            case ["logs", "--tail", _, name]:
                output = self.logs[name]
            case [op, *ids] if op in ("start", "stop"):
                for item in self.containers:
                    if item["Id"] in ids:
                        item["State"] = {
                            "Running": op == "start",
                            "Status": "running" if op == "start" else "exited",
                        }
                output = ""
            case ["rm", "-f", *ids]:
                self.containers[:] = [c for c in self.containers if c["Id"] not in ids]
                output = ""
            case _:
                raise AssertionError(f"Unexpected Docker command: {command}")
        return CommandResult(0, output, "")

    def _storage(self, command: list[str]) -> CommandResult:
        kind, *args = command
        items, key = (
            (self.networks, "Id") if kind == "network" else (self.volumes, "Name")
        )
        match args:
            case ["ls", "--filter", str(label), *options] if label == _PROJECT_FILTER:
                expected = (
                    ["--no-trunc", "--format", "{{.ID}}"]
                    if kind == "network"
                    else ["--format", "{{.Name}}"]
                )
                assert options == expected
                output = "\n".join(item[key] for item in items)
            case ["inspect", "--", *ids]:
                output = json.dumps([item for item in items if item[key] in ids])
            case ["rm", "--", *ids]:
                items[:] = [item for item in items if item[key] not in ids]
                output = ""
            case _:
                raise AssertionError(f"Unexpected Docker storage command: {command}")
        return CommandResult(0, output, "")
