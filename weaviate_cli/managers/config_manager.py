from __future__ import annotations

import ipaddress
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click

from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.endpoint import Endpoint, parse_endpoint

if TYPE_CHECKING:
    import weaviate
    from weaviate.config import AdditionalConfig

_WEAVIATE_ENV_KEYS: frozenset[str] = frozenset(
    {"WEAVIATE_URL", "WEAVIATE_API_KEY", "WEAVIATE_GRPC_URL"}
)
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


def connection_options(root_params: Mapping[str, Any]) -> dict[str, Any]:
    """Select ConfigManager inputs from Click's parsed root options."""
    return {
        name: root_params[name]
        for name in ("config_file", "user", "env_file", "url", "api_key", "grpc_url")
    }


def parse_env_file(path: str | Path) -> dict[str, str]:
    """Parse a dotenv-style KEY=VALUE file without mutating os.environ."""
    env_path = Path(path)
    if not env_path.is_file():
        raise CLIError(
            code="ENV_FILE_NOT_FOUND",
            message=f"Env file '{path}' does not exist.",
            exit_code=ExitCode.USAGE,
            hint="Pass an existing .env file to --env-file or set WEAVIATE_URL/WEAVIATE_API_KEY.",
        )

    parsed: dict[str, str] = {}
    for lineno, raw_line in enumerate(
        env_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise CLIError(
                code="INVALID_ENV_FILE",
                message=f"Invalid syntax in env file '{path}' at line {lineno}: expected KEY=VALUE.",
                exit_code=ExitCode.USAGE,
                hint="Each non-comment line in --env-file must be formatted as KEY=VALUE.",
            )
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not key:
            raise CLIError(
                code="INVALID_ENV_FILE",
                message=f"Empty variable name in env file '{path}' at line {lineno}.",
                exit_code=ExitCode.USAGE,
            )
        val = raw_val.strip()
        if val and val[0] in ("'", '"'):
            quote = val[0]
            chars: list[str] = []
            idx = 1
            closed = False
            while idx < len(val):
                ch = val[idx]
                if quote == '"' and ch == "\\" and idx + 1 < len(val):
                    nxt = val[idx + 1]
                    escape_map = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}
                    chars.append(escape_map.get(nxt, "\\" + nxt))
                    idx += 2
                    continue
                if ch == quote:
                    closed = True
                    break
                chars.append(ch)
                idx += 1
            if not closed:
                raise CLIError(
                    code="INVALID_ENV_FILE",
                    message=(
                        f"Unterminated quote in env file '{path}' at line {lineno}."
                    ),
                    exit_code=ExitCode.USAGE,
                )
            val = "".join(chars)
        else:
            # Strip trailing inline comments preceded by whitespace in unquoted values.
            for idx, ch in enumerate(val):
                if ch == "#" and idx > 0 and val[idx - 1].isspace():
                    val = val[:idx].rstrip()
                    break
        parsed[key] = val

    return parsed


class ConfigManager:
    """Weaviate CLI configuration manager.

    Connection precedence (highest to lowest):
      1. Explicit CLI flags (--url, --api-key, --grpc-url)
      2. Explicit env file (--env-file <path>)
      3. Environment variables (WEAVIATE_URL, WEAVIATE_API_KEY, WEAVIATE_GRPC_URL)
      4. --config-file <path>
      5. Default config file (~/.config/weaviate/config.json)
      6. Default localhost (localhost:8080, gRPC 50051)

    Changing the REST origin or gRPC peer discards inherited authentication and
    headers. Supply the new pair's key alongside its endpoints or at higher
    precedence. Credential-bearing non-loopback transports require TLS.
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
        self.config_file_loaded: bool = False
        self.source: str = "default_localhost"
        self.config: dict[str, Any] = {}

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
            self.config = self._load_json_config(self.config_path)
            self.config_file_loaded = True
            self.source = "config_file"
        else:
            home = self._env.get("HOME") or os.getenv("HOME") or str(Path.home())
            self.config_path = Path(
                os.path.join(home, self.default_file_path, self.default_file_name)
            )
            if self.config_path.exists():
                self.config = self._load_json_config(self.config_path)
                self.config_file_loaded = True
                self.source = "default_config"
            else:
                self.create_default_config()
                self.source = "default_localhost"

        # Overlay environment source (explicit --env-file beats ambient env vars,
        # and does not mix ambient WEAVIATE_* variables into the chosen env file).
        if env_file is not None:
            file_env = parse_env_file(env_file)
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
            if "SLOW_CONNECTION" in file_env:
                self._env = {
                    **self._env,
                    "SLOW_CONNECTION": file_env["SLOW_CONNECTION"],
                }
            env_source = "env_file"
        else:
            env_url = self._env.get("WEAVIATE_URL", "").strip()
            env_api_key = self._env.get("WEAVIATE_API_KEY", "").strip()
            env_grpc_url = self._env.get("WEAVIATE_GRPC_URL", "").strip()
            env_source = "env"

        if env_url:
            self._apply_url_override(env_url)
            self.source = env_source
        if env_grpc_url:
            self._apply_grpc_override(env_grpc_url)
            if self.source == "default_localhost":
                self.source = env_source
        if env_api_key:
            self.config["auth"] = {"type": "api_key", "api_key": env_api_key}
            if self.source == "default_localhost":
                self.source = env_source

        # Overlay explicit CLI flags (highest precedence).
        if url:
            self._apply_url_override(url.strip())
            self.source = "flag"
        if grpc_url:
            self._apply_grpc_override(grpc_url.strip())
            if self.source != "flag":
                self.source = "flag"
        if api_key:
            self.config["auth"] = {"type": "api_key", "api_key": api_key.strip()}
            if self.source != "flag":
                self.source = "flag"

        self._rest = self._parse_rest()
        self._grpc = self._resolve_grpc_details(self._rest)
        if self.get_api_key() or self.config.get("headers"):
            for host, secure in (
                (self._rest.host, self._rest.secure),
                (self._grpc["host"], self._grpc["secure"]),
            ):
                if not secure and not _is_loopback(host):
                    raise CLIError(
                        "INSECURE_CREDENTIAL_TRANSPORT",
                        "Credentials require TLS on both REST and gRPC endpoints outside loopback.",
                        exit_code=ExitCode.USAGE,
                    )

    def _load_json_config(self, path: str | Path) -> dict[str, Any]:
        with open(path, "r", encoding="utf-8") as config_data:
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

    def _parse_rest(self) -> Endpoint:
        return parse_endpoint(
            self.config.get("host", self.default_host),
            configured_port=self.config.get("http_port"),
        )

    def _apply_url_override(self, raw_url: str) -> None:
        try:
            previous = self._parse_rest()
            current = parse_endpoint(raw_url)
            same_origin = previous.origin == current.origin
            same_target = same_origin and previous.path == current.path
        except CLIError:
            # An invalid intermediate endpoint cannot establish ownership of credentials.
            # The winning endpoint is validated after all overrides have been applied.
            same_origin = same_target = False
        self.config["host"] = raw_url.rstrip("/")
        self.config.pop("http_port", None)
        # A path change also resets any explicitly configured gRPC peer below.
        if not same_origin or (
            not same_target
            and ("grpc_host" in self.config or "grpc_port" in self.config)
        ):
            self.config.pop("auth", None)
            self.config.pop("headers", None)
        if not same_target:
            self.config.pop("grpc_host", None)
            self.config.pop("grpc_port", None)

    def _apply_grpc_override(self, raw_url: str) -> None:
        # Later layers can supply fresh auth for the new peer, just as for REST.
        try:
            previous = self._resolve_grpc_details(self._parse_rest())
        except CLIError:
            previous = None
        self.config["grpc_host"] = raw_url
        self.config.pop("grpc_port", None)
        try:
            current = self._resolve_grpc_details(self._parse_rest())
        except CLIError:
            current = None  # A higher-precedence endpoint may still replace this one.
        if previous is None or previous != current:
            self.config.pop("auth", None)
            self.config.pop("headers", None)

    @property
    def target_description(self) -> str:
        """Human-readable summary of the resolved target host (never includes secrets)."""
        host = str(self.config.get("host", self.default_host)).rstrip("/")
        if host == "localhost":
            port = self.config.get("http_port", self.default_port)
            return f"localhost:{port}"
        return host

    @property
    def rest_base_url(self) -> str:
        """Resolved HTTP(S) base URL for the target Weaviate instance (no trailing slash)."""
        return self._rest.url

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

    def _resolve_grpc_details(self, rest: Endpoint) -> dict[str, Any]:
        """Resolve effective gRPC host, port, and TLS mode without network calls."""
        grpc_host = self.config.get("grpc_host")
        configured_port = self.config.get("grpc_port")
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
        grpc = parse_endpoint(
            grpc_host,
            configured_port=configured_port,
            grpc=True,
            default_secure=rest.cloud
            or (not self.config.get("grpc_host") and rest.secure),
        )
        return {"host": grpc.host, "port": grpc.port, "secure": grpc.secure}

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
                configured_users = sorted(
                    str(k) for k in auth_section.keys() if k != "type"
                )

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
            sorted(str(k) for k in raw_headers.keys())
            if isinstance(raw_headers, dict)
            else []
        )

        return {
            "target": self.target_description,
            "rest_url": self.rest_base_url,
            "mcp_endpoint": f"{self.rest_base_url}/v1/mcp",
            "grpc": self._grpc.copy(),
            "source": self.source,
            "env_file": self.env_file,
            "config_file": str(self.config_path) if self.config_file_loaded else None,
            "auth": auth_info,
            "header_names": header_names,
            "slow_connection": self._slow_connection_enabled(),
        }

    def create_default_config(self) -> None:
        """Populate default localhost configuration."""
        self.config = {
            "host": f"{self.default_host}",
            "http_port": f"{self.default_port}",
            "grpc_port": f"{self.default_grpc_port}",
        }

    def get_client(self) -> weaviate.WeaviateClient:
        """Get synchronous Weaviate client from config."""
        return self._create_client(async_client=False)  # type: ignore[return-value]

    def get_async_client(self) -> weaviate.WeaviateAsyncClient:
        """Get asynchronous Weaviate client from config."""
        return self._create_client(async_client=True)  # type: ignore[return-value]

    def _create_client(
        self, async_client: bool
    ) -> weaviate.WeaviateClient | weaviate.WeaviateAsyncClient:
        """Internal method to create client based on async flag."""
        import weaviate
        from weaviate.exceptions import WeaviateGRPCUnavailableError

        auth_config: weaviate.auth.AuthCredentials | None = None
        additional_config: AdditionalConfig | None = self.__additional_config_if_slow()

        if "auth" in self.config:
            auth_section = self.config["auth"]
            if auth_section.get("type") == "user":
                if not self.user:
                    raise CLIError(
                        code="MISSING_USER",
                        message="User must be specified when auth type is 'user'",
                        exit_code=ExitCode.USAGE,
                        hint="Pass --user <username> matching a key in your config file's 'auth' block.",
                    )
                if self.user not in auth_section:
                    raise CLIError(
                        code="UNKNOWN_USER",
                        message=f"User '{self.user}' not found in config file",
                        exit_code=ExitCode.USAGE,
                    )
                auth_config = weaviate.auth.AuthApiKey(api_key=auth_section[self.user])
            elif auth_section.get("type") == "api_key":
                auth_config = weaviate.auth.AuthApiKey(api_key=auth_section["api_key"])

        headers = self.config["headers"] if "headers" in self.config else None
        raw_host = self.config.get("host", self.default_host)
        rest, grpc = self._rest, self._grpc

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
            and not grpc["secure"]
            and not self.config.get("grpc_host")
        ):
            http_port = rest.port
            grpc_port = grpc["port"]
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
            and rest.port == grpc["port"] == 443
            and not self.config.get("grpc_host")
        ):
            common_kwargs = dict(
                # The cloud helper adds port 443 itself to both hostnames.
                cluster_url=raw_host
                if raw_host == rest.host
                else f"https://{rest.host}",
                auth_credentials=auth_config,
                headers=headers,
                additional_config=additional_config,
            )
            if async_client:
                try:
                    return weaviate.use_async_with_weaviate_cloud(**common_kwargs)
                except WeaviateGRPCUnavailableError as exc:
                    click.echo(
                        f"Warning: gRPC connection seems unavailable; reconnecting without init checks: {exc}",
                        err=True,
                    )
                    return weaviate.use_async_with_weaviate_cloud(
                        **{**common_kwargs, "skip_init_checks": True}
                    )
            try:
                return weaviate.connect_to_weaviate_cloud(**common_kwargs)
            except WeaviateGRPCUnavailableError as exc:
                click.echo(
                    f"Warning: gRPC connection seems unavailable; reconnecting without init checks: {exc}",
                    err=True,
                )
                return weaviate.connect_to_weaviate_cloud(
                    **{**common_kwargs, "skip_init_checks": True}
                )

        common_kwargs = dict(
            http_host=rest.host,
            http_port=rest.port,
            http_secure=rest.secure,
            grpc_host=grpc["host"],
            grpc_port=grpc["port"],
            grpc_secure=grpc["secure"],
            auth_credentials=auth_config,
            headers=headers,
            additional_config=additional_config,
        )

        if async_client:
            return weaviate.use_async_with_custom(**common_kwargs)
        return weaviate.connect_to_custom(**common_kwargs)

    def _slow_connection_enabled(self) -> bool:
        flag = self._env.get("SLOW_CONNECTION") or os.getenv("SLOW_CONNECTION", "")
        return flag.strip().lower() in {"1", "true", "yes", "on"}

    def __additional_config_if_slow(self) -> AdditionalConfig | None:
        """Return AdditionalConfig with doubled timeouts when SLOW_CONNECTION is set."""
        if not self._slow_connection_enabled():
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
