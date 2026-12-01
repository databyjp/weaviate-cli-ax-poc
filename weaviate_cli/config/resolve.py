from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.endpoint import Endpoint, parse_endpoint

_LOOKALIKE_ENV_KEYS: frozenset[str] = frozenset(
    {
        "WEAVIATE_CLOUD_URL",
        "WEAVIATE_CLOUD_API_KEY",
        "WCD_URL",
        "WCD_API_KEY",
        "WCS_URL",
        "WCS_API_KEY",
    }
)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _parse_rest(config: dict[str, Any]) -> Endpoint:
    return parse_endpoint(
        config.get("host", "localhost"),
        configured_port=config.get("http_port"),
    )


def _apply_url_override(config: dict[str, Any], raw_url: str) -> None:
    try:
        previous = _parse_rest(config)
        current = parse_endpoint(raw_url)
        same_origin = previous.origin == current.origin
        same_target = same_origin and previous.path == current.path
    except CLIError:
        # An invalid intermediate endpoint cannot establish ownership of credentials.
        # The winning endpoint is validated after all overrides have been applied.
        same_origin = same_target = False
    config["host"] = raw_url.rstrip("/")
    config.pop("http_port", None)
    # A path change also resets any explicitly configured gRPC peer below.
    if not same_origin or (
        not same_target and ("grpc_host" in config or "grpc_port" in config)
    ):
        config.pop("auth", None)
        config.pop("headers", None)
    if not same_target:
        config.pop("grpc_host", None)
        config.pop("grpc_port", None)


def _apply_grpc_override(config: dict[str, Any], raw_url: str) -> None:
    # Later layers can supply fresh auth for the new peer, just as for REST.
    try:
        previous = _resolve_grpc_details(config, _parse_rest(config))
    except CLIError:
        previous = None
    config["grpc_host"] = raw_url
    config.pop("grpc_port", None)
    try:
        current = _resolve_grpc_details(config, _parse_rest(config))
    except CLIError:
        current = None  # A higher-precedence endpoint may still replace this one.
    if previous is None or current is None or previous.origin != current.origin:
        config.pop("auth", None)
        config.pop("headers", None)


def _resolve_grpc_details(config: dict[str, Any], rest: Endpoint) -> Endpoint:
    """Resolve effective gRPC host, port, and TLS mode without network calls."""
    grpc_host = config.get("grpc_host")
    configured_port = config.get("grpc_port")
    if grpc_host is None:
        host = rest.host
        if rest.cloud:
            ident, _, domain = host.partition(".")
            host = (
                f"{ident}.grpc.{domain}"
                if host.endswith(".weaviate.network")
                else f"grpc-{host}"
            )
        grpc_host = f"[{host}]" if ":" in host else host
    return parse_endpoint(
        grpc_host,
        configured_port=configured_port,
        grpc=True,
        default_secure=rest.cloud or (not config.get("grpc_host") and rest.secure),
    )


@dataclass(frozen=True, repr=False)
class ResolvedConnection:
    """Endpoints and effective settings after applying origin-bound credential precedence."""

    config: dict[str, Any]
    rest: Endpoint
    grpc: Endpoint
    source: str
    user: str | None
    slow_connection: bool

    @property
    def target_description(self) -> str:
        """Human-readable summary of the resolved target host (never includes secrets)."""
        host = str(self.config.get("host", "localhost")).rstrip("/")
        if host == "localhost":
            port = self.config.get("http_port", 8080)
            return f"localhost:{port}"
        return host

    @property
    def rest_base_url(self) -> str:
        """Resolved HTTP(S) base URL for the target Weaviate instance (no trailing slash)."""
        return self.rest.url

    def get_api_key(self) -> str | None:
        """Return the configured Bearer API key if auth is configured, else None."""
        auth_section = self.config.get("auth")
        if not isinstance(auth_section, dict):
            return None
        if auth_section.get("type") == "api_key":
            val = auth_section.get("api_key")
            return str(val) if val else None
        if auth_section.get("type") == "user" and self.user:
            val = auth_section.get(self.user)
            return str(val) if val else None
        return None


def resolve_connection(
    *,
    config_file_values: Mapping[str, Any] | None = None,
    default_config_values: Mapping[str, Any] | None = None,
    env: Mapping[str, str],
    env_file_values: Mapping[str, str] | None = None,
    env_file: str | None = None,
    url: str | None = None,
    grpc_url: str | None = None,
    api_key: str | None = None,
    user: str | None = None,
) -> ResolvedConnection:
    """Resolve already-read input layers without consulting the filesystem, process environment or SDK."""
    if config_file_values is not None:
        config, source = deepcopy(dict(config_file_values)), "config_file"
    elif default_config_values is not None:
        config, source = deepcopy(dict(default_config_values)), "default_config"
    else:
        config, source = default_local_config(), "default_localhost"

    slow = env.get("SLOW_CONNECTION", "")
    # Overlay environment source (explicit --env-file beats ambient env vars,
    # and does not mix ambient WEAVIATE_* variables into the chosen env file).
    if env_file_values is not None:
        file_env = env_file_values
        env_url = file_env.get("WEAVIATE_URL", "").strip()
        env_api_key = file_env.get("WEAVIATE_API_KEY", "").strip()
        env_grpc_url = file_env.get("WEAVIATE_GRPC_URL", "").strip()
        if not (env_url or env_api_key or env_grpc_url):
            lookalikes = sorted(k for k in file_env if k in _LOOKALIKE_ENV_KEYS)
            hint = (
                f"Found unrecognized key(s): {', '.join(lookalikes)}. "
                "Use WEAVIATE_URL, WEAVIATE_API_KEY, and optional WEAVIATE_GRPC_URL."
                if lookalikes
                else (
                    f"Define WEAVIATE_URL (and WEAVIATE_API_KEY if required) in '{env_file}'."
                )
            )
            raise CLIError(
                code="INVALID_ENV_FILE",
                message=(
                    f"Env file '{env_file}' does not define WEAVIATE_URL, "
                    "WEAVIATE_API_KEY, or WEAVIATE_GRPC_URL."
                ),
                exit_code=ExitCode.USAGE,
                hint=hint,
            )
        slow = file_env.get("SLOW_CONNECTION") or slow
        env_source = "env_file"
    else:
        env_url = env.get("WEAVIATE_URL", "").strip()
        env_api_key = env.get("WEAVIATE_API_KEY", "").strip()
        env_grpc_url = env.get("WEAVIATE_GRPC_URL", "").strip()
        env_source = "env"

    if env_url:
        _apply_url_override(config, env_url)
        source = env_source
    if env_grpc_url:
        _apply_grpc_override(config, env_grpc_url)
        if source == "default_localhost":
            source = env_source
    if env_api_key:
        config["auth"] = {"type": "api_key", "api_key": env_api_key}
        if source == "default_localhost":
            source = env_source

    # Overlay explicit CLI flags (highest precedence).
    if url:
        _apply_url_override(config, url.strip())
        source = "flag"
    if grpc_url:
        _apply_grpc_override(config, grpc_url.strip())
        if source != "flag":
            source = "flag"
    if api_key:
        config["auth"] = {"type": "api_key", "api_key": api_key.strip()}
        if source != "flag":
            source = "flag"

    rest = _parse_rest(config)
    grpc = _resolve_grpc_details(config, rest)
    conn = ResolvedConnection(
        config,
        rest,
        grpc,
        source,
        user,
        slow.strip().lower() in {"1", "true", "yes", "on"},
    )
    if conn.get_api_key() or config.get("headers"):
        for endpoint in (rest, grpc):
            if not endpoint.secure and not _is_loopback(endpoint.host):
                raise CLIError(
                    "INSECURE_CREDENTIAL_TRANSPORT",
                    "Credentials require TLS on both REST and gRPC endpoints outside loopback.",
                    exit_code=ExitCode.USAGE,
                )
    return conn


def default_local_config() -> dict[str, Any]:
    return {"host": "localhost", "http_port": "8080", "grpc_port": "50051"}
