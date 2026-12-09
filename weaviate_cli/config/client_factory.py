from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Literal, Protocol, cast, overload

from weaviate_cli.errors import CLIError, ExitCode

from .resolve import ResolvedConnection

if TYPE_CHECKING:
    import weaviate
    from weaviate.config import AdditionalConfig


class _CloudConnector(Protocol):
    def __call__(
        self,
        *,
        cluster_url: str,
        auth_credentials: weaviate.auth.AuthCredentials | None,
        headers: dict[str, str] | None,
        additional_config: AdditionalConfig | None,
        skip_init_checks: bool = False,
    ) -> weaviate.WeaviateClient | weaviate.WeaviateAsyncClient: ...


@overload
def build_client(
    conn: ResolvedConnection,
    *,
    async_client: Literal[False],
    on_warning: Callable[[str], None],
) -> weaviate.WeaviateClient: ...


@overload
def build_client(
    conn: ResolvedConnection,
    *,
    async_client: Literal[True],
    on_warning: Callable[[str], None],
) -> weaviate.WeaviateAsyncClient: ...


@overload
def build_client(
    conn: ResolvedConnection, *, async_client: bool, on_warning: Callable[[str], None]
) -> weaviate.WeaviateClient | weaviate.WeaviateAsyncClient: ...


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

    # Forward profile headers unchanged; the SDK handles validation.
    headers = conn.config.get("headers")
    raw_host: str = conn.config.get("host", "localhost")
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
        connect_local = (
            weaviate.use_async_with_local if async_client else weaviate.connect_to_local
        )
        return connect_local(
            host=rest.host,
            port=rest.port,
            grpc_port=grpc.port,
            auth_credentials=auth_config,
            headers=headers,
            additional_config=additional_config,
        )

    # Weaviate Cloud handling with retry fallback (warnings strictly on stderr)
    if (
        rest.cloud
        and rest.secure
        and rest.port == grpc.port == 443
        and not conn.config.get("grpc_host")
    ):
        # The cloud helper adds port 443 itself to both hostnames.
        cluster_url = raw_host if raw_host == rest.host else f"https://{rest.host}"
        # Both SDK cloud helpers accept None via their auth parser, despite the signatures.
        connect_cloud = cast(
            _CloudConnector,
            weaviate.use_async_with_weaviate_cloud
            if async_client
            else weaviate.connect_to_weaviate_cloud,
        )
        try:
            return connect_cloud(
                cluster_url=cluster_url,
                auth_credentials=auth_config,
                headers=headers,
                additional_config=additional_config,
            )
        except WeaviateGRPCUnavailableError as exc:
            on_warning(
                f"Warning: gRPC connection seems unavailable; reconnecting without init checks: {exc}"
            )
            return connect_cloud(
                cluster_url=cluster_url,
                auth_credentials=auth_config,
                headers=headers,
                additional_config=additional_config,
                skip_init_checks=True,
            )

    connect_custom = (
        weaviate.use_async_with_custom if async_client else weaviate.connect_to_custom
    )
    return connect_custom(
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
