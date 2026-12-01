from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from weaviate_cli.errors import CLIError, ExitCode

from .resolve import ResolvedConnection

if TYPE_CHECKING:
    import weaviate
    from weaviate.config import AdditionalConfig


def build_client(
    conn: ResolvedConnection, *, async_client: bool, on_warning: Callable[[str], None]
) -> weaviate.WeaviateClient | weaviate.WeaviateAsyncClient:
    """Connect to the resolved REST and gRPC peers, reporting cloud fallback via on_warning."""
    import weaviate
    from weaviate.exceptions import WeaviateGRPCUnavailableError

    auth_config: weaviate.auth.AuthCredentials | None = None
    additional_config: AdditionalConfig | None = _additional_config_if_slow(
        conn.slow_connection
    )

    if "auth" in conn.config:
        auth_section = conn.config["auth"]
        if auth_section.get("type") == "user":
            if not conn.user:
                raise CLIError(
                    code="MISSING_USER",
                    message="User must be specified when auth type is 'user'",
                    exit_code=ExitCode.USAGE,
                    hint="Pass --user <username> matching a key in your config file's 'auth' block.",
                )
            if conn.user not in auth_section:
                raise CLIError(
                    code="UNKNOWN_USER",
                    message=f"User '{conn.user}' not found in config file",
                    exit_code=ExitCode.USAGE,
                )
            auth_config = weaviate.auth.AuthApiKey(api_key=auth_section[conn.user])
        elif auth_section.get("type") == "api_key":
            auth_config = weaviate.auth.AuthApiKey(api_key=auth_section["api_key"])

    headers = conn.config["headers"] if "headers" in conn.config else None
    raw_host = conn.config.get("host", "localhost")
    rest, grpc = conn.rest, conn.grpc

    if rest.path:
        raise CLIError(
            "UNSUPPORTED_ENDPOINT_PATH",
            "SDK commands cannot connect to a REST endpoint with a path prefix.",
            exit_code=ExitCode.USAGE,
            hint="Provide a direct cluster endpoint. MCP configuration supports path prefixes.",
        )

    # Localhost handling uses special helpers
    if (
        raw_host == "localhost"
        and not rest.secure
        and not grpc.secure
        and not conn.config.get("grpc_host")
    ):
        http_port = rest.port
        grpc_port = grpc.port
        common_kwargs: dict[str, Any] = dict(
            host=rest.host,
            port=http_port,
            grpc_port=grpc_port,
            auth_credentials=auth_config,
            headers=headers,
            additional_config=additional_config,
        )
        if async_client:
            return weaviate.use_async_with_local(**common_kwargs)
        return weaviate.connect_to_local(**common_kwargs)

    # Weaviate Cloud handling with retry fallback (warnings strictly on stderr)
    if (
        rest.cloud
        and rest.secure
        and rest.port == grpc.port == 443
        and not conn.config.get("grpc_host")
    ):
        common_kwargs = dict(
            # The cloud helper adds port 443 itself to both hostnames.
            cluster_url=raw_host if raw_host == rest.host else f"https://{rest.host}",
            auth_credentials=auth_config,
            headers=headers,
            additional_config=additional_config,
        )
        connect = (
            weaviate.use_async_with_weaviate_cloud
            if async_client
            else weaviate.connect_to_weaviate_cloud
        )
        try:
            return connect(**common_kwargs)
        except WeaviateGRPCUnavailableError as exc:
            on_warning(
                f"Warning: gRPC connection seems unavailable; reconnecting without init checks: {exc}"
            )
            return connect(**{**common_kwargs, "skip_init_checks": True})

    common_kwargs = dict(
        http_host=rest.host,
        http_port=rest.port,
        http_secure=rest.secure,
        grpc_host=grpc.host,
        grpc_port=grpc.port,
        grpc_secure=grpc.secure,
        auth_credentials=auth_config,
        headers=headers,
        additional_config=additional_config,
    )

    if async_client:
        return weaviate.use_async_with_custom(**common_kwargs)
    return weaviate.connect_to_custom(**common_kwargs)


def _additional_config_if_slow(enabled: bool) -> AdditionalConfig | None:
    """Return AdditionalConfig with doubled timeouts when SLOW_CONNECTION is set."""
    if not enabled:
        return None
    from weaviate.config import AdditionalConfig
    from weaviate.config import Timeout as WeaviateTimeout

    defaults = AdditionalConfig().timeout
    return AdditionalConfig(
        timeout=WeaviateTimeout(
            query=defaults.query * 2,
            insert=defaults.insert * 2,
            init=defaults.init * 2,
        )
    )
