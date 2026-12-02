"""Click commands for Weaviate Cloud lifecycle delegated to `wcloud` (`weaviatectl cloud`)."""

from __future__ import annotations

import sys
from typing import Any

import click

from weaviate_cli.cloud import (
    FREE_TIER_LIMITS_SUMMARY,
    WCLOUD_VERSION,
    CloudManager,
    extract_cluster_credentials,
)
from weaviate_cli.errors import CLIError
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
)

_install_wcloud_option = click.option(
    "--install-wcloud",
    is_flag=True,
    default=False,
    help="Download and install pinned wcloud (SHA-256 verified) if not found.",
)


def _make_manager(json_output: bool) -> CloudManager:
    interactive = sys.stdin.isatty() and sys.stdout.isatty() and not json_output
    return CloudManager(
        is_interactive=interactive,
        prompt_fn=(lambda msg: click.confirm(msg, default=False))
        if interactive
        else None,
        progress_callback=lambda msg: click.echo(msg, err=True),
    )


def _render_cluster_text(data: dict[str, Any]) -> None:
    click.echo(f"ID:       {data.get('id', 'unknown')}")
    if data.get("name"):
        click.echo(f"Name:     {data['name']}")
    if data.get("status"):
        click.echo(f"Status:   {data['status']}")
    if data.get("tier"):
        click.echo(f"Tier:     {data['tier']}")
    if data.get("tier_limits") or str(data.get("tier") or "").lower() == "free":
        click.echo(f"Limits:   {FREE_TIER_LIMITS_SUMMARY}")
    if data.get("region"):
        click.echo(f"Region:   {data['region']}")
    url, grpc_url, api_key = extract_cluster_credentials(data)
    if url:
        click.echo(f"URL:      {url}")
    if grpc_url:
        click.echo(f"gRPC URL: {grpc_url}")
    if api_key:
        click.echo(f"API Key:  {api_key}")
    saved = data.get("credentials_saved_to") or []
    if saved:
        click.echo(f"Saved to: {', '.join(saved)}")
    if data.get("one_time_api_key_notice"):
        click.echo(f"\nNotice: {data['one_time_api_key_notice']}")
    if data.get("next_step"):
        click.echo(f"Next:   {data['next_step']}")


def _emit_cluster_result(
    app: CommandContext,
    result: dict[str, Any],
    *,
    key_expected: bool = True,
) -> None:
    app.drain_warnings(result)
    error = None
    if failed := result.get("credential_save_failures"):
        error = CLIError(
            "CREDENTIAL_SAVE_FAILED",
            f"Could not save credentials to: {', '.join(failed)}. The cluster exists; do not retry provisioning.",
        )
    elif not key_expected and extract_cluster_credentials(result)[2]:
        error = CLIError(
            "UNEXPECTED_ONE_TIME_KEY",
            "Cloud returned a one-time key without --wait. Save it from stdout; do not retry provisioning.",
        )
    if error is not None:
        if app.json_output:
            click.echo(error.message, err=True)
        else:
            _render_cluster_text(result)
        app.fail(error, data=result)
    app.ok(
        result,
        text_renderer=lambda: _render_cluster_text(result),
    )


def _render_clusters_text(data: dict[str, Any]) -> None:
    clusters = data.get("clusters") or []
    if not clusters:
        click.echo("No Weaviate Cloud clusters found.")
        return
    for cluster in clusters:
        click.echo(
            f"- {cluster.get('id')}  {cluster.get('name', '')}  "
            f"[{cluster.get('status', 'UNKNOWN')}]  "
            f"region={cluster.get('region', '')}  tier={cluster.get('tier', '')}"
        )


def _render_regions_text(data: dict[str, Any]) -> None:
    regions = data.get("regions") or []
    if not regions:
        click.echo("No regions available.")
        return
    for region in regions:
        default_tag = " (default)" if region.get("is_default") else ""
        click.echo(
            f"- {region.get('id')}{default_tag}: {region.get('name', '')} "
            f"({region.get('cloud_provider', '')}, {region.get('status', '')})"
        )


def _render_whoami_text(data: dict[str, Any]) -> None:
    if data.get("email"):
        click.echo(f"Email:   {data['email']}")
    if data.get("user_id"):
        click.echo(f"User ID: {data['user_id']}")
    if data.get("org_id"):
        click.echo(f"Org ID:  {data['org_id']}")
    if data.get("wcloud_path"):
        click.echo(
            f"wcloud:  {data['wcloud_path']} (source: {data.get('wcloud_source', 'unknown')})"
        )


def _render_install_text(data: dict[str, Any]) -> None:
    if data.get("already_installed"):
        click.echo(f"wcloud v{data['version']} is already installed at {data['path']}.")
    else:
        click.echo(
            f"Installed wcloud v{data['version']} ({data['platform']}) to {data['path']} "
            f"(SHA-256 verified)."
        )


@click.group(
    "cloud", cls=AXGroup, default_requires_sdk=False, default_loads_config=False
)
def cloud_group() -> None:
    """Manage Weaviate Cloud clusters via `wcloud` (auth, regions, create, list, get, status)."""


@cloud_group.command(
    "install-wcloud",
    help=f"Download and SHA-256 verify the pinned wcloud v{WCLOUD_VERSION} binary.",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl cloud install-wcloud\n"
        "  weaviatectl cloud install-wcloud --force"
    ),
)
@click.option(
    "--dir",
    "install_dir",
    type=click.Path(file_okay=False),
    default=None,
    help="Target directory for the wcloud binary (default: ~/.cache/weaviate-cli/bin).",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Re-download and overwrite an existing cached wcloud binary.",
)
def cloud_install_wcloud(
    app: CommandContext,
    install_dir: str | None,
    force: bool,
) -> None:
    manager = _make_manager(app.json_output)
    result = manager.install_wcloud(install_dir=install_dir, force=force)
    app.ok(result, text_renderer=lambda: _render_install_text(result))


@cloud_group.command(
    "login",
    epilog=(
        "\b\n"
        "Requires an interactive terminal with a local browser (127.0.0.1 OAuth loopback).\n"
        "Examples:\n"
        "  weaviatectl cloud login\n"
        "  weaviatectl cloud login --no-launch-browser"
    ),
)
@click.option(
    "--no-launch-browser",
    is_flag=True,
    default=False,
    help="Print the OAuth sign-in URL instead of opening a browser automatically.",
)
@click.option(
    "--timeout",
    type=str,
    default=None,
    help="Maximum wait duration for browser sign-in (e.g. '5m').",
)
@_install_wcloud_option
def cloud_login(
    app: CommandContext,
    no_launch_browser: bool,
    timeout: str | None,
    install_wcloud: bool,
) -> None:
    """Authenticate with Weaviate Cloud via browser OAuth 2.0 PKCE."""
    manager = _make_manager(app.json_output)
    result = manager.login(
        no_launch_browser=no_launch_browser,
        timeout=timeout,
        allow_install=install_wcloud,
    )
    app.ok(result, text_renderer=lambda: click.echo("Logged in to Weaviate Cloud."))


@cloud_group.command(
    "whoami",
    epilog="\b\nExamples:\n  weaviatectl cloud whoami",
)
@_install_wcloud_option
def cloud_whoami(app: CommandContext, install_wcloud: bool) -> None:
    """Show the current authenticated Weaviate Cloud identity."""
    manager = _make_manager(app.json_output)
    result = manager.whoami(allow_install=install_wcloud)
    app.ok(result, text_renderer=lambda: _render_whoami_text(result))


@cloud_group.command(
    "logout",
    epilog="\b\nExamples:\n  weaviatectl cloud logout",
)
@_install_wcloud_option
def cloud_logout(app: CommandContext, install_wcloud: bool) -> None:
    """Revoke and forget local Weaviate Cloud credentials."""
    manager = _make_manager(app.json_output)
    result = manager.logout(allow_install=install_wcloud)
    app.ok(result, text_renderer=lambda: click.echo("Logged out of Weaviate Cloud."))


@cloud_group.command(
    "regions",
    epilog="\b\nExamples:\n  weaviatectl cloud regions",
)
@_install_wcloud_option
def cloud_regions(app: CommandContext, install_wcloud: bool) -> None:
    """List available Weaviate Cloud regions."""
    manager = _make_manager(app.json_output)
    result = manager.list_regions(allow_install=install_wcloud)
    app.ok(result, text_renderer=lambda: _render_regions_text(result))


@cloud_group.command(
    "create",
    epilog=(
        "\b\n"
        "IMPORTANT — One-time admin API key:\n"
        "  Weaviate Cloud returns the cluster's admin API key ONCE when the cluster\n"
        "  reaches READY (via --wait, or on the first 'cloud get <id>'). Neither\n"
        "  wcloud nor weaviatectl stores it automatically. With --wait, choose\n"
        "  --write-env, --write-config, or --include-key. Use a durable, gitignored\n"
        "  destination. If all saves fail after issuance, recover the key from\n"
        "  stdout on exit 1; do not retry provisioning.\n"
        "\b\n"
        "Examples:\n"
        "  weaviatectl cloud create --name demo --region eu-central-1 --wait --write-env .env.cloud\n"
        "  weaviatectl cloud create --name demo\n"
        "  weaviatectl cloud get <cluster-id> --write-env .env.cloud"
    ),
)
@click.option(
    "--name", type=str, default=None, help="Cluster name (auto-generated if omitted)."
)
@click.option(
    "--region",
    type=str,
    default=None,
    help="Region ID from 'weaviatectl cloud regions' (default: eu-central-1).",
)
@click.option(
    "--tier",
    type=str,
    default=None,
    help=(
        "Cluster tier (default: free — 1 collection, 3 tenants/collection, "
        "100k objects, hfresh only, no backups)."
    ),
)
@click.option(
    "--include-key",
    is_flag=True,
    help="Include the plaintext one-time key in stdout (requires --wait).",
)
@click.option(
    "--wait",
    is_flag=True,
    default=False,
    help="Wait for READY; requires --write-env, --write-config, or --include-key.",
)
@click.option(
    "--timeout",
    type=str,
    default=None,
    help="Maximum wait time for READY (e.g. '15m'; requires --wait).",
)
@click.option(
    "--write-env",
    "write_env",
    type=click.Path(dir_okay=False),
    default=None,
    help="Create a new .env file with WEAVIATE_URL and the one-time WEAVIATE_API_KEY (mode 0600; requires --wait).",
)
@click.option(
    "--write-config",
    "write_config",
    type=click.Path(dir_okay=False),
    default=None,
    help="Create a new JSON config file with the cluster URL and one-time API key (mode 0600; requires --wait).",
)
@_install_wcloud_option
def cloud_create(
    app: CommandContext,
    name: str | None,
    region: str | None,
    tier: str | None,
    wait: bool,
    timeout: str | None,
    include_key: bool,
    write_env: str | None,
    write_config: str | None,
    install_wcloud: bool,
) -> None:
    """Create a Weaviate Cloud cluster (use --wait --write-env .env.cloud to capture the one-time key)."""
    manager = _make_manager(app.json_output)
    result = manager.create_cluster(
        name=name,
        region=region,
        tier=tier,
        wait=wait,
        timeout=timeout,
        include_key=include_key,
        write_env=write_env,
        write_config=write_config,
        allow_install=install_wcloud,
    )
    _emit_cluster_result(app, result, key_expected=wait)


@cloud_group.command(
    "list",
    epilog="\b\nExamples:\n  weaviatectl cloud list",
)
@_install_wcloud_option
def cloud_list(app: CommandContext, install_wcloud: bool) -> None:
    """List Weaviate Cloud clusters in your organization."""
    manager = _make_manager(app.json_output)
    result = manager.list_clusters(allow_install=install_wcloud)
    app.ok(result, text_renderer=lambda: _render_clusters_text(result))


@cloud_group.command(
    "get",
    epilog=(
        "\b\n"
        "IMPORTANT — One-time admin API key:\n"
        "  When a cluster was created without --wait, the first 'cloud get <id>'\n"
        "  after READY can return the one-time admin API key. Choose --write-env,\n"
        "  --write-config, or --include-key before fetching. If all saves fail,\n"
        "  recover the key from stdout on exit 1.\n"
        "\b\n"
        "Examples:\n"
        "  weaviatectl cloud status <cluster-id>   # poll without consuming a key\n"
        "  weaviatectl cloud get <cluster-id> --write-env .env.cloud"
    ),
)
@click.argument("cluster_id")
@click.option(
    "--include-key",
    is_flag=True,
    help="Include the plaintext one-time key in stdout, if returned.",
)
@click.option(
    "--write-env",
    "write_env",
    type=click.Path(dir_okay=False),
    default=None,
    help="Reserve a new .env file path. If a one-time API key is returned, save WEAVIATE_URL and WEAVIATE_API_KEY there (mode 0600).",
)
@click.option(
    "--write-config",
    "write_config",
    type=click.Path(dir_okay=False),
    default=None,
    help="Reserve a new JSON config file path. If a one-time API key is returned, save credentials there (mode 0600).",
)
@_install_wcloud_option
def cloud_get(
    app: CommandContext,
    cluster_id: str,
    include_key: bool,
    write_env: str | None,
    write_config: str | None,
    install_wcloud: bool,
) -> None:
    """Fetch details for a Weaviate Cloud cluster (including one-time API key on first READY read)."""
    manager = _make_manager(app.json_output)
    result = manager.get_cluster(
        cluster_id,
        include_key=include_key,
        write_env=write_env,
        write_config=write_config,
        allow_install=install_wcloud,
    )
    _emit_cluster_result(app, result)


@cloud_group.command(
    "status",
    epilog="\b\nExamples:\n  weaviatectl cloud status <cluster-id>",
)
@click.argument("cluster_id")
@_install_wcloud_option
def cloud_status(
    app: CommandContext,
    cluster_id: str,
    install_wcloud: bool,
) -> None:
    """Check the provisioning lifecycle status of a Weaviate Cloud cluster."""
    manager = _make_manager(app.json_output)
    result = manager.cluster_status(cluster_id, allow_install=install_wcloud)
    app.ok(
        result,
        text_renderer=lambda: click.echo(
            f"Cluster {result.get('id')}: {result.get('status')}"
        ),
    )
