"""Click commands for the 'export' resource group."""

from __future__ import annotations

import asyncio

import click

from weaviate_cli.defaults import (
    CancelExportCollectionDefaults,
    CreateExportCollectionDefaults,
    GetExportCollectionDefaults,
)
from weaviate_cli.identifiers import BACKUP_OR_EXPORT_ID, unqualified_collections
from weaviate_cli.runtime import (
    DEFAULT_CONTEXT_SETTINGS,
    AXGroup,
    emit_success,
    emit_success_message,
    emit_warning,
    get_runtime,
    handle_command_error,
    leaf_json_option,
    sdk_client,
)


def _render_export_status(result: dict) -> None:
    click.echo(f"Export ID: {result['export_id']}")
    click.echo(f"Backend: {result['backend']}")
    click.echo(f"Path: {result['path']}")
    click.echo(f"Status: {result['status']}")
    if result["collections"]:
        click.echo(f"Collections: {', '.join(result['collections'])}")
    if result.get("started_at"):
        click.echo(f"Started at: {result.get('started_at')}")
    if result.get("error"):
        click.echo(f"Error: {result.get('error')}")
    if result.get("took_in_ms") is not None:
        click.echo(f"Took: {result.get('took_in_ms')}ms")
    if "shard_status" in result:
        click.echo("Shard Status:")
        for collection, shards in result["shard_status"].items():
            click.echo(f"  {collection}:")
            for shard, progress in shards.items():
                status_line = f"    {shard}: {progress['status']} ({progress['objects_exported']} objects)"
                if progress.get("error"):
                    status_line += f" - Error: {progress.get('error')}"
                if progress.get("skip_reason"):
                    status_line += f" - Skipped: {progress.get('skip_reason')}"
                click.echo(status_line)


def _render_export_created(export_id: str, result: dict) -> None:
    click.echo(f"Export '{export_id}' on {result['backend']}: {result['status']}.")
    if result["collections"]:
        click.echo(f"Collections: {', '.join(result['collections'])}")


@click.group("export", cls=AXGroup)
def export_group() -> None:
    """Manage collection exports in Weaviate."""


@export_group.command("create", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("export_id")
@click.option(
    "--backend",
    default=CreateExportCollectionDefaults.backend,
    type=click.Choice(["filesystem", "s3", "gcs", "azure"]),
    help=f"Export storage backend (default: '{CreateExportCollectionDefaults.backend}').",
)
@click.option(
    "--file-format",
    default=CreateExportCollectionDefaults.file_format,
    type=click.Choice(["parquet"]),
    help=f"Export file format (default: '{CreateExportCollectionDefaults.file_format}').",
)
@click.option(
    "--include",
    default=CreateExportCollectionDefaults.include,
    callback=unqualified_collections,
    help="Comma separated list of collections to include in the export.",
)
@click.option(
    "--exclude",
    default=CreateExportCollectionDefaults.exclude,
    callback=unqualified_collections,
    help="Comma separated list of collections to exclude from the export.",
)
@leaf_json_option
@click.pass_context
def create_export_cli(
    ctx: click.Context,
    export_id: str,
    backend: str,
    file_format: str,
    include: list[str] | None,
    exclude: list[str] | None,
    json_output: bool | None,
) -> None:
    """Export collections to Parquet on a self-hosted server with EXPORT_ENABLED=true.

    For filesystem exports, set EXPORT_DEFAULT_PATH to a directory writable by
    the server. BACKUP_FILESYSTEM_PATH configures backups, not exports.
    """
    from weaviate_cli.managers.export_manager import ExportManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "export create"
    try:
        with sdk_client(ctx, runtime) as client:
            export_manager = ExportManager(client)
            result = export_manager.create_export(
                export_id=export_id,
                backend=backend,
                file_format=file_format,
                include=include,
                exclude=exclude,
            )
        emit_success(
            runtime,
            result,
            command=command,
            text_renderer=lambda: _render_export_created(export_id, result),
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@export_group.command("get", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("export_id")
@click.option(
    "--backend",
    default=GetExportCollectionDefaults.backend,
    type=click.Choice(["filesystem", "s3", "gcs", "azure"]),
    help=f"Export storage backend (default: '{GetExportCollectionDefaults.backend}').",
)
@click.option(
    "--wait-seconds",
    type=click.IntRange(min=1),
    help="Poll for terminal status for up to this many seconds; otherwise check once.",
)
@leaf_json_option
@click.pass_context
def get_export_cli(
    ctx: click.Context,
    export_id: str,
    backend: str,
    wait_seconds: int | None,
    json_output: bool | None,
) -> None:
    """Get the status of a collection export."""
    from weaviate_cli.managers.export_manager import ExportManager, wait_for_export

    runtime = get_runtime(ctx, json_override=json_output)
    command = "export get"
    try:
        if wait_seconds is None:
            with sdk_client(ctx, runtime) as client:
                result = ExportManager(client).get_export_status(
                    export_id=export_id, backend=backend
                )
        else:
            result = asyncio.run(
                wait_for_export(
                    ctx.obj["config"].get_async_client(),
                    export_id,
                    backend,
                    wait_seconds,
                    on_warning=lambda message: emit_warning(runtime, message),
                )
            )
        emit_success(
            runtime,
            result,
            command=command,
            text_renderer=lambda: _render_export_status(result),
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@export_group.command("cancel", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("export_id", type=BACKUP_OR_EXPORT_ID)
@click.option(
    "--backend",
    default=CancelExportCollectionDefaults.backend,
    type=click.Choice(["filesystem", "s3", "gcs", "azure"]),
    help=f"Export storage backend (default: '{CancelExportCollectionDefaults.backend}').",
)
@leaf_json_option
@click.pass_context
def cancel_export_cli(
    ctx: click.Context,
    export_id: str,
    backend: str,
    json_output: bool | None,
) -> None:
    """Cancel an in-progress collection export."""
    from weaviate_cli.managers.export_manager import ExportManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "export cancel"
    try:
        with sdk_client(ctx, runtime) as client:
            export_manager = ExportManager(client)
            export_manager.cancel_export(export_id=export_id, backend=backend)
        emit_success_message(
            runtime, command, f"Export '{export_id}' canceled successfully."
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)
