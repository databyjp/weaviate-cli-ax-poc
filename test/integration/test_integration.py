import json
import os
import uuid

import pytest
from semver import Version

from test.temporary_collections import temporary_name
from weaviate_cli.errors import CLIError


def test_collection_lifecycle(
    collection_manager, create_temp_collection, invoke_cli, invoke_json
):
    name = create_temp_collection(
        "Lifecycle",
        {
            "vectorizer": "none",
            "invertedIndexConfig": {"indexTimestamps": True},
            "replicationConfig": {"factor": 1},
        },
    )
    assert collection_manager.client.collections.exists(name)
    fetched = invoke_cli(["collection", "get", name, "--no-json"])
    assert fetched.exit_code == 0, (fetched.stdout, fetched.stderr)
    definition = json.loads(fetched.stdout)
    definition["description"] = "Updated test collection"
    invoke_json(
        ["collection", "update", name, "--definition-file", "-"],
        input=json.dumps(definition),
    )
    assert collection_manager.get_collection(name) == definition


def test_collection_delete_rejects_alias(client, create_temp_collection, invoke_json):
    target = create_temp_collection("DeleteTarget", {"vectorizer": "none"})
    alias = temporary_name("DeleteAlias")
    client.alias.create(alias_name=alias, target_collection=target)
    try:
        for mode in ("--dry-run", "--yes"):
            _, payload = invoke_json(
                ["--json", "collection", "delete", alias, mode], expect_exit=2
            )
            assert payload["error"]["code"] == "COLLECTION_IS_ALIAS"
        assert client.alias.get(alias_name=alias).collection == target
        assert client.collections.exists(target)
    finally:
        client.alias.delete(alias_name=alias)


@pytest.mark.parametrize(
    "fields,error_field",
    [
        (
            {
                "multiTenancyConfig": {"enabled": True},
                "shardingConfig": {"desiredCount": 2},
            },
            "shardingConfig",
        ),
        ({"vectorIndexType": "unknown-index"}, "unknown-index"),
        (
            {"replicationConfig": {"deletionStrategy": "unknown-strategy"}},
            "deletionStrategy",
        ),
    ],
)
def test_create_reports_server_schema_rejection(
    client, invoke_json, fields, error_field
):
    name = temporary_name("RejectedSchema")
    spec = {"class": name, "vectorizer": "none", **fields}
    args = ["--json", "collection", "create", "--from-json", json.dumps(spec)]
    for mode in ("--validate", "--dry-run"):
        _, preview = invoke_json([*args, mode])
        assert preview["data"]["schema"] == spec
    result, payload = invoke_json(args, expect_exit=None)
    if result.exit_code == 0 and payload["data"]["created"]:
        client.collections.delete(name)
    assert result.exit_code == 2, (result.stdout, result.stderr)
    error = payload["error"]
    assert error["code"] == "SERVER_VALIDATION_ERROR"
    assert error_field in error["message"]
    assert not client.collections.exists(name)


def test_backup_create_rejects_unknown_include_without_starting_job(
    create_temp_collection, invoke_json
):
    existing = create_temp_collection("BackupInclude", {"vectorizer": "none"})
    missing = temporary_name("BackupIncludeMissing")
    backup_id = f"integration-invalid-include-{uuid.uuid4().hex}"
    backend = os.environ.get("WEAVIATE_TEST_BACKUP_BACKEND", "s3")
    args = [backup_id, "--backend", backend]
    _, submitted = invoke_json(
        ["--json", "backup", "create", *args, "--include", f"{existing},{missing}"],
        expect_exit=2,
    )
    error = submitted["error"]
    assert error["code"] == "SERVER_VALIDATION_ERROR"
    assert missing in error["message"]

    _, status = invoke_json(["--json", "backup", "get", *args], expect_exit=4)
    assert status["error"]["code"] == "NOT_FOUND"


def test_add_property_and_vector(
    collection_manager, create_temp_collection, invoke_json
):
    name = create_temp_collection(
        "Evolution", {"vectorConfig": {"original": {"vectorizer": {"none": {}}}}}
    )
    additions = [
        (
            "add-property",
            {"name": "body", "dataType": ["text"], "indexSearchable": False},
        ),
        (
            "add-vector",
            {"second": {"vectorizer": {"none": {}}, "vectorIndexType": "flat"}},
        ),
    ]
    original = collection_manager.get_collection(name)["vectorConfig"]["original"]
    for command, fields in additions:
        before = collection_manager.get_collection(name)
        args = ["collection", command, name, "--from-json", json.dumps(fields)]
        invoke_json([*args, "--dry-run"])
        assert collection_manager.get_collection(name) == before
        invoke_json(args)
    after = collection_manager.get_collection(name)
    assert (
        next(p for p in after["properties"] if p["name"] == "body")["indexSearchable"]
        is False
    )
    assert after["vectorConfig"]["original"] == original
    assert after["vectorConfig"]["second"]["vectorIndexType"] == "flat"


def test_pathseer_preview_and_apply(
    collection_manager, create_temp_collection, invoke_json
):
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
    definition = collection_manager.get_collection(name)
    definition["description"] = "changed"
    definition["vectorIndexConfig"]["filterStrategy"] = "pathseer"
    args = [
        "--json",
        "collection",
        "update",
        name,
        "--definition-json",
        json.dumps(definition),
    ]
    for mode in (["--validate"], ["--dry-run"], []):
        expected = 0 if ga or mode else 2
        _, payload = invoke_json([*args, *mode], expect_exit=expected)
        if expected:
            assert payload["error"]["code"] == "SERVER_VALIDATION_ERROR"
        written = ga and not mode
        schema = collection_manager.get_collection(name)
        assert schema["vectorIndexConfig"]["filterStrategy"] == (
            "pathseer" if written else "acorn"
        )
        assert schema["description"] == ("changed" if written else "original")


def test_shard_operations(collection_manager, create_temp_collection, invoke_json):
    name = create_temp_collection(
        "Shards",
        {
            "vectorizer": "none",
            "invertedIndexConfig": {"indexNullState": True},
            "shardingConfig": {"desiredCount": 3},
            "vectorIndexType": "flat",
            "vectorIndexConfig": {"distance": "dot"},
            "replicationConfig": {"factor": 1, "deletionStrategy": "DeleteOnConflict"},
        },
    )
    schema = collection_manager.get_collection(name)
    assert schema["shardingConfig"]["desiredCount"] == 3
    assert schema["vectorIndexType"] == "flat"
    assert schema["vectorIndexConfig"]["distance"] == "dot"
    assert schema["replicationConfig"]["deletionStrategy"] == "DeleteOnConflict"

    _, payload = invoke_json(["shard", "list", "--collection", name])
    data = payload["data"]
    assert data["collection"] == name
    assert data["total_shards"] == 3
    assert len(data["shards"]) == 3


def test_error_handling(collection_manager, create_temp_collection):
    schema = {"vectorizer": "none", "replicationConfig": {"factor": 1}}
    name = create_temp_collection("Duplicate", schema)
    with pytest.raises(CLIError) as duplicate:
        collection_manager.create_collection({**schema, "class": name})
    assert duplicate.value.code == "COLLECTION_EXISTS"

    missing = temporary_name("Missing")
    with pytest.raises(CLIError) as not_found:
        collection_manager.replace_definition(missing, {"class": missing})
    assert not_found.value.code == "COLLECTION_NOT_FOUND"
