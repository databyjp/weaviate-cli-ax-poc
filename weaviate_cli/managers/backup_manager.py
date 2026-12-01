from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Literal

import semver
from weaviate.backup.backup import (
    BackupCompressionLevel,
    BackupConfigCreate,
    BackupConfigRestore,
    BackupReturn,
    BackupStatusReturn,
    BackupStorage,
)
from weaviate.classes.backup import BackupLocation
from weaviate.client import WeaviateAsyncClient, WeaviateClient

from weaviate_cli.defaults import (
    COMPRESSION_LEVEL_CHOICES,
    CancelBackupDefaults,
    CreateBackupDefaults,
    GetBackupDefaults,
    RestoreBackupDefaults,
)
from weaviate_cli.errors import CLIError, ExitCode

COMPRESSION_LEVEL_MAP: dict[str, BackupCompressionLevel] = {
    "default": BackupCompressionLevel.DEFAULT,
    "defaultcompression": BackupCompressionLevel.DEFAULT,
    "best-speed": BackupCompressionLevel.BEST_SPEED,
    "bestspeed": BackupCompressionLevel.BEST_SPEED,
    "best-compression": BackupCompressionLevel.BEST_COMPRESSION,
    "bestcompression": BackupCompressionLevel.BEST_COMPRESSION,
    "zstd-best-speed": BackupCompressionLevel.ZSTD_BEST_SPEED,
    "zstdbestspeed": BackupCompressionLevel.ZSTD_BEST_SPEED,
    "zstd-default": BackupCompressionLevel.ZSTD_DEFAULT,
    "zstddefaultcompression": BackupCompressionLevel.ZSTD_DEFAULT,
    "zstd-best-compression": BackupCompressionLevel.ZSTD_BEST_COMPRESSION,
    "zstdbestcompression": BackupCompressionLevel.ZSTD_BEST_COMPRESSION,
    "no-compression": BackupCompressionLevel.NO_COMPRESSION,
    "nocompression": BackupCompressionLevel.NO_COMPRESSION,
}


def _normalize_rbac_restore(
    value: str | None, *, flag_name: str
) -> Literal["noRestore", "all"] | None:
    if value is None:
        return None
    low = value.lower()
    if low in ("none", "norestore"):
        return "noRestore"
    if low == "all":
        return "all"
    raise CLIError(
        code="INVALID_RESTORE_OPTION",
        message=f"Invalid value '{value}' for {flag_name}.",
        exit_code=ExitCode.USAGE,
        hint="Use 'all' or 'none' (or 'noRestore').",
    )


def _resolve_compression_level(value: str | None) -> BackupCompressionLevel | None:
    if value is None:
        return None
    resolved = COMPRESSION_LEVEL_MAP.get(value.lower())
    if resolved is None:
        raise CLIError(
            code="INVALID_COMPRESSION_LEVEL",
            message=f"Invalid compression level '{value}'.",
            exit_code=ExitCode.USAGE,
            hint=f"Valid values: {', '.join(COMPRESSION_LEVEL_CHOICES)}.",
        )
    return resolved


def _build_backup_location(
    backend: str,
    bucket: str | None,
    path: str | None,
) -> Any:
    if bucket is None and path is None:
        return None
    backend_low = backend.lower()
    if backend_low == "filesystem":
        if bucket is not None:
            raise CLIError(
                code="INVALID_BACKUP_LOCATION",
                message="--bucket cannot be used with the 'filesystem' backend.",
                exit_code=ExitCode.USAGE,
                hint="Use --path alone for filesystem backup locations.",
            )
        assert path is not None
        return BackupLocation.FileSystem(path=path)

    if not bucket or not path:
        raise CLIError(
            code="INVALID_BACKUP_LOCATION",
            message=f"Both --bucket and --path are required for custom '{backend_low}' backup locations.",
            exit_code=ExitCode.USAGE,
        )
    if backend_low == "s3":
        return BackupLocation.S3(bucket=bucket, path=path)
    if backend_low == "gcs":
        return BackupLocation.GCP(bucket=bucket, path=path)
    if backend_low == "azure":
        return BackupLocation.Azure(bucket=bucket, path=path)
    raise CLIError(
        code="INVALID_BACKEND",
        message=f"Unsupported backup backend '{backend}'.",
        exit_code=ExitCode.USAGE,
    )


def _job_status(result: BackupReturn) -> str:
    status = result.status.value
    if status in {"FAILED", "CANCELED"}:
        raise CLIError(
            "BACKUP_JOB_UNSUCCESSFUL",
            f"Backup '{result.backup_id}' returned status '{status}'.",
        )
    return status


def _backup_status_data(backup: BackupStatusReturn) -> dict:
    data: dict = {
        "backup_id": backup.backup_id,
        "path": backup.path,
        "status": backup.status.value,
    }
    if isinstance(backup.error, str) and backup.error:
        data["error"] = backup.error
    if isinstance(backup, BackupReturn):
        data["collections"] = backup.collections
    return data


async def wait_for_backup(
    client: WeaviateAsyncClient,
    backup_id: str,
    backend: str,
    *,
    restore: bool,
    bucket: str | None,
    path: str | None,
    seconds: int,
    on_warning: Callable[[str], None] = logging.getLogger(__name__).warning,
) -> dict:
    """Observe the specified backup or restore at its original storage location."""
    from weaviate_cli.managers.job_wait import wait_for_job

    location = _build_backup_location(backend, bucket, path)
    get_status = (
        client.backup.get_restore_status if restore else client.backup.get_create_status
    )

    async def read_status() -> dict:
        return _backup_status_data(
            await get_status(
                backup_id=backup_id,
                backend=BackupStorage(backend),
                backup_location=location,
            )
        )

    return await wait_for_job(
        client,
        read_status,
        job={
            "operation": "backup restore" if restore else "backup create",
            "id": backup_id,
            "backend": backend,
            "bucket": bucket,
            "path": path,
        },
        seconds=seconds,
        on_warning=on_warning,
    )


class BackupManager:
    def __init__(self, client: WeaviateClient) -> None:
        self.client: WeaviateClient = client

    def list_backups(
        self,
        backend: str = GetBackupDefaults.backend,
        sort_asc: bool | None = None,
    ) -> dict[str, Any]:
        """Return backup rows and their total for one backend."""
        storage = BackupStorage(backend.lower())
        raw_backups = self.client.backup.list_backups(
            backend=storage,
            sort_by_starting_time_asc=sort_asc,
        )
        rows: list[dict[str, Any]] = []
        for entry in raw_backups:
            status_val = getattr(entry.status, "value", str(entry.status))
            row: dict[str, Any] = {
                "backup_id": entry.backup_id,
                "status": str(status_val),
                "collections": list(entry.collections or []),
                "started_at": str(entry.started_at) if entry.started_at else None,
                "completed_at": str(entry.completed_at) if entry.completed_at else None,
                "size_gb": entry.size,
            }
            inc_base = getattr(entry, "incremental_base_backup_id", None)
            if inc_base:
                row["incremental_base_backup_id"] = inc_base
            rows.append(row)

        return {"backend": storage.value, "backups": rows, "total": len(rows)}

    def create_backup(
        self,
        backup_id: str | None = CreateBackupDefaults.backup_id,
        backend: str = CreateBackupDefaults.backend,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        cpu_for_backup: int = CreateBackupDefaults.cpu_for_backup,
        compression_level: str | None = CreateBackupDefaults.compression_level,
        bucket: str | None = CreateBackupDefaults.bucket,
        path: str | None = CreateBackupDefaults.path,
        include_roles: list[str] | None = None,
        include_users: list[str] | None = None,
        incremental_base_backup_id: (
            str | None
        ) = CreateBackupDefaults.incremental_base_backup_id,
    ) -> str:
        """Submit a backup once and return the server's observed job status."""
        if not backup_id:
            raise CLIError(
                code="MISSING_BACKUP_ID",
                message="Backup ID is required.",
                exit_code=ExitCode.USAGE,
            )
        version = semver.Version.parse(self.client.get_meta()["version"])
        for collection in include or ():
            if not self.client.collections.exists(collection):
                raise CLIError(
                    "COLLECTION_NOT_FOUND",
                    f"Collection '{collection}' does not exist in Weaviate. Cannot include in backup.",
                    exit_code=ExitCode.NOT_FOUND,
                    hint="Run 'weaviate-cli collection list' to see existing collections.",
                )
        for collection in exclude or ():
            if not self.client.collections.exists(collection):
                raise CLIError(
                    "COLLECTION_NOT_FOUND",
                    f"Collection '{collection}' does not exist in Weaviate. Cannot exclude from backup.",
                    exit_code=ExitCode.NOT_FOUND,
                    hint="Run 'weaviate-cli collection list' to see existing collections.",
                )

        resolved_compression = _resolve_compression_level(compression_level)
        backup_location = _build_backup_location(backend, bucket, path)

        config = (
            BackupConfigCreate(
                cpu_percentage=cpu_for_backup,
                compression_level=resolved_compression,
            )
            if version.compare(semver.Version.parse("1.25.0")) > 0
            else None
        )

        create_kwargs: dict[str, Any] = {
            "backup_id": backup_id,
            "backend": BackupStorage(backend.lower()),
            "incremental_base_backup_id": incremental_base_backup_id,
            "include_collections": include,
            "exclude_collections": exclude,
            "wait_for_completion": False,
            "config": config,
        }
        if backup_location is not None:
            create_kwargs["backup_location"] = backup_location
        if include_roles is not None:
            create_kwargs["include_roles"] = include_roles
        if include_users is not None:
            create_kwargs["include_users"] = include_users

        return _job_status(self.client.backup.create(**create_kwargs))

    def restore_backup(
        self,
        backup_id: str | None = RestoreBackupDefaults.backup_id,
        backend: str = RestoreBackupDefaults.backend,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        override_alias: bool = RestoreBackupDefaults.override_alias,
        roles_restore: str | None = RestoreBackupDefaults.roles_restore,
        users_restore: str | None = RestoreBackupDefaults.users_restore,
        cpu_for_restore: int | None = RestoreBackupDefaults.cpu_for_restore,
        bucket: str | None = RestoreBackupDefaults.bucket,
        path: str | None = RestoreBackupDefaults.path,
    ) -> str:
        """Submit a restore once and return the server's observed job status."""
        if not backup_id:
            raise CLIError(
                code="MISSING_BACKUP_ID",
                message="Backup ID is required.",
                exit_code=ExitCode.USAGE,
            )

        norm_roles = _normalize_rbac_restore(roles_restore, flag_name="--roles-restore")
        norm_users = _normalize_rbac_restore(users_restore, flag_name="--users-restore")
        backup_location = _build_backup_location(backend, bucket, path)

        restore_kwargs: dict[str, Any] = {
            "backup_id": backup_id,
            "backend": BackupStorage(backend.lower()),
            "include_collections": include,
            "exclude_collections": exclude,
            "overwrite_alias": override_alias,
            "wait_for_completion": False,
        }
        if norm_roles is not None:
            restore_kwargs["roles_restore"] = norm_roles
        if norm_users is not None:
            restore_kwargs["users_restore"] = norm_users
        if cpu_for_restore is not None:
            restore_kwargs["config"] = BackupConfigRestore(
                cpu_percentage=cpu_for_restore
            )
        if backup_location is not None:
            restore_kwargs["backup_location"] = backup_location

        return _job_status(self.client.backup.restore(**restore_kwargs))

    def get_backup(
        self,
        backend: str = GetBackupDefaults.backend,
        backup_id: str | None = GetBackupDefaults.backup_id,
        restore: bool = GetBackupDefaults.restore,
        bucket: str | None = None,
        path: str | None = None,
    ) -> dict[str, str | list[str]]:
        """Return backup or restore status, including collection names when available."""
        if backup_id is None:
            raise CLIError(
                "MISSING_BACKUP_ID",
                "Backup ID is required.",
                exit_code=ExitCode.USAGE,
                hint="Use 'weaviate-cli backup list' to list backups.",
            )

        backup_location = _build_backup_location(backend, bucket, path)
        get_status = (
            self.client.backup.get_restore_status
            if restore
            else self.client.backup.get_create_status
        )
        status_kwargs: dict[str, Any] = {
            "backup_id": backup_id,
            "backend": BackupStorage(backend.lower()),
        }
        if backup_location is not None:
            status_kwargs["backup_location"] = backup_location
        return _backup_status_data(get_status(**status_kwargs))

    def cancel_backup(
        self,
        backend: str = CancelBackupDefaults.backend,
        backup_id: str | None = CancelBackupDefaults.backup_id,
        restore: bool = CancelBackupDefaults.restore,
        bucket: str | None = CancelBackupDefaults.bucket,
        path: str | None = CancelBackupDefaults.path,
    ) -> None:
        if not backup_id:
            raise CLIError(
                code="MISSING_BACKUP_ID",
                message="Backup ID is required.",
                exit_code=ExitCode.USAGE,
            )
        storage = BackupStorage(backend.lower())
        backup_location = _build_backup_location(backend, bucket, path)
        cancel_kwargs: dict[str, Any] = {
            "backend": storage,
            "backup_id": backup_id,
        }
        if restore:
            cancel_kwargs["operation"] = "restore"
        if backup_location is not None:
            cancel_kwargs["backup_location"] = backup_location

        if self.client.backup.cancel(**cancel_kwargs):
            return

        status_fn = (
            self.client.backup.get_restore_status
            if restore
            else self.client.backup.get_create_status
        )
        status_kwargs: dict[str, Any] = {"backend": storage, "backup_id": backup_id}
        if backup_location is not None:
            status_kwargs["backup_location"] = backup_location
        backup_status = status_fn(**status_kwargs)
        status_val = str(getattr(backup_status.status, "value", backup_status.status))
        action_label = "Backup restore" if restore else "Backup"
        raise CLIError(
            "BACKUP_CANCEL_FAILED",
            f"{action_label} '{backup_id}' could not be cancelled in Weaviate. Current status: {status_val}",
            exit_code=ExitCode.RUNTIME,
        )
