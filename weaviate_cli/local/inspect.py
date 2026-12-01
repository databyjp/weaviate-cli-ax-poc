from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .templates import (
    COMPOSE_CONFIG_FILES_LABEL,
    COMPOSE_SERVICE_LABEL,
    MODE_LABEL,
    SOURCE_FILE_LABEL,
    VECTORIZER_LABEL,
)


@dataclass(frozen=True, repr=False)
class ContainerSummary:
    id: str
    name: str
    service: str
    image: str
    state: str
    running: bool
    ports: dict[str, int]
    labels: dict[str, str]
    env: dict[str, str]


_DISPLAY_ENV_VALUES = frozenset(
    {
        "AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED",
        "AUTHENTICATION_APIKEY_ENABLED",
        "AUTHENTICATION_APIKEY_USERS",
        "AUTHENTICATION_DB_USERS_ENABLED",
        "AUTHORIZATION_RBAC_ENABLED",
        "CLUSTER_HOSTNAME",
        "DEFAULT_VECTORIZER_MODULE",
        "ENABLE_API_BASED_MODULES",
        "ENABLE_MODULES",
        "MCP_SERVER_ENABLED",
        "MCP_SERVER_WRITE_ACCESS_ENABLED",
    }
)


def _parse_env_list(raw_env: Any) -> dict[str, str]:
    """Parse Docker's Config.Env list (['KEY=VALUE', ...]) into a dict."""
    if not isinstance(raw_env, list):
        return {}
    parsed: dict[str, str] = {}
    for entry in raw_env:
        if not isinstance(entry, str) or "=" not in entry:
            continue
        key, value = entry.split("=", 1)
        if key:
            parsed[key] = value
    return parsed


def redact_env(env: dict[str, str]) -> dict[str, str]:
    """Show values only for known operational settings; mask all other values."""
    return {
        key: env[key] if key in _DISPLAY_ENV_VALUES else "***REDACTED***"
        for key in sorted(env)
    }


def _env_bool(env: dict[str, str], key: str) -> bool:
    return env.get(key, "").strip().lower() == "true"


def _extract_weaviate_config(
    containers: list[ContainerSummary],
) -> dict[str, Any] | None:
    """Derive a non-secret operational configuration summary from the Weaviate container env."""
    if not containers:
        return None
    primary = next(
        (c for c in containers if c.service == "weaviate"),
        next(
            (c for c in containers if "8080/tcp" in (c.ports or {})),
            containers[0],
        ),
    )
    raw_env = primary.env
    env: dict[str, str] = raw_env if isinstance(raw_env, dict) else {}

    modules_raw = env.get("ENABLE_MODULES", "")
    enable_modules = [m.strip() for m in modules_raw.split(",") if m.strip()]
    default_vec = env.get("DEFAULT_VECTORIZER_MODULE", "").strip() or None

    return {
        "anonymous_access": _env_bool(env, "AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED"),
        "apikey_auth": _env_bool(env, "AUTHENTICATION_APIKEY_ENABLED"),
        "db_users": _env_bool(env, "AUTHENTICATION_DB_USERS_ENABLED"),
        "rbac": _env_bool(env, "AUTHORIZATION_RBAC_ENABLED"),
        "mcp_enabled": _env_bool(env, "MCP_SERVER_ENABLED"),
        "mcp_write_access": _env_bool(env, "MCP_SERVER_WRITE_ACCESS_ENABLED"),
        "api_based_modules": _env_bool(env, "ENABLE_API_BASED_MODULES"),
        "default_vectorizer": default_vec,
        "enable_modules": enable_modules,
    }


def parse_container_summary(raw: dict[str, Any]) -> ContainerSummary:
    raw_config = raw.get("Config")
    config: dict[str, Any] = raw_config if isinstance(raw_config, dict) else {}
    raw_labels = config.get("Labels")
    labels: dict[str, Any] = raw_labels if isinstance(raw_labels, dict) else {}
    raw_state = raw.get("State")
    state_obj: dict[str, Any] = raw_state if isinstance(raw_state, dict) else {}
    raw_net = raw.get("NetworkSettings")
    net_obj: dict[str, Any] = raw_net if isinstance(raw_net, dict) else {}
    raw_ports = net_obj.get("Ports")
    ports_raw: dict[str, Any] = raw_ports if isinstance(raw_ports, dict) else {}

    published_ports: dict[str, int] = {}
    for container_port, bindings in ports_raw.items():
        if isinstance(bindings, list) and bindings:
            first = bindings[0]
            if isinstance(first, dict) and first.get("HostPort"):
                try:
                    published_ports[str(container_port)] = int(first["HostPort"])
                except (TypeError, ValueError):
                    pass

    raw_name = str(raw.get("Name") or "").lstrip("/")
    service = str(labels.get(COMPOSE_SERVICE_LABEL) or raw_name)
    full_id = str(raw.get("Id") or "")

    return ContainerSummary(
        id=full_id,
        name=raw_name,
        service=service,
        image=str(config.get("Image") or ""),
        state=str(state_obj.get("Status") or "unknown"),
        running=bool(state_obj.get("Running", False)),
        ports=published_ports,
        labels={str(k): str(v) for k, v in labels.items()},
        env=_parse_env_list(config.get("Env")),
    )


def _extract_primary_ports(
    containers: list[ContainerSummary],
) -> tuple[int | None, int | None]:
    """Locate mapped host HTTP (8080/tcp) and gRPC (50051/tcp) ports."""
    ordered = sorted(
        containers,
        key=lambda c: (0 if c.service == "weaviate" else 1, c.name),
    )
    http_port: int | None = None
    grpc_port: int | None = None
    for item in ordered:
        ports = item.ports or {}
        if http_port is None and "8080/tcp" in ports:
            http_port = int(ports["8080/tcp"])
        if grpc_port is None and "50051/tcp" in ports:
            grpc_port = int(ports["50051/tcp"])
    return http_port, grpc_port


def _extract_project_metadata(containers: list[ContainerSummary]) -> dict[str, Any]:
    mode = "compose"
    vectorizer: str | None = None
    compose_file: str | None = None

    for item in containers:
        labels = item.labels or {}
        if labels.get(MODE_LABEL) == "default":
            mode = "default"
        if labels.get(VECTORIZER_LABEL):
            vectorizer = labels[VECTORIZER_LABEL]
        cfg = labels.get(SOURCE_FILE_LABEL) or labels.get(COMPOSE_CONFIG_FILES_LABEL)
        if cfg and cfg != "-" and compose_file is None:
            compose_file = cfg

    if mode == "compose":
        # Infer whether a transformers sidecar is part of the custom stack.
        has_vectorizer = any(
            c.service == "vectorizer" or "transformers-inference" in str(c.image)
            for c in containers
        )
        vectorizer = "transformers" if has_vectorizer else "custom"
    else:
        compose_file = None

    return {
        "mode": mode,
        "vectorizer": vectorizer,
        "compose_file": compose_file,
    }


def _aggregate_state(containers: list[ContainerSummary]) -> str:
    if not containers:
        return "not_created"
    running_count = sum(1 for c in containers if c.running)
    if running_count == len(containers):
        return "running"
    if running_count == 0:
        return "stopped"
    return "degraded"


def _public_service_view(
    container: ContainerSummary, *, show_env: bool = False
) -> dict[str, Any]:
    view: dict[str, Any] = {
        "service": container.service,
        "container": container.name,
        "image": container.image,
        "state": container.state,
        "ports": container.ports,
    }
    if show_env:
        raw_env = container.env
        view["env"] = redact_env(raw_env if isinstance(raw_env, dict) else {})
    return view
