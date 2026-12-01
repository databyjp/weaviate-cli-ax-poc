"""Click commands for the 'backup' resource group."""

from __future__ import annotations

import asyncio

import click
from prettytable import PrettyTable

from weaviate_cli.defaults import (
    COMPRESSION_LEVEL_CHOICES,
    CancelBackupDefaults,
    CreateBackupDefaults,
    GetBackupDefaults,
    RestoreBackupDefaults,
)
from weaviate_cli.identifiers import (
    BACKUP_OR_EXPORT_ID,
    resource_names,
    unqualified_collections,
)
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
    yes_option,
)

BACKUP_BACKENDS = ["s3", "gcs", "azure", "filesystem"]


def _backend_option(default: str):
    return click.option(
        "--backend",
        default=default,
        type=click.Choice(BACKUP_BACKENDS),
        help=f"Backup storage backend (default: '{default}').",
    )


def _emit_job_result(
    app: CommandContext,
    *,
    backup_id: str,
    backend: str,
    job_status: str,
) -> None:
    completed = job_status == "SUCCESS"
    if completed:
        action = "created" if app.command == "backup create" else "restored"
        message = f"Backup '{backup_id}' {action} successfully on {backend} (status: {job_status})."
    else:
        message = f"Submitted {app.command} for '{backup_id}' on {backend} (status: {job_status})."
    app.ok(
        {
            "status": "success" if completed else "submitted",
            "backup_id": backup_id,
            "job_status": job_status,
            "backend": backend,
            "message": message,
        },
        text_renderer=lambda: click.echo(message),
    )


def _render_backup(result: dict) -> None:
    click.echo(f"Backup ID: {result['backup_id']}")
    click.echo(f"Backup Path: {result['path']}")
    click.echo(f"Backup Status: {result['status']}")
    if result.get("error"):
        click.echo(f"Job error: {result['error']}")
    if "collections" in result:
        click.echo(f"Collections: {result['collections']}")


def _render_backups(result: dict) -> None:
    rows = result["backups"]
    if not rows:
        click.echo(f"No backups found on backend '{result['backend']}'.")
    else:
        table = PrettyTable()
        table.field_names = [
            "Backup ID",
            "Status",
            "Collections",
            "Started At",
            "Size (GB)",
        ]
        table.align = "l"
        for row in rows:
            cols_str = ", ".join(row["collections"]) if row["collections"] else "-"
            table.add_row(
                [
                    row["backup_id"],
                    row["status"],
                    cols_str,
                    row["started_at"] or "-",
                    f"{row['size_gb']:.4f}"
                    if isinstance(row["size_gb"], (int, float))
                    else "-",
                ]
            )
        click.echo(table)
        click.echo(f"Total: {len(rows)} backup(s)")


@click.group("backup", cls=AXGroup)
def backup_group() -> None:
    """Manage backups and restores in Weaviate."""


@backup_group.command(
    "list",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviate-cli backup list --backend s3\n"
        "  weaviate-cli backup list --backend filesystem --sort-asc"
    ),
)
@_backend_option(GetBackupDefaults.backend)
@click.option(
    "--sort-asc",
    is_flag=True,
    default=False,
    help="Sort backups by starting time ascending.",
)
def list_backups_cli(
    app: CommandContext,
    backend: str,
    sort_asc: bool,
) -> None:
    """List existing backups for a storage backend."""
    from weaviate_cli.managers.backup_manager import BackupManager

    with app.sdk_client() as client:
        backup_manager = BackupManager(client)
        result = backup_manager.list_backups(
            backend=backend, sort_asc=True if sort_asc else None
        )
    app.ok(result, text_renderer=lambda: _render_backups(result))


@backup_group.command(
    "create",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviate-cli backup create bk-2026 --backend s3 --include Articles\n"
        "  weaviate-cli backup create bk-rbac --backend azure --bucket backups --path prod/2026 --compression-level zstd-default --include-roles Admin"
    ),
)
@click.argument("backup_id")
@_backend_option(CreateBackupDefaults.backend)
@click.option(
    "--include",
    default=CreateBackupDefaults.include,
    callback=unqualified_collections,
    help="Comma separated list of collections to include in the backup.",
)
@click.option(
    "--exclude",
    default=CreateBackupDefaults.exclude,
    callback=unqualified_collections,
    help="Comma separated list of collections to exclude from the backup.",
)
@click.option(
    "--cpu-for-backup",
    default=CreateBackupDefaults.cpu_for_backup,
    type=int,
    help=f"Percentage of CPU to use for the backup (default: {CreateBackupDefaults.cpu_for_backup}).",
)
@click.option(
    "--compression-level",
    default=CreateBackupDefaults.compression_level,
    type=click.Choice(list(COMPRESSION_LEVEL_CHOICES), case_sensitive=False),
    help="Backup compression level (e.g. default, best-speed, best-compression, zstd-default, no-compression).",
)
@click.option(
    "--bucket",
    default=CreateBackupDefaults.bucket,
    help="Custom storage bucket/container name (s3, gcs, azure; requires --path).",
)
@click.option(
    "--path",
    default=CreateBackupDefaults.path,
    help="Custom storage path within the backend or bucket.",
)
@click.option(
    "--include-roles",
    default=CreateBackupDefaults.include_roles,
    callback=resource_names,
    help="Comma separated list of RBAC role names to include in the backup.",
)
@click.option(
    "--include-users",
    default=CreateBackupDefaults.include_users,
    callback=resource_names,
    help="Comma separated list of DB user IDs to include in the backup.",
)
@click.option(
    "--incremental-base-backup-id",
    default=CreateBackupDefaults.incremental_base_backup_id,
    help="Backup ID of the previous backup to create an incremental backup from.",
)
def create_backup_cli(
    app: CommandContext,
    backup_id: str,
    backend: str,
    include: list[str] | None,
    exclude: list[str] | None,
    cpu_for_backup: int,
    compression_level: str | None,
    bucket: str | None,
    path: str | None,
    include_roles: list[str] | None,
    include_users: list[str] | None,
    incremental_base_backup_id: str | None,
) -> None:
    """Create a backup in Weaviate."""
    from weaviate_cli.managers.backup_manager import BackupManager

    with app.sdk_client() as client:
        backup_manager = BackupManager(client)
        status = backup_manager.create_backup(
            backend=backend,
            backup_id=backup_id,
            include=include,
            exclude=exclude,
            cpu_for_backup=cpu_for_backup,
            compression_level=compression_level,
            bucket=bucket,
            path=path,
            include_roles=include_roles,
            include_users=include_users,
            incremental_base_backup_id=incremental_base_backup_id,
        )
    _emit_job_result(
        app,
        backup_id=backup_id,
        backend=backend,
        job_status=status,
    )


@backup_group.command("get")
@click.argument("backup_id")
@_backend_option(GetBackupDefaults.backend)
@click.option(
    "--restore",
    is_flag=True,
    default=GetBackupDefaults.restore,
    help="Get the status of the restoration job instead of the backup job.",
)
@click.option(
    "--bucket",
    default=None,
    help="Custom storage bucket/container name (s3, gcs, azure; requires --path).",
)
@click.option(
    "--path",
    default=None,
    help="Custom storage path within the backend or bucket.",
)
@click.option(
    "--wait-seconds",
    type=click.IntRange(min=1),
    help="Poll for terminal status for up to this many seconds; otherwise check once.",
)
def get_backup_cli(
    app: CommandContext,
    backup_id: str,
    backend: str,
    restore: bool,
    bucket: str | None,
    path: str | None,
    wait_seconds: int | None,
) -> None:
    """Get backup status (or restore job status with --restore)."""
    from weaviate_cli.managers.backup_manager import BackupManager, wait_for_backup

    if wait_seconds is None:
        with app.sdk_client() as client:
            result = BackupManager(client).get_backup(
                backend=backend,
                backup_id=backup_id,
                restore=restore,
                bucket=bucket,
                path=path,
            )
    else:
        result = asyncio.run(
            wait_for_backup(
                app.config.get_async_client(),
                backup_id,
                backend,
                restore=restore,
                bucket=bucket,
                path=path,
                seconds=wait_seconds,
                on_warning=app.warn,
            )
        )
    app.ok(result, text_renderer=lambda: _render_backup(result))


@backup_group.command(
    "restore",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviate-cli backup restore bk-2026 --backend s3 --yes\n"
        "  weaviate-cli backup restore bk-rbac --backend s3 --roles-restore all --users-restore all --cpu-for-restore 60 --yes"
    ),
)
@click.argument("backup_id")
@_backend_option(RestoreBackupDefaults.backend)
@click.option(
    "--include",
    default=RestoreBackupDefaults.include,
    callback=unqualified_collections,
    help="Comma separated list of collections to include in restore.",
)
@click.option(
    "--exclude",
    default=RestoreBackupDefaults.exclude,
    callback=unqualified_collections,
    help="Comma separated list of collections to exclude from restore.",
)
@click.option(
    "--override-alias",
    is_flag=True,
    default=RestoreBackupDefaults.override_alias,
    help="Override existing collection aliases during restore.",
)
@click.option(
    "--roles-restore",
    default=RestoreBackupDefaults.roles_restore,
    type=click.Choice(["all", "none", "noRestore"], case_sensitive=False),
    help="Restore RBAC roles from backup ('all' or 'none'/'noRestore').",
)
@click.option(
    "--users-restore",
    default=RestoreBackupDefaults.users_restore,
    type=click.Choice(["all", "none", "noRestore"], case_sensitive=False),
    help="Restore DB users from backup ('all' or 'none'/'noRestore').",
)
@click.option(
    "--cpu-for-restore",
    default=RestoreBackupDefaults.cpu_for_restore,
    type=int,
    help="Percentage of CPU to allocate for the restore.",
)
@click.option(
    "--bucket",
    default=RestoreBackupDefaults.bucket,
    help="Custom storage bucket/container name (s3, gcs, azure; requires --path).",
)
@click.option(
    "--path",
    default=RestoreBackupDefaults.path,
    help="Custom storage path within the backend or bucket.",
)
@yes_option("Confirm restoring the backup onto the cluster.")
def restore_backup_cli(
    app: CommandContext,
    backup_id: str,
    backend: str,
    include: list[str] | None,
    exclude: list[str] | None,
    override_alias: bool,
    roles_restore: str | None,
    users_restore: str | None,
    cpu_for_restore: int | None,
    bucket: str | None,
    path: str | None,
    yes: bool,
) -> None:
    """Restore a backup in Weaviate (requires --yes)."""
    from weaviate_cli.managers.backup_manager import BackupManager

    app.require_confirmation(
        yes=yes,
        message=f"Restoring backup '{backup_id}' modifies cluster data and requires --yes.",
    )

    with app.sdk_client() as client:
        backup_manager = BackupManager(client)
        status = backup_manager.restore_backup(
            backend=backend,
            backup_id=backup_id,
            include=include,
            exclude=exclude,
            override_alias=override_alias,
            roles_restore=roles_restore,
            users_restore=users_restore,
            cpu_for_restore=cpu_for_restore,
            bucket=bucket,
            path=path,
        )
    _emit_job_result(
        app,
        backup_id=backup_id,
        backend=backend,
        job_status=status,
    )


@backup_group.command(
    "cancel",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviate-cli backup cancel bk-2026 --backend s3\n"
        "  weaviate-cli backup cancel bk-2026 --backend s3 --restore"
    ),
)
@click.argument("backup_id", type=BACKUP_OR_EXPORT_ID)
@_backend_option(CancelBackupDefaults.backend)
@click.option(
    "--restore",
    is_flag=True,
    default=CancelBackupDefaults.restore,
    help="Cancel an in-progress restore operation instead of a backup creation.",
)
@click.option(
    "--bucket",
    default=CancelBackupDefaults.bucket,
    help="Custom storage bucket/container name (s3, gcs, azure; requires --path).",
)
@click.option(
    "--path",
    default=CancelBackupDefaults.path,
    help="Custom storage path within the backend or bucket.",
)
def cancel_backup_cli(
    app: CommandContext,
    backup_id: str,
    backend: str,
    restore: bool,
    bucket: str | None,
    path: str | None,
) -> None:
    """Cancel an in-progress backup (or restore with --restore) in Weaviate."""
    from weaviate_cli.managers.backup_manager import BackupManager

    with app.sdk_client() as client:
        backup_manager = BackupManager(client)
        backup_manager.cancel_backup(
            backend=backend,
            backup_id=backup_id,
            restore=restore,
            bucket=bucket,
            path=path,
        )
    app.ok_message(
        f"{'Backup restore' if restore else 'Backup'} '{backup_id}' cancelled successfully in Weaviate."
    )
