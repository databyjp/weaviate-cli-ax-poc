"""Click commands for generating native Weaviate MCP (/v1/mcp) client configuration."""

from __future__ import annotations

import json
from typing import Any, cast

import click

from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.config_manager import ConfigManager
from weaviate_cli.managers.mcp_config import McpClientFormat, build_mcp_config
from weaviate_cli.managers.status_manager import McpProbeFn, probe_mcp_endpoint
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
)


def _render_mcp_config_text(data: dict[str, Any]) -> None:
    click.echo(json.dumps(data["config"], indent=2))
    click.echo("")
    click.echo(f"Endpoint:    {data['endpoint']} (transport: {data['transport']})")
    click.echo(f"Target file: {data['config_file_hint']} (client: {data['client']})")
    if data.get("auth_mode") == "env_placeholder":
        click.echo(
            "Auth:        references WEAVIATE_API_KEY env var (pass --include-key to inline the literal key)"
        )
    elif data.get("auth_mode") == "inline_key":
        click.echo("Auth:        literal API key embedded (--include-key)")
    elif data.get("auth_mode") == "omitted_non_env":
        click.echo(
            "Auth:        omitted (active key is not from WEAVIATE_API_KEY; pass --include-key to inline it)"
        )
    else:
        click.echo(
            "Auth:        none configured (set WEAVIATE_API_KEY or --env-file if your cluster requires auth)"
        )
    if data.get("cli_command"):
        click.echo(f"CLI command: {data['cli_command']}")
    prerequisites = data.get("prerequisites")
    if isinstance(prerequisites, list) and prerequisites:
        click.echo("Prerequisites:")
        for item in prerequisites:
            click.echo(f"  - {item}")
    probe = data.get("probe")
    if isinstance(probe, dict):
        avail = probe.get("available")
        state = "reachable" if avail is True else "unavailable"
        if probe.get("auth_required"):
            state += " (auth required)"
        elif isinstance(probe.get("write_enabled"), bool):
            state += " (read+write)" if probe["write_enabled"] else " (read-only)"
        click.echo(f"Live probe:  {state}")


@click.group(
    "mcp",
    cls=AXGroup,
    help=(
        "Configure coding-agent clients for Weaviate's native /v1/mcp server.\n\n"
        "Weaviate v1.37.1+ serves Streamable HTTP MCP directly at <WEAVIATE_URL>/v1/mcp "
        "(enabled by default on Weaviate Cloud and via 'weaviatectl local start')."
    ),
)
def mcp_group() -> None:
    pass


@mcp_group.command(
    "config",
    requires_sdk=False,
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl mcp config\n"
        "  weaviatectl mcp config --client claude-code --raw > .mcp.json\n"
        "  weaviatectl --env-file .env mcp config --client cursor --check\n"
        "  weaviatectl --env-file .env mcp config --client vscode --include-key\n"
        "  weaviatectl --env-file .env mcp config --client claude-desktop --include-key\n"
        "\n\b\n"
        "Auth note: Authorization uses a ${WEAVIATE_API_KEY} placeholder only when the "
        "active key comes from the process environment. Keys from --env-file, "
        "--config-file, or --api-key are omitted by default (pass --include-key to inline).\n"
        "\n\b\n"
        "Note: --client claude-desktop bridges Streamable HTTP via 'mcp-proxy' "
        "(install separately, e.g. 'uv tool install mcp-proxy' or 'pipx install mcp-proxy', "
        "and use its absolute path from 'which mcp-proxy' if needed by Claude Desktop)."
    ),
)
@click.option(
    "--client",
    "client_format",
    type=click.Choice(
        ["generic", "claude-code", "claude-desktop", "cursor", "vscode"],
        case_sensitive=False,
    ),
    default="generic",
    show_default=True,
    help="Target MCP client configuration format.",
)
@click.option(
    "--server-name",
    default="weaviate",
    show_default=True,
    type=str,
    help="Server entry name in the generated MCP config.",
)
@click.option(
    "--include-key",
    is_flag=True,
    default=False,
    help="Embed the literal API key in Authorization (required for --env-file, --config-file, or --api-key auth; prints a warning to stderr).",
)
@click.option(
    "--check",
    is_flag=True,
    default=False,
    help="Probe <WEAVIATE_URL>/v1/mcp live to confirm the native MCP endpoint is enabled and reachable.",
)
@click.option(
    "--raw",
    is_flag=True,
    default=False,
    help="Output only the bare MCP client config JSON snippet to stdout (ready to redirect into a file; mutually exclusive with --json).",
)
def mcp_config(
    app: CommandContext,
    client_format: str,
    server_name: str,
    include_key: bool,
    check: bool,
    raw: bool,
) -> None:
    """Emit a ready-to-use Streamable HTTP MCP client config for the active Weaviate target."""
    root_json_explicit = app.click_ctx.find_root().params.get("json_output") is True
    if raw and (app.explicit_json is True or root_json_explicit):
        raise CLIError(
            code="CONFLICTING_OPTIONS",
            message="--raw cannot be combined with --json.",
            exit_code=ExitCode.USAGE,
            hint="Use --raw alone to emit the bare MCP config JSON without the CLI envelope.",
        )
    config: ConfigManager = app.config
    api_key = config.get_api_key()
    normalized_client = cast(McpClientFormat, client_format.lower())

    result = build_mcp_config(
        rest_base_url=config.rest_base_url,
        api_key=api_key,
        auth_source=config.auth_source,
        client=normalized_client,
        server_name=server_name,
        include_key=include_key,
    )

    if include_key and api_key:
        app.warn(
            "Output contains a plaintext Weaviate API key (--include-key). "
            "Avoid committing generated MCP config files containing secrets to Git."
        )
    elif include_key and not api_key:
        app.warn(
            "--include-key was set, but no API key is configured for the active target."
        )
    elif result.get("auth_mode") == "omitted_non_env":
        app.warn(
            f"Active API key came from {config.auth_source} (not the WEAVIATE_API_KEY "
            "environment variable), so no Authorization placeholder was emitted to avoid "
            "substituting an unrelated environment key. Pass --include-key to inline the "
            "resolved key, or export WEAVIATE_URL and WEAVIATE_API_KEY in your environment."
        )

    if check:
        probe_fn: McpProbeFn = probe_mcp_endpoint
        probe = probe_fn(config.rest_base_url, api_key)
        result["probe"] = probe
        if probe.get("available") is not True:
            status_code = probe.get("status_code")
            detail = (
                f" (HTTP {status_code})"
                if status_code is not None
                else " (returned 404)"
                if probe.get("available") is False
                else " (endpoint unreachable)"
            )
            raise CLIError(
                code="MCP_UNAVAILABLE",
                message=f"Native MCP endpoint '{result['endpoint']}' is not available{detail}.",
                exit_code=ExitCode.CONNECTIVITY,
                hint=(
                    "Ensure Weaviate v1.37.1+ is running with MCP_SERVER_ENABLED=true "
                    "(enabled automatically by 'weaviatectl local start' and on Weaviate Cloud)."
                ),
            )
        if probe.get("auth_required"):
            app.warn(
                "Native MCP endpoint is reachable but requires Bearer API key authentication. "
                "Pass --api-key, --env-file, or set WEAVIATE_API_KEY."
            )

    if raw:
        for item in result.get("prerequisites") or ():
            app.warn(item)
        click.echo(json.dumps(result["config"], indent=2))
        return

    app.ok(result, text_renderer=lambda: _render_mcp_config_text(result))
