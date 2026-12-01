"""CLI contracts for offline validation and read-only mutation previews."""

import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import pytest
from click.testing import CliRunner
from weaviate.exceptions import InsufficientPermissionsError

from weaviate_cli.main import main


@pytest.mark.parametrize(
    "command",
    [
        ["collection", "create", "Books", "--from-json", "{}"],
        ["collection", "update", "Books", "--from-json", '{"description":"new"}'],
        ["collection", "update", "Books", "--auto-tenant-creation", "true"],
        [
            "collection",
            "update",
            "Books",
            "--vector-index",
            "hnsw",
            "--vector-name",
            "unknown",
        ],
        [
            "collection",
            "add-property",
            "Books",
            "--name",
            "title",
            "--data-type",
            "text",
        ],
        ["collection", "add-vector", "Books", "title", "--vectorizer", "none"],
        *(
            ["role", action, "reader", "-p", "read_mcp"]
            for action in ("create", "add-permission", "revoke-permission")
        ),
    ],
)
def test_validate_never_loads_target(cli_runner, command):
    with patch(
        "weaviate_cli.main.ConfigManager", side_effect=AssertionError("offline")
    ) as config:
        result = cli_runner.invoke(main, [*command, "--validate"])
        text = cli_runner.invoke(main, [*command, "--validate", "--no-json"])
    assert result.exit_code == text.exit_code == 0, result.stdout
    assert result.stderr == text.stderr == ""
    data = json.loads(result.stdout)["data"]
    assert data["valid"] and not data["cluster_checked"]
    assert text.stdout.strip() == data["message"] == "Input valid; cluster not checked"
    config.assert_not_called()


@pytest.mark.parametrize(
    "command",
    [
        ["collection", action, "Books", "--validate", "--dry-run"]
        for action in ("create", "update", "add-property", "add-vector")
    ]
    + [
        ["collection", "create", "--template", "--dry-run"],
        ["collection", "create", "--check-cluster"],
        ["collection", "get", "Books", "--dry-run"],
        ["collection", "delete", "Books", "--validate"],
        ["collection", "create", "--dry-run", "--from-json", '{"name":"Books"}'],
        [
            "collection",
            "update",
            "Books",
            "--from-json",
            '{"class":"Renamed"}',
            "--dry-run",
        ],
        ["collection", "update", "Books", "--vector-name", "x", "--dry-run"],
        ["collection", "update", "Books", "--rq-bits", "3", "--dry-run"],
        ["collection", "add-vector", "Books", "title", "--rq-bits", "3", "--dry-run"],
        ["collection", "add-property", "Books", "--from-json", "{}", "--validate"],
        ["role", "create", "reader", "-p", "read_mcp", "-p", "invalid", "--validate"],
    ],
)
def test_mode_and_input_errors_precede_target_resolution(cli_runner, command):
    with patch(
        "weaviate_cli.main.ConfigManager",
        side_effect=AssertionError("unexpected config load"),
    ) as config:
        result = cli_runner.invoke(main, command)
    assert result.stderr == ""
    assert result.exit_code == 2, result.stdout
    assert json.loads(result.stdout)["error"]
    config.assert_not_called()


@pytest.mark.parametrize("mode", [[], ["--dry-run"], ["--validate"]])
@pytest.mark.parametrize(
    "definition",
    [
        ["--vector-index", "hfresh", "--rq-bits", "8"],
        [
            "--from-json",
            '{"vectorizer":{"none":{}},"vectorIndexType":"hfresh","vectorIndexConfig":{"rq":{"bits":8}}}',
        ],
    ],
)
def test_add_vector_rejects_hfresh_rq8_before_connecting(cli_runner, definition, mode):
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = cli_runner.invoke(
            main, ["collection", "add-vector", "Books", "index", *definition, *mode]
        )
    assert result.exit_code == 2, result.stdout
    issue = json.loads(result.stdout)["error"]["issues"][0]
    assert issue["path"] == "vectorConfig.index.vectorIndexConfig.rq.bits"
    assert issue["hint"] == "HFresh requires 1-bit RQ."
    config.return_value.get_client.assert_not_called()


@pytest.fixture
def reads():
    # Only read methods exist. Accidentally taking a write path fails the invocation.
    schema = SimpleNamespace(
        properties=[],
        references=[],
        vector_config={},
        vectorizer=None,
        replication_config=SimpleNamespace(factor=1),
        multi_tenancy_config=SimpleNamespace(
            enabled=False, auto_tenant_creation=False, auto_tenant_activation=False
        ),
    )
    config_get = Mock(return_value=schema)
    collections = SimpleNamespace(
        exists=Mock(return_value=True),
        get=Mock(return_value=SimpleNamespace(config=SimpleNamespace(get=config_get))),
    )
    client = SimpleNamespace(
        collections=collections,
        get_meta=Mock(return_value={"version": "1.38.1", "modules": {}}),
        close=Mock(),
        alias=SimpleNamespace(get=Mock()),
        _connection=SimpleNamespace(
            get=Mock(return_value=httpx.Response(200, json={"class": "Books"}))
        ),
    )
    with patch("weaviate_cli.main.ConfigManager") as target:
        target.return_value.rest_base_url = "https://review.example:8443"
        target.return_value.get_client.return_value = client
        yield SimpleNamespace(client=client, schema=schema, config_get=config_get)
    client.close.assert_called_once()


def preview(*command, exit_code=0):
    result = CliRunner(mix_stderr=False).invoke(main, [*command, "--dry-run"])
    assert result.stderr == ""
    assert result.exit_code == exit_code, result.stdout
    envelope = json.loads(result.stdout)
    if exit_code:
        return envelope["error"]
    data = envelope["data"]
    assert data["dry_run"] and data["cluster_checked"]
    assert data["target"] == "https://review.example:8443"
    return data


@pytest.mark.parametrize(
    "exists,options,expected",
    [
        (False, [], "create"),
        (True, ["--if-not-exists"], "skip"),
        (True, [], "COLLECTION_EXISTS"),
    ],
)
def test_create_preview(reads, exists, options, expected):
    reads.client.collections.exists.return_value = exists
    conflict = expected == "COLLECTION_EXISTS"
    result = preview(
        "collection",
        "create",
        "Books",
        "--from-json",
        "{}",
        *options,
        exit_code=4 if conflict else 0,
    )
    assert result["code" if conflict else "action"] == expected
    reads.client.collections.exists.assert_called_once_with("Books")


@pytest.mark.parametrize(
    "command",
    [
        ["collection", "update", "Books", "--from-json", '{"description":"new"}'],
        ["collection", "delete", "Books"],
    ],
)
def test_missing_target_is_not_a_successful_preview(reads, command):
    reads.client.collections.exists.return_value = False
    reads.client._connection.get.return_value = httpx.Response(404)
    assert preview(*command, exit_code=4)["code"] == "COLLECTION_NOT_FOUND"
    reads.config_get.assert_not_called()


def test_flag_preview_resolves_named_vector_and_quantizer(reads):
    reads.schema.vector_config = {"body": object()}
    data = preview(
        "collection", "update", "Books", "--vector-index", "hnsw_rq", "--rq-bits", "4"
    )
    vector = data["settings"]["vector_config"]
    assert vector["name"] == "body"
    assert vector["vectorIndexConfig"]["rq"]["bits"] == 4
    reads.config_get.assert_called_once()


def test_update_patch_previews_module_name_and_settings(reads):
    reads.client.get_meta.return_value = {"modules": {"generative-openai": {}}}
    data = preview(
        "collection",
        "update",
        "Books",
        "--from-json",
        '{"generativeConfig":{"generative-openai":{"model":"test"}}}',
    )
    settings = data["settings"]["generative_config"]
    assert settings["generative"] == "generative-openai"
    assert settings["module_config"] == {"model": "test"}
    reads.config_get.assert_called_once()


def test_update_patch_checks_live_module_compatibility(reads):
    error = preview(
        "collection",
        "update",
        "Books",
        "--from-json",
        '{"generativeConfig":{"generative-openai":{}}}',
        exit_code=2,
    )
    assert error["issues"][0]["code"] == "MODULE_NOT_ENABLED"


@pytest.mark.parametrize("confirmation", [[], ["--yes"]])
def test_delete_preview_reads_only_the_target_schema(reads, confirmation):
    data = preview("collection", "delete", "Books", *confirmation)
    assert data["action"] == "delete" and data["collection"] == "Books"
    assert reads.client._connection.get.call_args.kwargs["path"] == "/schema/Books"
    reads.client.collections.get.assert_not_called()


def test_forbidden_create_preview_does_not_fall_through_to_create(reads):
    reads.client.collections.exists.side_effect = InsufficientPermissionsError(
        httpx.Response(403, json={"error": [{"message": "forbidden"}]})
    )
    data = preview(
        "collection", "create", "Books", "--from-json", "{}", "--if-not-exists"
    )
    assert data["action"] == "create"
    assert data["already_exists"] is None
    reads.client.collections.exists.assert_called_once_with("Books")


@pytest.mark.parametrize(
    "exists,options,expected",
    [
        (False, [], "add"),
        (True, ["--if-not-exists"], "skip"),
        (True, [], "PROPERTY_EXISTS"),
    ],
)
def test_property_preview_uses_shared_reference_namespace(
    reads, exists, options, expected
):
    reads.schema.references = [SimpleNamespace(name="author")] if exists else []
    conflict = expected == "PROPERTY_EXISTS"
    result = preview(
        "collection",
        "add-property",
        "Books",
        "--name",
        "author",
        "--data-type",
        "Author",
        *options,
        exit_code=4 if conflict else 0,
    )
    assert result["code" if conflict else "action"] == expected
    if not conflict:
        assert result["kind"] == "reference"
    reads.config_get.assert_called_once()


@pytest.mark.parametrize("mode", ["--validate", "--dry-run"])
@pytest.mark.parametrize("encoder", [{"type": "bogus"}, {"distribution": "bogus"}])
def test_vector_preview_rejects_invalid_sdk_definition_before_connecting(
    cli_runner, mode, encoder
):
    definitions = {
        "body": {"vectorizer": {"none": {}}},
        "title": {
            "vectorizer": {"none": {}},
            "vectorIndexConfig": {"pq": {"encoder": encoder}},
        },
    }
    with patch(
        "weaviate_cli.main.ConfigManager",
        side_effect=AssertionError("unexpected target"),
    ) as config:
        result = cli_runner.invoke(
            main,
            [
                "collection",
                "add-vector",
                "Books",
                "--from-json",
                json.dumps(definitions),
                mode,
            ],
        )
    assert result.stderr == ""
    assert result.exit_code == 2, result.stdout
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "INVALID_VECTOR_SPEC"
    assert "title" in error["message"] and "bogus" in error["message"]
    config.assert_not_called()


def test_vector_preview_partitions_requested_names(reads):
    reads.schema.vector_config = {"title": object()}
    definitions = {name: {"vectorizer": {"none": {}}} for name in ("title", "body")}
    data = preview(
        "collection",
        "add-vector",
        "Books",
        "--from-json",
        json.dumps(definitions),
        "--if-not-exists",
    )
    assert data["would_add"] == ["body"] and data["would_skip"] == ["title"]
    reads.config_get.assert_called_once()


def test_alias_preview_fails_if_destination_is_missing(reads):
    reads.client.alias.get.return_value = SimpleNamespace(collection="Books")
    reads.client._connection.get.return_value = httpx.Response(404)
    assert (
        preview("alias", "update", "Search", "Missing", exit_code=4)["code"]
        == "COLLECTION_NOT_FOUND"
    )


def test_alias_preview_reads_current_binding_and_qualified_destination(reads):
    reads.client.alias.get.return_value = SimpleNamespace(collection="book:Old")
    data = preview("alias", "update", "book:Search", "book:New")
    assert (data["current_collection"], data["collection"]) == ("book:Old", "book:New")
    reads.client.alias.get.assert_called_once_with(alias_name="book:Search")
    assert reads.client._connection.get.call_args.kwargs["path"] == "/schema/book:New"
