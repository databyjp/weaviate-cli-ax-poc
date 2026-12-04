"""Click commands for local Docker Weaviate cluster lifecycle (`weaviatectl local`)."""

from __future__ import annotations

from typing import Any, Literal, cast

import click

from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.local import (
    WEAVIATE_PINNED_VERSION,
    LocalManager,
    render_template_compose_yaml,
)
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
    yes_option,
)


def _render_local_status_text(data: dict[str, Any]) -> None:
    state = data.get("state", "unknown")
    action = data.get("action")
    header = f"State:       {state}" + (f" ({action})" if action else "")
    click.echo(header)
    if state == "not_created":
        click.echo("Start one with: weaviatectl local start")
        return

    mode = data.get("mode") or "default"
    mode_suffix = (
        f" ({data['compose_file']})"
        if mode == "compose" and data.get("compose_file")
        else ""
    )
    click.echo(f"Mode:        {mode}{mode_suffix}")
    if data.get("vectorizer"):
        click.echo(f"Vectorizer:  {data['vectorizer']}")
    if data.get("url"):
        click.echo(f"URL:         {data['url']}")
    if data.get("grpc_url"):
        click.echo(f"gRPC URL:    {data['grpc_url']}")
    click.echo(f"Ready:       {data.get('ready', False)}")

    mcp = data.get("mcp")
    if isinstance(mcp, dict):
        avail = mcp.get("available")
        mcp_state = (
            "available"
            if avail is True
            else "not enabled"
            if avail is False
            else "unknown"
        )
        if mcp.get("auth_required"):
            mcp_state += " (auth required)"
        click.echo(f"Native MCP:  {mcp_state} ({mcp.get('endpoint')})")

    cfg = data.get("config")
    if isinstance(cfg, dict):
        click.echo(
            "Auth/RBAC:   "
            f"anonymous={str(cfg.get('anonymous_access', False)).lower()}, "
            f"api_key={str(cfg.get('apikey_auth', False)).lower()}, "
            f"db_users={str(cfg.get('db_users', False)).lower()}, "
            f"rbac={str(cfg.get('rbac', False)).lower()}"
        )
        modules_parts = [
            f"api_modules={str(cfg.get('api_based_modules', False)).lower()}",
        ]
        enable_modules = cfg.get("enable_modules") or []
        if enable_modules:
            modules_parts.append(f"modules={','.join(enable_modules)}")
        if cfg.get("default_vectorizer"):
            modules_parts.append(f"default_vectorizer={cfg['default_vectorizer']}")
        modules_parts.append(
            f"mcp={str(cfg.get('mcp_enabled', False)).lower()} "
            f"(write={str(cfg.get('mcp_write_access', False)).lower()})"
        )
        click.echo(f"Modules/MCP: {', '.join(modules_parts)}")

    services = data.get("services") or []
    if services:
        click.echo("Services:")
        for svc in services:
            click.echo(f"  - {svc['service']} ({svc['state']}): {svc['image']}")
            svc_env = svc.get("env")
            if isinstance(svc_env, dict) and svc_env:
                for key, value in svc_env.items():
                    click.echo(f"      {key}={value}")


def _render_stop_text(data: dict[str, Any]) -> None:
    if data.get("action") == "already_stopped":
        click.echo("Local Weaviate cluster is already stopped.")
        return
    svcs = ", ".join(data.get("stopped_services") or [])
    click.echo(f"Stopped local Weaviate cluster ({svcs}). Data volume preserved.")


def _render_destroy_text(data: dict[str, Any]) -> None:
    if data.get("already_absent"):
        click.echo("No weaviatectl-managed local cluster exists.")
        return
    click.echo(
        "Destroyed local Weaviate cluster "
        f"(containers: {len(data.get('removed_containers') or [])}, "
        f"networks: {len(data.get('removed_networks') or [])}, "
        f"volumes: {len(data.get('removed_volumes') or [])})."
    )


def _progress_to_stderr(message: str) -> None:
    click.echo(message, err=True)


@click.group(
    "local", cls=AXGroup, default_requires_sdk=False, default_loads_config=False
)
def local_group() -> None:
    """Manage a local Docker Weaviate cluster (start, template, stop, status, logs, destroy)."""


@local_group.command(
    "start",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl local start\n"
        "  weaviatectl local start --pull\n"
        "  weaviatectl local start --vectorizer none\n"
        "  weaviatectl local template > docker-compose.yml\n"
        "  weaviatectl local start --compose-file docker-compose.yml"
    ),
)
@click.option(
    "--vectorizer",
    type=click.Choice(["transformers", "none"], case_sensitive=False),
    default=None,
    help=(
        "Local vectorizer mode for default startup: 'transformers' (default, ONNX sidecar) "
        "or 'none' (fast admin-only). Mutually exclusive with --compose-file."
    ),
)
@click.option(
    "--compose-file",
    "compose_file",
    type=click.Path(dir_okay=False),
    default=None,
    help="Path to a custom docker-compose.yml file (run 'weaviatectl local template' to generate one).",
)
@click.option(
    "--pull",
    is_flag=True,
    default=False,
    help="Pull the latest container images before starting (refreshes cached :latest tags).",
)
def local_start(
    app: CommandContext,
    vectorizer: str | None,
    compose_file: str | None,
    pull: bool,
) -> None:
    """Start the local Weaviate Docker cluster (default stack or custom --compose-file).

    Both modes mark the resources they create. Startup refuses to adopt an
    unmarked project, even if it was started by an older CLI.
    """
    if compose_file is not None and vectorizer is not None:
        raise CLIError(
            code="CONFLICTING_OPTIONS",
            message="Cannot combine --compose-file with --vectorizer.",
            exit_code=ExitCode.USAGE,
            hint=(
                "When using --compose-file, edit the Compose file directly to "
                "configure modules or remove the vectorizer service."
            ),
        )
    chosen_vec = cast(
        Literal["transformers", "none"],
        (vectorizer or "transformers").lower(),
    )
    manager = LocalManager(progress_callback=_progress_to_stderr)
    result = manager.start(vectorizer=chosen_vec, compose_file=compose_file, pull=pull)
    app.drain_warnings(result)
    app.ok(result, text_renderer=lambda: _render_local_status_text(result))


@local_group.command(
    "template",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl local template > docker-compose.yml\n"
        "  weaviatectl local start --compose-file docker-compose.yml\n"
        "\nSee 'weaviatectl guide local' for shared-network Compose and MCP settings."
    ),
)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Emit JSON envelope when --json is explicitly set (defaults to raw YAML even when piped).",
)
def local_template(app: CommandContext) -> None:
    """Print a starter Compose file with a pinned image and MCP writes off."""
    yaml_body = render_template_compose_yaml()
    if app.explicit_json is True:
        app.ok(
            {
                "pinned_version": WEAVIATE_PINNED_VERSION,
                "template": yaml_body,
            }
        )
        return
    click.echo(yaml_body, nl=False)


@local_group.command(
    "status",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl local status\n"
        "  weaviatectl local status --show-env"
    ),
)
@click.option(
    "--show-env",
    is_flag=True,
    default=False,
    help="Include redacted container environment variables for each service.",
)
def local_status(app: CommandContext, show_env: bool) -> None:
    """Show the status, ports, config summary, readiness, and services of the local cluster."""
    manager = LocalManager()
    result = manager.status(show_env=show_env)
    app.drain_warnings(result)
    app.ok(result, text_renderer=lambda: _render_local_status_text(result))


@local_group.command(
    "stop",
    epilog="\b\nExamples:\n  weaviatectl local stop",
)
def local_stop(app: CommandContext) -> None:
    """Stop the managed local Weaviate cluster while preserving its data volume.

    Requires a local Docker endpoint. If any project container lacks the CLI's
    ownership label, no containers are stopped.
    """
    manager = LocalManager()
    result = manager.stop()
    app.ok(result, text_renderer=lambda: _render_stop_text(result))


@local_group.command(
    "logs",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl local logs\n"
        "  weaviatectl local logs --service vectorizer --tail 50"
    ),
)
@click.option(
    "--service",
    default="weaviate",
    show_default=True,
    help="Compose service name to fetch logs from (e.g. weaviate, vectorizer).",
)
@click.option(
    "--tail",
    type=click.IntRange(min=1),
    default=100,
    show_default=True,
    help="Number of recent log lines to return.",
)
def local_logs(
    app: CommandContext,
    service: str,
    tail: int,
) -> None:
    """Print recent logs from a service in the managed local cluster."""
    manager = LocalManager()
    result = manager.logs(service=service, tail=tail)
    app.ok(result, text_renderer=lambda: click.echo(result["logs"]))


@local_group.command(
    "destroy",
    epilog="\b\nExamples:\n  weaviatectl local destroy --yes",
)
@yes_option(
    "Confirm removal of the managed local containers, network, and persistent data volume."
)
def local_destroy(
    app: CommandContext,
    yes: bool,
) -> None:
    """Remove CLI-owned local containers, networks, and volumes.

    Docker images are retained because other projects may use them.

    If any resource in the Compose project lacks the CLI ownership label, nothing
    is removed. Inspect and clean up unmarked legacy stacks manually; --yes does
    not adopt them.
    """
    app.require_confirmation(
        yes=yes,
        message=(
            "Destroying the local cluster permanently deletes its containers "
            "and persistent data volume."
        ),
        hint="Re-run with '--yes' to confirm: weaviatectl local destroy --yes",
    )
    manager = LocalManager()
    result = manager.destroy()
    app.drain_warnings(result)
    app.ok(result, text_renderer=lambda: _render_destroy_text(result))
