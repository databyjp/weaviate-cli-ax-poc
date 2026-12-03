from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from weaviate_cli.errors import CLIError, ExitCode

from .client_factory import build_client
from .dotenv import parse_env_file
from .resolve import EndpointTarget, resolve_connection

if TYPE_CHECKING:
    import weaviate


def connection_options(root_params: Mapping[str, Any]) -> dict[str, Any]:
    """Select ConfigManager inputs from Click's parsed root options."""
    return {
        name: root_params[name]
        for name in ("config_file", "user", "env_file", "url", "api_key", "grpc_url")
    }


class ConfigManager:
    """Weaviate CLI configuration manager.

    Connection precedence (highest to lowest):
      1. Explicit CLI flags (--url, --api-key, --grpc-url)
      2. Explicit env file (--env-file <path>)
      3. Environment variables (WEAVIATE_URL, WEAVIATE_API_KEY, WEAVIATE_GRPC_URL)
      4. --config-file <path>
      5. Default config file (~/.config/weaviate/config.json)
      6. Default localhost (localhost:8080, gRPC 50051)

    Changing the REST origin, REST path, or gRPC peer discards inherited
    authentication and headers. With --config-file, an ambient or --env-file
    WEAVIATE_API_KEY without WEAVIATE_URL in the same source fails fast unless
    --api-key explicitly replaces it. Supplying a replacement API key discards
    lower-layer headers, and supplying WEAVIATE_URL (without WEAVIATE_GRPC_URL)
    or --url with --api-key (without --grpc-url) discards any lower-layer gRPC
    peer. Credential-bearing non-loopback transports require TLS.
    """

    default_file_path: str = ".config/weaviate/"
    default_file_name: str = "config.json"
    default_host: str = "localhost"
    default_port: int = 8080
    default_grpc_port: int = 50051

    def __init__(
        self,
        config_file: str | None = None,
        user: str | None = None,
        *,
        env_file: str | None = None,
        url: str | None = None,
        api_key: str | None = None,
        grpc_url: str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        """Initialize config manager with explicit flags, env file, env vars, and optional config file."""
        self.user = user
        self._env: Mapping[str, str] = os.environ if env is None else env
        self.env_file: str | None = env_file
        explicit_values = default_values = None
        self.config_file_loaded = False

        for option, value in (
            ("url", url),
            ("grpc-url", grpc_url),
            ("api-key", api_key),
            ("config-file", config_file),
            ("env-file", env_file),
            ("user", user),
        ):
            if value is not None and not value.strip():
                raise CLIError(
                    "BLANK_CONNECTION_OPTION",
                    f"--{option} cannot be blank.",
                    exit_code=ExitCode.USAGE,
                )

        if config_file:
            if not os.path.isfile(config_file):
                raise CLIError(
                    code="CONFIG_NOT_FOUND",
                    message=f"Config file '{config_file}' does not exist.",
                    exit_code=ExitCode.USAGE,
                    hint="Pass an existing JSON config file to --config-file or use WEAVIATE_URL/WEAVIATE_API_KEY.",
                )
            self.config_path: str | Path = config_file
            explicit_values = self._load_json_config(self.config_path)
            self.config_file_loaded = True

        env_file_values = parse_env_file(env_file) if env_file is not None else None
        if not config_file:
            home = self._env.get("HOME") or os.getenv("HOME") or str(Path.home())
            self.config_path = Path(
                os.path.join(home, self.default_file_path, self.default_file_name)
            )
            has_explicit_rest_target = bool(
                (url and url.strip())
                or (
                    env_file_values is not None
                    and env_file_values.get("WEAVIATE_URL", "").strip()
                )
                or (env_file is None and self._env.get("WEAVIATE_URL", "").strip())
            )
            default_values = self._load_default_config(
                self.config_path,
                ignore_unreadable_or_invalid=has_explicit_rest_target,
            )
            self.config_file_loaded = default_values is not None

        env_values = dict(self._env)
        if not env_values.get("SLOW_CONNECTION"):
            env_values["SLOW_CONNECTION"] = os.getenv("SLOW_CONNECTION", "")
        self._connection = resolve_connection(
            config_file_values=explicit_values,
            default_config_values=default_values,
            env=env_values,
            env_file=env_file,
            env_file_values=env_file_values,
            url=url,
            api_key=api_key,
            grpc_url=grpc_url,
            user=user,
        )
        self.config = self._connection.config
        self.source = self._connection.source

    def _load_default_config(
        self, path: Path, *, ignore_unreadable_or_invalid: bool
    ) -> dict[str, Any] | None:
        try:
            exists = path.exists()
        except PermissionError:
            if ignore_unreadable_or_invalid:
                return None
            raise CLIError(
                code="CONFIG_UNREADABLE",
                message=f"Default config file '{path}' could not be accessed (permission denied).",
                exit_code=ExitCode.USAGE,
                hint=(
                    "Check file permissions on the default config file, or pass "
                    "--url, --env-file, or WEAVIATE_URL to target a cluster explicitly."
                ),
            ) from None
        if not exists:
            return None
        try:
            return self._load_json_config(path)
        except PermissionError:
            if ignore_unreadable_or_invalid:
                return None
            raise CLIError(
                code="CONFIG_UNREADABLE",
                message=f"Default config file '{path}' could not be read (permission denied).",
                exit_code=ExitCode.USAGE,
                hint=(
                    "Check file permissions on the default config file, or pass "
                    "--url, --env-file, or WEAVIATE_URL to target a cluster explicitly."
                ),
            ) from None
        except CLIError as exc:
            if ignore_unreadable_or_invalid and exc.code == "INVALID_CONFIG":
                return None
            raise

    def _load_json_config(self, path: str | Path) -> dict[str, Any]:
        with open(path, encoding="utf-8") as config_data:
            try:
                loaded = json.load(config_data)
            except json.JSONDecodeError as exc:
                raise CLIError(
                    code="INVALID_CONFIG",
                    message=(
                        f"Config file '{path}' is not valid JSON "
                        f"(line {exc.lineno}, column {exc.colno}: {exc.msg})."
                    ),
                    exit_code=ExitCode.USAGE,
                    hint="Fix the JSON syntax in your config file or use WEAVIATE_URL and WEAVIATE_API_KEY.",
                ) from exc
        if not isinstance(loaded, dict):
            raise CLIError(
                code="INVALID_CONFIG",
                message=f"Config file '{path}' must contain a JSON object.",
                exit_code=ExitCode.USAGE,
            )
        return loaded

    @property
    def target_description(self) -> str:
        return self._connection.target_description

    @property
    def rest_base_url(self) -> str:
        return self._connection.rest_base_url

    @property
    def auth_source(self) -> str | None:
        return self._connection.auth_source

    @property
    def target_key(self) -> EndpointTarget:
        return self._connection.target_key

    def get_api_key(self) -> str | None:
        return self._connection.get_api_key()

    def describe_connection(self) -> dict[str, Any]:
        """Return resolved connection settings with all secret values redacted."""
        auth_section = self.config.get("auth")
        auth_type = "none"
        configured_users: list[str] = []
        if isinstance(auth_section, dict):
            raw_type = auth_section.get("type")
            if raw_type in {"api_key", "user"}:
                auth_type = str(raw_type)
            if auth_type == "user":
                configured_users = sorted(str(k) for k in auth_section if k != "type")

        api_key = self.get_api_key()
        auth_info: dict[str, Any] = {
            "configured": api_key is not None,
            "type": auth_type,
            "api_key": "***REDACTED***" if api_key is not None else None,
        }
        if self.user is not None:
            auth_info["user"] = self.user
        if configured_users:
            auth_info["available_users"] = configured_users

        raw_headers = self.config.get("headers")
        header_names = (
            sorted(str(k) for k in raw_headers) if isinstance(raw_headers, dict) else []
        )

        return {
            "target": self.target_description,
            "rest_url": self.rest_base_url,
            "mcp_endpoint": f"{self.rest_base_url}/v1/mcp",
            "grpc": {
                "host": self._connection.grpc.host,
                "port": self._connection.grpc.port,
                "secure": self._connection.grpc.secure,
            },
            "source": self.source,
            "env_file": self.env_file,
            "config_file": str(self.config_path) if self.config_file_loaded else None,
            "auth": auth_info,
            "header_names": header_names,
            "slow_connection": self._connection.slow_connection,
        }

    def create_default_config(self) -> None:
        """Reset the effective connection to the localhost defaults."""
        self._connection = resolve_connection(env={}, user=self.user)
        self.config = self._connection.config
        self.source = self._connection.source

    def get_client(self) -> weaviate.WeaviateClient:
        """Get synchronous Weaviate client from config."""
        return build_client(
            self._connection, on_warning=_warn_stderr, async_client=False
        )  # type: ignore[return-value]

    def get_async_client(self) -> weaviate.WeaviateAsyncClient:
        """Get asynchronous Weaviate client from config."""
        return build_client(
            self._connection, on_warning=_warn_stderr, async_client=True
        )  # type: ignore[return-value]


def _warn_stderr(message: str) -> None:
    print(message, file=sys.stderr)
