import json

import pytest
import weaviate.classes.config as wvc
from click.testing import CliRunner
from semver import Version

from test.temporary_collections import temporary_name
from weaviate_cli.errors import CLIError
from weaviate_cli.main import main


def test_collection_lifecycle(collection_manager, create_temp_collection):
    name = create_temp_collection(
        "Lifecycle",
        {
            "vectorizer": "none",
            "invertedIndexConfig": {"indexTimestamps": True},
            "replicationConfig": {"factor": 1},
        },
    )
    assert collection_manager.client.collections.exists(name)
    collection_manager.update_collection(
        collection=name,
        description="Updated test collection",
        vector_index="hnsw_pq",
        training_limit=100000,
    )
    config = collection_manager.client.collections.get(name).config.get()
    assert config.description == "Updated test collection"


def test_collection_delete_rejects_alias(client, create_temp_collection):
    target = create_temp_collection("DeleteTarget", {"vectorizer": "none"})
    alias = temporary_name("DeleteAlias")
    client.alias.create(alias_name=alias, target_collection=target)
    try:
        for mode in ("--dry-run", "--yes"):
            result = CliRunner().invoke(
                main, ["--json", "collection", "delete", alias, mode]
            )
            assert result.exit_code == 2, result.output
            assert json.loads(result.stdout)["error"]["code"] == "COLLECTION_IS_ALIAS"
        assert client.alias.get(alias_name=alias).collection == target
        assert client.collections.exists(target)
    finally:
        client.alias.delete(alias_name=alias)


def test_tenant_update_flags_require_multitenancy(client, create_temp_collection):
    name = create_temp_collection("SingleTenant", {"description": "original"})
    args = [
        "--json",
        "collection",
        "update",
        name,
        "--description",
        "changed",
        "--auto-tenant-creation",
        "true",
        "--auto-tenant-activation",
        "false",
    ]
    for mode in (["--dry-run"], []):
        result = CliRunner().invoke(main, [*args, *mode])
        assert result.exit_code == 2, result.output
        assert json.loads(result.stdout)["error"]["code"] == "MULTI_TENANCY_DISABLED"
    config = client.collections.get(name).config.get()
    assert config.description == "original"
    assert not config.multi_tenancy_config.auto_tenant_creation


def test_pathseer_preview_and_apply(collection_manager, create_temp_collection):
    name = create_temp_collection(
        "PathSeer",
        {
            "description": "original",
            "vectorIndexType": "hnsw",
            "vectorizer": "none",
            "vectorIndexConfig": {"filterStrategy": "acorn"},
        },
    )
    ga = Version.parse(collection_manager.client.get_meta()["version"]) >= Version(
        1, 40, 0
    )
    args = [
        "--json",
        "collection",
        "update",
        name,
        "--description",
        "changed",
        "--filter-strategy",
        "pathseer",
    ]
    for mode in (["--validate"], ["--dry-run"], []):
        result = CliRunner().invoke(main, [*args, *mode])
        assert result.exit_code == (0 if ga or mode == ["--validate"] else 2), (
            result.output
        )
        if result.exit_code:
            assert (
                json.loads(result.stdout)["error"]["code"]
                == "UNSUPPORTED_SERVER_VERSION"
            )
        written = ga and not mode
        schema = collection_manager.get_collection(name)
        assert schema["vectorIndexConfig"]["filterStrategy"] == (
            "pathseer" if written else "acorn"
        )
        assert schema["description"] == ("changed" if written else "original")


def test_multiple_collections(collection_manager, create_temp_collection):
    for purpose in ("Articles", "Books", "Music"):
        name = create_temp_collection(
            purpose,
            {
                "vectorIndexType": "flat",
                "vectorizer": "none",
                "shardingConfig": {"desiredCount": 2},
                "replicationConfig": {"factor": 1},
            },
        )
        assert collection_manager.client.collections.exists(name)


def test_shard_operations(collection_manager, create_temp_collection):
    name = create_temp_collection(
        "Shards",
        {
            "vectorizer": "none",
            "invertedIndexConfig": {"indexNullState": True},
            "shardingConfig": {"desiredCount": 3},
            "replicationConfig": {"factor": 1},
        },
    )
    col = collection_manager.client.collections.get(name)
    col.data.insert_many([{"title": f"Item {i}"} for i in range(10)])
    assert len(col.config.get_shards()) == 3
    objects = col.with_consistency_level(wvc.ConsistencyLevel.ONE).query.fetch_objects(
        limit=10
    )
    assert len(objects.objects) == 10


def test_error_handling(collection_manager, create_temp_collection):
    schema = {"vectorizer": "none", "replicationConfig": {"factor": 1}}
    name = create_temp_collection("Duplicate", schema)
    with pytest.raises(CLIError) as duplicate:
        collection_manager.create_collection({**schema, "class": name})
    assert duplicate.value.code == "COLLECTION_EXISTS"

    missing = temporary_name("Missing")
    with pytest.raises(CLIError) as not_found:
        collection_manager.update_collection(
            collection=missing, description="Updated description"
        )
    assert not_found.value.code == "COLLECTION_NOT_FOUND"
