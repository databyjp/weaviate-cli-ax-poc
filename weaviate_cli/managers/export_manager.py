import logging
from collections.abc import Callable
from typing import NotRequired, TypedDict

from weaviate.client import WeaviateAsyncClient, WeaviateClient
from weaviate.export.export import (
    ExportCreateReturn,
    ExportFileFormat,
    ExportStatusReturn,
    ExportStorage,
    ShardProgress,
)

from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.job_wait import JobStatus, wait_for_job

_logger = logging.getLogger(__name__)

BACKEND_MAP = {
    "filesystem": ExportStorage.FILESYSTEM,
    "s3": ExportStorage.S3,
    "gcs": ExportStorage.GCS,
    "azure": ExportStorage.AZURE,
}

FILE_FORMAT_MAP = {
    "parquet": ExportFileFormat.PARQUET,
}


class ExportShardProgress(TypedDict):
    status: str
    objects_exported: int
    error: NotRequired[str]
    skip_reason: NotRequired[str]


class ExportData(JobStatus):
    export_id: str
    backend: str
    path: str
    collections: list[str]
    started_at: NotRequired[str]
    error: NotRequired[str]
    took_in_ms: NotRequired[int]
    shard_status: NotRequired[dict[str, dict[str, ExportShardProgress]]]


def _resolve_backend(backend: str) -> ExportStorage:
    backend_enum = BACKEND_MAP.get(backend)
    if backend_enum is None:
        raise CLIError(
            "INVALID_BACKEND",
            f"Unknown backend '{backend}'. Allowed: {', '.join(sorted(BACKEND_MAP))}.",
            exit_code=ExitCode.USAGE,
        )
    return backend_enum


def _resolve_file_format(file_format: str) -> ExportFileFormat:
    file_format_enum = FILE_FORMAT_MAP.get(file_format)
    if file_format_enum is None:
        raise CLIError(
            "INVALID_FILE_FORMAT",
            f"Unknown file format '{file_format}'. Allowed: {', '.join(sorted(FILE_FORMAT_MAP))}.",
            exit_code=ExitCode.USAGE,
        )
    return file_format_enum


def _export_data(result: ExportCreateReturn) -> ExportData:
    data: ExportData = {
        "export_id": result.export_id,
        "backend": result.backend,
        "path": result.path,
        "status": result.status.value,
        "collections": result.collections,
    }
    if result.started_at:
        data["started_at"] = str(result.started_at)
    return data


class ExportManager:
    def __init__(self, client: WeaviateClient) -> None:
        self.client: WeaviateClient = client

    def create_export(
        self,
        export_id: str | None = None,
        backend: str = "filesystem",
        file_format: str = "parquet",
        include: list[str] | None = None,
        exclude: list[str] | None = None,
    ) -> ExportData:
        if not export_id:
            raise CLIError(
                "MISSING_EXPORT_ID", "Export ID is required.", exit_code=ExitCode.USAGE
            )
        if include and exclude:
            raise CLIError(
                "CONFLICTING_OPTIONS",
                "Cannot specify both --include and --exclude. Use one or the other.",
                exit_code=ExitCode.USAGE,
            )

        backend_enum = _resolve_backend(backend)
        file_format_enum = _resolve_file_format(file_format)

        if include == [] or exclude == []:
            raise CLIError(
                "INVALID_INPUT",
                "An export filter must name at least one collection.",
                exit_code=ExitCode.USAGE,
            )

        result = self.client.export.create(
            export_id=export_id,
            backend=backend_enum,
            file_format=file_format_enum,
            include_collections=include,
            exclude_collections=exclude,
            wait_for_completion=False,
        )

        if result is None:
            raise CLIError(
                "EXPORT_FAILED",
                f"Export '{export_id}' did not return a result from the server.",
                exit_code=ExitCode.RUNTIME,
            )

        if result.status.value in {"FAILED", "CANCELED"}:
            raise CLIError(
                "EXPORT_FAILED",
                f"Export '{export_id}' finished with status '{result.status.value}'.",
                exit_code=ExitCode.RUNTIME,
            )

        return _export_data(result)

    def get_export_status(
        self,
        export_id: str | None = None,
        backend: str = "filesystem",
    ) -> ExportData:
        if not export_id:
            raise CLIError(
                "MISSING_EXPORT_ID", "Export ID is required.", exit_code=ExitCode.USAGE
            )
        backend_enum = _resolve_backend(backend)

        result = self.client.export.get_status(
            export_id=export_id,
            backend=backend_enum,
        )

        return _export_status_data(result)

    def cancel_export(
        self,
        export_id: str | None = None,
        backend: str = "filesystem",
    ) -> None:
        """Cancel an in-progress collection export."""
        if not export_id:
            raise CLIError(
                "MISSING_EXPORT_ID", "Export ID is required.", exit_code=ExitCode.USAGE
            )
        storage = _resolve_backend(backend)
        if self.client.export.cancel(export_id=export_id, backend=storage):
            return

        message = f"Export '{export_id}' could not be canceled."
        try:
            result = self.client.export.get_status(export_id=export_id, backend=storage)
        except Exception:
            # A diagnostic read must not replace the cancellation error.
            pass
        else:
            message += f" Current status: {result.status.value}."
        raise CLIError("EXPORT_CANCEL_FAILED", message, exit_code=ExitCode.RUNTIME)


def _export_status_data(result: ExportStatusReturn) -> ExportData:
    data = _export_data(result)
    if result.error:
        data["error"] = result.error
    if result.took_in_ms is not None:
        data["took_in_ms"] = result.took_in_ms
    if result.shard_status:
        data["shard_status"] = {
            collection: {shard: _shard_progress_data(p) for shard, p in shards.items()}
            for collection, shards in result.shard_status.items()
        }
    return data


def _shard_progress_data(progress: ShardProgress) -> ExportShardProgress:
    data: ExportShardProgress = {
        "status": progress.status.value,
        "objects_exported": progress.objects_exported,
    }
    if progress.error:
        data["error"] = progress.error
    if progress.skip_reason:
        data["skip_reason"] = progress.skip_reason
    return data


async def wait_for_export(
    client: WeaviateAsyncClient,
    export_id: str,
    backend: str,
    seconds: int,
    *,
    on_warning: Callable[[str], None] = _logger.warning,
) -> ExportData:
    """Poll an existing export without creating or cancelling it."""

    async def read_status() -> ExportData:
        return _export_status_data(
            await client.export.get_status(
                export_id=export_id, backend=_resolve_backend(backend)
            )
        )

    return await wait_for_job(
        client,
        read_status,
        job={"operation": "export create", "id": export_id, "backend": backend},
        seconds=seconds,
        on_warning=on_warning,
    )
