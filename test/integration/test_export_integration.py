import asyncio
import json
import uuid

import pytest
import weaviate
from click.testing import CliRunner

from weaviate_cli.errors import CLIError
from weaviate_cli.main import main
from weaviate_cli.managers.collection_manager import CollectionManager
from weaviate_cli.managers.config_manager import ConfigManager
from weaviate_cli.managers.export_manager import ExportManager, wait_for_export


def _export_id(purpose: str) -> str:
    return f"integration-{purpose}-{uuid.uuid4().hex}"


@pytest.fixture
def export_manager(client: weaviate.WeaviateClient) -> ExportManager:
    return ExportManager(client)


@pytest.fixture
def export_collection(collection_manager, create_temp_collection):
    name = create_temp_collection(
        "Export", {"vectorizer": "none", "replicationConfig": {"factor": 1}}
    )
    collection_manager.client.collections.get(name).data.insert_many(
        [{"title": f"Item {i}"} for i in range(100)]
    )
    return name


def _wait_for_s3_export(export_id: str) -> dict:
    return asyncio.run(
        wait_for_export(
            ConfigManager().get_async_client(), export_id, "s3", seconds=120
        )
    )


def test_create_export_and_get_status(export_manager: ExportManager, export_collection):
    """Test creating an export and getting its status."""
    export_id = _export_id("create")
    created = export_manager.create_export(
        export_id=export_id,
        backend="s3",
        file_format="parquet",
        include=[export_collection],
    )

    assert created["export_id"] == export_id
    data = _wait_for_s3_export(created["export_id"])

    assert data["export_id"] == export_id
    assert data["status"] == "SUCCESS"
    assert export_collection in data["collections"]
    assert "shard_status" in data


def test_create_export_json_output(export_collection):
    export_id = _export_id("json")
    result = CliRunner(mix_stderr=False).invoke(
        main,
        [
            "--json",
            "export",
            "create",
            export_id,
            "--backend",
            "s3",
            "--include",
            export_collection,
        ],
    )
    assert result.exit_code == 0, (result.stderr, result.exception)
    envelope = json.loads(result.stdout)
    assert envelope["error"] is None
    assert envelope["metadata"]["command"] == "export create"
    assert envelope["data"]["export_id"] == export_id
    assert _wait_for_s3_export(export_id)["status"] == "SUCCESS"


def test_create_export_with_exclude(
    export_manager: ExportManager,
    collection_manager: CollectionManager,
    export_collection,
    create_temp_collection,
):
    """Exclude a second test collection; at least one must remain exportable."""
    second_collection = create_temp_collection(
        "ExportExcluded", {"vectorizer": "none", "replicationConfig": {"factor": 1}}
    )
    collection_manager.client.collections.get(second_collection).data.insert_many(
        [{"title": f"Excluded {i}"} for i in range(10)]
    )
    data = export_manager.create_export(
        export_id=_export_id("exclude"),
        backend="s3",
        file_format="parquet",
        exclude=[second_collection],
    )
    data = _wait_for_s3_export(data["export_id"])
    assert data["status"] == "SUCCESS"
    assert second_collection not in data["collections"]
    assert export_collection in data["collections"]


def test_cancel_export(export_manager: ExportManager, export_collection):
    """Test canceling an export."""
    export_id = _export_id("cancel")
    # Create export without waiting
    export_manager.create_export(
        export_id=export_id,
        backend="s3",
        include=[export_collection],
        file_format="parquet",
    )

    # Try to cancel — may succeed or fail depending on timing. Only tolerate
    # the specific "could not be canceled" path (export already finished);
    # anything else is a real failure.
    try:
        export_manager.cancel_export(
            export_id=export_id,
            backend="s3",
        )
    except CLIError as e:
        assert e.code == "EXPORT_CANCEL_FAILED"
        assert "could not be canceled" in str(e)
