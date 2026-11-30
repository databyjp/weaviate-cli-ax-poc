import logging
from collections.abc import Callable

import click
from weaviate.client import WeaviateAsyncClient, WeaviateClient
from weaviate.export.export import (
    ExportCreateReturn,
    ExportFileFormat,
    ExportStatusReturn,
    ExportStorage,
)

from weaviate_cli.defaults import (
    CancelExportCollectionDefaults,
    CreateExportCollectionDefaults,
    GetExportCollectionDefaults,
)

BACKEND_MAP = {
    "filesystem": ExportStorage.FILESYSTEM,
    "s3": ExportStorage.S3,
    "gcs": ExportStorage.GCS,
    "azure": ExportStorage.AZURE,
}

FILE_FORMAT_MAP = {
    "parquet": ExportFileFormat.PARQUET,
}


def _resolve_backend(backend: str) -> ExportStorage:
    backend_enum = BACKEND_MAP.get(backend)
    if backend_enum is None:
        raise click.ClickException(
            f"Unknown backend '{backend}'. Allowed: {', '.join(sorted(BACKEND_MAP))}."
        )
    return backend_enum


def _resolve_file_format(file_format: str) -> ExportFileFormat:
    file_format_enum = FILE_FORMAT_MAP.get(file_format)
    if file_format_enum is None:
        raise click.ClickException(
            f"Unknown file format '{file_format}'. Allowed: {', '.join(sorted(FILE_FORMAT_MAP))}."
        )
    return file_format_enum


def _export_data(result: ExportCreateReturn) -> dict:
    data = {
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
        export_id: str | None = CreateExportCollectionDefaults.export_id,
        backend: str = CreateExportCollectionDefaults.backend,
        file_format: str = CreateExportCollectionDefaults.file_format,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
    ) -> dict:
        if not export_id:
            raise click.ClickException("Export ID is required.")
        if include and exclude:
            raise click.ClickException(
                "Cannot specify both --include and --exclude. Use one or the other."
            )

        backend_enum = _resolve_backend(backend)
        file_format_enum = _resolve_file_format(file_format)

        if include == [] or exclude == []:
            raise click.BadParameter(
                "An export filter must name at least one collection."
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
            raise click.ClickException(
                f"Export '{export_id}' did not return a result from the server."
            )

        if result.status.value in {"FAILED", "CANCELED"}:
            raise click.ClickException(
                f"Export '{export_id}' finished with status '{result.status.value}'."
            )

        return _export_data(result)

    def get_export_status(
        self,
        export_id: str | None = GetExportCollectionDefaults.export_id,
        backend: str = GetExportCollectionDefaults.backend,
    ) -> dict:
        if not export_id:
            raise click.ClickException("Export ID is required.")
        backend_enum = _resolve_backend(backend)

        result = self.client.export.get_status(
            export_id=export_id,
            backend=backend_enum,
        )

        return _export_status_data(result)

    def cancel_export(
        self,
        export_id: str | None = CancelExportCollectionDefaults.export_id,
        backend: str = CancelExportCollectionDefaults.backend,
    ) -> None:
        """Cancel an in-progress collection export."""
        if not export_id:
            raise click.ClickException("Export ID is required.")
        if not self.client.export.cancel(
            export_id=export_id, backend=_resolve_backend(backend)
        ):
            raise click.ClickException(f"Export '{export_id}' could not be canceled.")


def _export_status_data(result: ExportStatusReturn) -> dict:
    data = _export_data(result)
    if result.error:
        data["error"] = result.error
    if result.took_in_ms is not None:
        data["took_in_ms"] = result.took_in_ms
    if result.shard_status:
        data["shard_status"] = {
            collection: {
                shard: {
                    "status": progress.status.value,
                    "objects_exported": progress.objects_exported,
                    **({"error": progress.error} if progress.error else {}),
                    **(
                        {"skip_reason": progress.skip_reason}
                        if progress.skip_reason
                        else {}
                    ),
                }
                for shard, progress in shards.items()
            }
            for collection, shards in result.shard_status.items()
        }
    return data


async def wait_for_export(
    client: WeaviateAsyncClient,
    export_id: str,
    backend: str,
    seconds: int,
    *,
    on_warning: Callable[[str], None] = logging.getLogger(__name__).warning,
) -> dict:
    """Poll an existing export without creating or cancelling it."""
    from weaviate_cli.managers.job_wait import wait_for_job

    async def read_status() -> dict:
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
