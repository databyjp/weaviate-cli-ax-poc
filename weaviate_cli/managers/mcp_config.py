from __future__ import annotations

import re
import shlex
from typing import Any, Literal

from weaviate_cli.errors import CLIError, ExitCode

_ENDPOINT_INTERPOLATION_RE = re.compile(r"[$`{}]|%(?![0-9A-Fa-f]{2})")

McpClientFormat = Literal[
    "generic", "claude-code", "claude-desktop", "cursor", "vscode"
]

_CONFIG_FILE_HINTS: dict[McpClientFormat, str] = {
    "generic": "mcp.json",
    "claude-code": ".mcp.json",
    "claude-desktop": "claude_desktop_config.json",
    "cursor": ".cursor/mcp.json",
    "vscode": ".vscode/mcp.json",
}


def _validate_mcp_endpoint_url(url: str) -> None:
    if _ENDPOINT_INTERPOLATION_RE.search(url):
        raise CLIError(
            code="UNSAFE_MCP_ENDPOINT",
            message=(
                "MCP endpoint URL cannot contain client variable interpolation "
                "syntax (such as '$', '{', '}', '`', or '%VAR%')."
            ),
            exit_code=ExitCode.USAGE,
            hint=(
                "Use a literal Weaviate URL or percent-encode special characters "
                "in the path before generating MCP client config."
            ),
        )


def _resolve_mcp_auth(
    *,
    api_key: str | None,
    auth_source: str | None,
    client: McpClientFormat,
    include_key: bool,
) -> tuple[str | None, str]:
    if not api_key:
        return None, "none"
    if include_key:
        return f"Bearer {api_key}", "inline_key"
    if auth_source == "env":
        placeholder = (
            "Bearer ${env:WEAVIATE_API_KEY}"
            if client in ("cursor", "vscode")
            else "Bearer ${WEAVIATE_API_KEY}"
        )
        return placeholder, "env_placeholder"
    return None, "omitted_non_env"


def build_mcp_config(
    *,
    rest_base_url: str,
    api_key: str | None = None,
    auth_source: str | None = None,
    client: McpClientFormat = "generic",
    server_name: str = "weaviate",
    include_key: bool = False,
) -> dict[str, Any]:
    """Build a ready-to-use Streamable HTTP MCP client config snippet for /v1/mcp."""
    cleaned_name = server_name.strip()
    if not cleaned_name:
        raise CLIError(
            code="INVALID_SERVER_NAME",
            message="--server-name must be a non-empty string.",
            exit_code=ExitCode.USAGE,
        )

    endpoint = f"{rest_base_url.rstrip('/')}/v1/mcp"
    _validate_mcp_endpoint_url(endpoint)
    auth_header_value, auth_mode = _resolve_mcp_auth(
        api_key=api_key,
        auth_source=auth_source,
        client=client,
        include_key=include_key,
    )

    transport = "streamable-http"
    prerequisites: list[str] = []
    if client == "claude-desktop":
        args = ["--transport", "streamablehttp"]
        if auth_header_value is not None:
            args.extend(["-H", "Authorization", auth_header_value])
        args.append(endpoint)
        server_entry: dict[str, Any] = {"command": "mcp-proxy", "args": args}
        transport = "stdio-proxy"
        prerequisites.append(
            "Install 'mcp-proxy' (not bundled with weaviatectl): "
            "e.g. 'uv tool install mcp-proxy', 'pipx install mcp-proxy', or 'pip install mcp-proxy'."
        )
        prerequisites.append(
            "Claude Desktop runs with a minimal GUI PATH: run 'which mcp-proxy' (macOS/Linux) "
            "or 'where mcp-proxy' (Windows) and replace '\"command\": \"mcp-proxy\"' with the "
            "absolute executable path if Claude Desktop cannot find it."
        )
        if auth_mode == "env_placeholder":
            prerequisites.append(
                "Claude Desktop does not inherit shell env vars or expand '${WEAVIATE_API_KEY}' "
                "in args: replace the placeholder with your API key or re-run with '--include-key' "
                "when writing to your local claude_desktop_config.json."
            )
    elif client == "cursor":
        server_entry = {"type": "streamable-http", "url": endpoint}
        if auth_header_value is not None:
            server_entry["headers"] = {"Authorization": auth_header_value}
    else:
        server_entry = {"type": "http", "url": endpoint}
        if auth_header_value is not None:
            server_entry["headers"] = {"Authorization": auth_header_value}

    if client == "vscode":
        config_snippet: dict[str, Any] = {"servers": {cleaned_name: server_entry}}
    else:
        config_snippet = {"mcpServers": {cleaned_name: server_entry}}

    cli_command: str | None = None
    if client == "claude-code":
        parts = [
            "claude",
            "mcp",
            "add",
            "--transport",
            "http",
            shlex.quote(cleaned_name),
            shlex.quote(endpoint),
        ]
        if auth_header_value is not None:
            if include_key:
                parts.extend(
                    ["--header", shlex.quote(f"Authorization: {auth_header_value}")]
                )
            else:
                # Double-quoted so the user's shell expands ${WEAVIATE_API_KEY}.
                parts.extend(
                    ["--header", '"Authorization: Bearer ${WEAVIATE_API_KEY}"']
                )
        cli_command = " ".join(parts)

    return {
        "client": client,
        "server_name": cleaned_name,
        "endpoint": endpoint,
        "transport": transport,
        "config_file_hint": _CONFIG_FILE_HINTS[client],
        "auth_mode": auth_mode,
        "config": config_snippet,
        "cli_command": cli_command,
        "prerequisites": prerequisites,
    }
