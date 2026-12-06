"""Click command for `weaviatectl status`."""

from __future__ import annotations

from typing import Any

import click

from weaviate_cli.managers.status_manager import StatusManager
from weaviate_cli.runtime import (
    CommandContext,
    ConfiguredCommand,
)
from weaviate_cli.version import (
    MIN_WEAVIATE_VERSION,
    newer_server_warning,
    tested_server_versions,
)


def _render_status_text(status: dict[str, Any]) -> None:
    click.echo(f"Target:      {status['target']} (source: {status['config_source']})")
    click.echo(
        f"Health:      live={status['live']}, ready={status['ready']}, "
        f"version={status['version'] or 'unknown'}"
    )

    click.echo(
        f"CLI support: {status['min_server_version']}+ "
        f"(tested: {', '.join(status['tested_server_versions'])})"
    )

    user = status.get("user")
    if isinstance(user, dict) and user.get("user_id"):
        roles = ", ".join(user.get("roles") or []) or "none"
        click.echo(f"User:        {user['user_id']} (roles: {roles})")

    cols = status.get("collections")
    if isinstance(cols, dict):
        if cols.get("accessible"):
            names = cols.get("names") or []
            preview = ", ".join(names[:10])
            if len(names) > 10:
                preview += f", ... (+{len(names) - 10} more)"
            suffix = f" ({preview})" if preview else ""
            click.echo(f"Visible collections: {cols['count']}{suffix}")
        else:
            click.echo(f"Collections: unavailable ({cols.get('error', 'forbidden')})")

    nodes = status.get("nodes")
    if isinstance(nodes, dict):
        if nodes.get("accessible"):
            click.echo(f"Nodes:       {nodes['healthy']}/{nodes['count']} healthy")
        else:
            click.echo(f"Nodes:       unavailable ({nodes.get('error', 'forbidden')})")

    vectorizers = status.get("vectorizers") or []
    vec_label = ", ".join(vectorizers) if vectorizers else 'none (use "none" for BYOV)'
    click.echo(f"Vectorizers: {vec_label}")

    modules = status.get("modules") or []
    click.echo(f"Modules:     {len(modules)} enabled")

    mcp = status.get("mcp")
    if isinstance(mcp, dict):
        avail = mcp.get("available")
        state = (
            "available"
            if avail is True
            else "not enabled"
            if avail is False
            else "unknown"
        )
        write_enabled = mcp.get("write_enabled")
        if avail is True and isinstance(write_enabled, bool):
            state += " (read+write)" if write_enabled else " (read-only)"
        click.echo(f"Native MCP:  {state} ({mcp.get('endpoint')})")


@click.command(
    "status",
    cls=ConfiguredCommand,
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl status\n"
        "  weaviatectl --env-file .env status\n"
        "  weaviatectl --url https://demo.weaviate.cloud --api-key $KEY status"
    ),
)
def status_command(app: CommandContext) -> None:
    """Inspect cluster health, identity, visible collections, modules, and /v1/mcp.

    A count of zero does not establish that the cluster has no collections.
    """
    config = app.config
    with app.sdk_client() as client:
        manager = StatusManager(
            client,
            target=config.target_description,
            config_source=config.source,
            rest_base_url=config.rest_base_url,
            api_key=config.get_api_key(),
        )
        result = manager.get_status()
        if warning := newer_server_warning(result.get("version")):
            app.warn(warning)
        result["min_server_version"] = MIN_WEAVIATE_VERSION
        result["tested_server_versions"] = list(tested_server_versions())
        app.drain_warnings(result)

    app.ok(result, text_renderer=lambda: _render_status_text(result))
