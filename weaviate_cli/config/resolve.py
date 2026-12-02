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


EndpointTarget = tuple[tuple[bool, str, int], str, tuple[bool, str, int]]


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


def _current_target(config: dict[str, Any]) -> EndpointTarget | None:
    try:
        rest = _parse_rest(config)
        grpc = _resolve_grpc_details(config, rest)
    except CLIError:
        return None
    return (rest.origin, rest.path, grpc.origin)


def _update_layer_endpoints(
    config: dict[str, Any],
    *,
    raw_url: str,
    raw_grpc_url: str,
    clear_grpc_on_url: bool,
) -> None:
    if raw_url:
        try:
            prev_rest = _parse_rest(config)
            curr_rest = parse_endpoint(raw_url)
            same_rest_target = (
                prev_rest.origin == curr_rest.origin
                and prev_rest.path == curr_rest.path
            )
        except CLIError:
            # An invalid intermediate endpoint cannot establish ownership of credentials.
            # The winning endpoint is validated after all overrides have been applied.
            same_rest_target = False
        config["host"] = raw_url.rstrip("/")
        config.pop("http_port", None)
        if clear_grpc_on_url or not same_rest_target:
            config.pop("grpc_host", None)
            config.pop("grpc_port", None)
    if raw_grpc_url:
        config["grpc_host"] = raw_grpc_url
        config.pop("grpc_port", None)


def _apply_layer(
    config: dict[str, Any],
    *,
    raw_url: str,
    raw_grpc_url: str,
    raw_api_key: str,
    layer_source: str,
    auth_source: str | None,
    clear_grpc_on_url: bool,
    allow_orphan_key: bool,
) -> tuple[str | None, bool]:
    """Apply one precedence layer's endpoints and optional key as a single unit.

    Returns (updated_auth_source, key_applied).
    """
    has_endpoint = bool(raw_url or raw_grpc_url)
    previous = _current_target(config) if has_endpoint else None
    if has_endpoint:
        _update_layer_endpoints(
            config,
            raw_url=raw_url,
            raw_grpc_url=raw_grpc_url,
            clear_grpc_on_url=clear_grpc_on_url,
        )
        current = _current_target(config)
        if previous is None or current is None or previous != current:
            config.pop("auth", None)
            config.pop("headers", None)
            auth_source = None

    key_applied = False
    if raw_api_key and (allow_orphan_key or bool(raw_url)):
        config["auth"] = {"type": "api_key", "api_key": raw_api_key}
        config.pop("headers", None)
        auth_source = layer_source
        key_applied = True

    return auth_source, key_applied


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
    auth_source: str | None = None

    @property
    def target_key(self) -> EndpointTarget:
        """Normalized (rest_origin, rest_path, grpc_origin) tuple for credential binding."""
        return (self.rest.origin, self.rest.path, self.grpc.origin)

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
        return _extract_api_key(self.config, self.user)


def _extract_api_key(config: Mapping[str, Any], user: str | None) -> str | None:
    auth_section = config.get("auth")
    if not isinstance(auth_section, dict):
        return None
    if auth_section.get("type") == "api_key":
        val = auth_section.get("api_key")
        return str(val) if val else None
    if auth_section.get("type") == "user" and user:
        val = auth_section.get(user)
        return str(val) if val else None
    return None


def _missing_env_file_values(
    file_env: Mapping[str, str], env_file: str | None
) -> CLIError:
    lookalikes = sorted(k for k in file_env if k in _LOOKALIKE_ENV_KEYS)
    hint = (
        f"Found unrecognized key(s): {', '.join(lookalikes)}. "
        "Use WEAVIATE_URL, WEAVIATE_API_KEY, and optional WEAVIATE_GRPC_URL."
        if lookalikes
        else (
            f"Define WEAVIATE_URL (and WEAVIATE_API_KEY if required) in '{env_file}'."
        )
    )
    return CLIError(
        code="INVALID_ENV_FILE",
        message=(
            f"Env file '{env_file}' does not define WEAVIATE_URL, "
            "WEAVIATE_API_KEY, or WEAVIATE_GRPC_URL."
        ),
        exit_code=ExitCode.USAGE,
        hint=hint,
    )


def _unbound_env_api_key_error(env_source: str) -> CLIError:
    hint = (
        "Define WEAVIATE_URL alongside WEAVIATE_API_KEY in the --env-file, "
        "omit --env-file to use --config-file, or pass --api-key explicitly."
        if env_source == "env_file"
        else (
            "Set WEAVIATE_URL alongside WEAVIATE_API_KEY, unset WEAVIATE_API_KEY "
            "to use --config-file, or pass --api-key explicitly."
        )
    )
    return CLIError(
        "UNBOUND_ENV_API_KEY",
        "Cannot use WEAVIATE_API_KEY with --config-file unless WEAVIATE_URL is also set in the same source.",
        exit_code=ExitCode.USAGE,
        hint=hint,
    )


def _select_env_layer(
    env: Mapping[str, str],
    env_file_values: Mapping[str, str] | None,
    env_file: str | None,
) -> tuple[str, str, str, str, str]:
    """Select either --env-file or ambient env vars without mixing WEAVIATE_* across them."""
    slow = env.get("SLOW_CONNECTION", "")
    if env_file_values is not None:
        env_url = env_file_values.get("WEAVIATE_URL", "").strip()
        env_api_key = env_file_values.get("WEAVIATE_API_KEY", "").strip()
        env_grpc_url = env_file_values.get("WEAVIATE_GRPC_URL", "").strip()
        if not (env_url or env_api_key or env_grpc_url):
            raise _missing_env_file_values(env_file_values, env_file)
        return (
            env_url,
            env_api_key,
            env_grpc_url,
            "env_file",
            env_file_values.get("SLOW_CONNECTION") or slow,
        )
    return (
        env.get("WEAVIATE_URL", "").strip(),
        env.get("WEAVIATE_API_KEY", "").strip(),
        env.get("WEAVIATE_GRPC_URL", "").strip(),
        "env",
        slow,
    )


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
    auth_source: str | None = source if "auth" in config else None

    env_url, env_api_key, env_grpc_url, env_source, slow = _select_env_layer(
        env, env_file_values, env_file
    )
    flag_url = url.strip() if url else ""
    flag_grpc_url = grpc_url.strip() if grpc_url else ""
    flag_api_key = api_key.strip() if api_key else ""

    if (
        config_file_values is not None
        and env_api_key
        and not env_url
        and not flag_api_key
    ):
        raise _unbound_env_api_key_error(env_source)

    # Do not attach an orphan env/env-file API key to an explicit --config-file
    # unless that same layer also supplies WEAVIATE_URL.
    auth_source, env_key_applied = _apply_layer(
        config,
        raw_url=env_url,
        raw_grpc_url=env_grpc_url,
        raw_api_key=env_api_key,
        layer_source=env_source,
        auth_source=auth_source,
        clear_grpc_on_url=True,
        allow_orphan_key=config_file_values is None,
    )
    if env_url or (source == "default_localhost" and (env_grpc_url or env_key_applied)):
        source = env_source

    # Overlay explicit CLI flags (highest precedence).
    auth_source, _ = _apply_layer(
        config,
        raw_url=flag_url,
        raw_grpc_url=flag_grpc_url,
        raw_api_key=flag_api_key,
        layer_source="flag",
        auth_source=auth_source,
        clear_grpc_on_url=bool(flag_api_key and not flag_grpc_url),
        allow_orphan_key=True,
    )
    if flag_url or flag_grpc_url or flag_api_key:
        source = "flag"

    rest = _parse_rest(config)
    grpc = _resolve_grpc_details(config, rest)
    resolved_key = _extract_api_key(config, user)
    conn = ResolvedConnection(
        config,
        rest,
        grpc,
        source,
        user,
        slow.strip().lower() in {"1", "true", "yes", "on"},
        auth_source=auth_source if resolved_key is not None else None,
    )
    if resolved_key or config.get("headers"):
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
