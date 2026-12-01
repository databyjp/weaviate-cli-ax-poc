from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from weaviate.exceptions import WeaviateConnectionError

from weaviate_cli.main import main


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_collection_get_emits_native_schema(cli_runner, mode):
    native = {
        "class": "Articles",
        "vectorIndexConfig": {"distance": "dot"},
        "invertedIndexConfig": {"tokenizerUserDict": {"dict": "sample"}},
    }
    with patch("weaviate_cli.main.ConfigManager") as config:
        response = (
            config.return_value.get_client.return_value._connection.get.return_value
        )
        response.status_code = 200
        response.json.return_value = native
        result = cli_runner.invoke(main, [mode, "collection", "get", "Articles"])
    assert result.exit_code == 0
    rendered = json.loads(result.stdout)
    assert (rendered["data"] if mode == "--json" else rendered) == native


def test_collection_create_template_outputs_raw_valid_json(cli_runner):
    with patch("weaviate_cli.main.ConfigManager") as mock_config:
        result = cli_runner.invoke(main, ["collection", "create", "--template"])
        assert result.exit_code == 0, result.stderr
        parsed = json.loads(result.stdout)
        assert parsed["class"] == "Articles"
        assert "properties" in parsed
        # Template should not contact any Weaviate server
        mock_config.return_value.get_client.assert_not_called()

        # Optional NAME overrides "class" in the printed template
        named = cli_runner.invoke(
            main, ["collection", "create", "SupportDocs", "--template"]
        )
        assert named.exit_code == 0
        assert json.loads(named.stdout)["class"] == "SupportDocs"


@pytest.mark.parametrize(
    "args",
    [
        ["--json", "collection", "create", "--template"],
        ["collection", "create", "--template", "--json"],
    ],
)
def test_collection_template_stays_file_ready_with_explicit_json(cli_runner, args):
    with patch("weaviate_cli.main.ConfigManager"):
        result = cli_runner.invoke(main, args)
    assert result.exit_code == 0, result.output
    schema = json.loads(result.stdout)
    assert schema["class"] == "Articles"
    assert "data" not in schema


def test_collection_create_from_json_and_envelope(cli_runner):
    mock_client = MagicMock()
    mock_client.collections.exists.return_value = False
    mock_client.get_meta.return_value = {"version": "1.37.1", "modules": {}}
    mock_config = MagicMock()
    mock_config.get_client.return_value = mock_client

    schema = {"class": "Articles", "vectorizer": "none"}
    with patch("weaviate_cli.main.ConfigManager", return_value=mock_config):
        result = cli_runner.invoke(
            main,
            ["collection", "create", "--from-json", json.dumps(schema)],
        )

    assert result.exit_code == 0, result.stdout + result.stderr
    mock_client.collections.create_from_dict.assert_called_once_with(schema)
    payload = json.loads(result.stdout)
    assert payload["data"] == {
        "collection": "Articles",
        "created": True,
        "already_exists": False,
    }
    assert payload["error"] is None
    assert payload["metadata"]["command"] == "collection create"
    assert payload["metadata"]["exit_code"] == 0


def test_collection_create_from_file_and_stdin_with_name_override(cli_runner, tmp_path):
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(
        json.dumps({"class": "Original", "vectorizer": "none"}), encoding="utf-8"
    )
    mock_client = MagicMock()
    mock_client.collections.exists.return_value = False
    mock_client.get_meta.return_value = {"version": "1.37.1", "modules": {}}
    mock_config = MagicMock()
    mock_config.get_client.return_value = mock_client

    with patch("weaviate_cli.main.ConfigManager", return_value=mock_config):
        res_file = cli_runner.invoke(
            main,
            [
                "collection",
                "create",
                "Overridden",
                "--from-file",
                str(schema_file),
            ],
        )
        assert res_file.exit_code == 0, res_file.stdout
        mock_client.collections.create_from_dict.assert_called_with(
            {"class": "Overridden", "vectorizer": "none"}
        )

        res_stdin = cli_runner.invoke(
            main,
            ["collection", "create", "--from-file", "-"],
            input=json.dumps({"class": "FromStdin", "vectorizer": "none"}),
        )
        assert res_stdin.exit_code == 0, res_stdin.stdout
        mock_client.collections.create_from_dict.assert_called_with(
            {"class": "FromStdin", "vectorizer": "none"}
        )


def test_collection_create_validate_offline_and_dry_run_live(cli_runner):
    mock_client = MagicMock()
    mock_client.collections.exists.return_value = False
    mock_client.get_meta.return_value = {
        "version": "1.37.1",
        "modules": {"text2vec-weaviate": {}},
    }
    mock_config = MagicMock()
    mock_config.get_client.return_value = mock_client

    with patch("weaviate_cli.main.ConfigManager", return_value=mock_config):
        # Offline validation must not call get_client().
        offline = cli_runner.invoke(
            main,
            [
                "collection",
                "create",
                "--from-json",
                '{"class": "Articles", "vectorizer": "text2vec-transformers"}',
                "--validate",
            ],
        )
        assert offline.exit_code == 0, offline.stdout
        mock_config.get_client.assert_not_called()
        assert json.loads(offline.stdout)["data"]["cluster_checked"] is False

        # The live preview rejects modules missing from this cluster.
        live = cli_runner.invoke(
            main,
            [
                "collection",
                "create",
                "--from-json",
                '{"class": "Articles", "vectorizer": "text2vec-transformers"}',
                "--dry-run",
            ],
        )
        assert live.exit_code == 2
        payload = json.loads(live.stdout)
        assert payload["error"]["code"] == "INVALID_COLLECTION_SPEC"
        assert payload["error"]["issues"][0]["code"] == "MODULE_NOT_ENABLED"
        assert "text2vec-weaviate" in payload["error"]["issues"][0]["hint"]
        mock_client.collections.create_from_dict.assert_not_called()


def test_collection_create_rejects_invalid_schema_and_name_field(cli_runner):
    mock_config = MagicMock()
    with patch("weaviate_cli.main.ConfigManager", return_value=mock_config):
        res_missing = cli_runner.invoke(main, ["collection", "create"])
        assert res_missing.exit_code == 2
        assert json.loads(res_missing.stdout)["error"]["code"] == "MISSING_SCHEMA_INPUT"

        # Strict rejection of top-level "name" and string dataType
        res_invalid = cli_runner.invoke(
            main,
            [
                "collection",
                "create",
                "--from-json",
                '{"name": "Articles", "properties": [{"name": "title", "dataType": "text"}]}',
            ],
        )
        assert res_invalid.exit_code == 2
        payload = json.loads(res_invalid.stdout)
        assert payload["error"]["code"] == "INVALID_COLLECTION_SPEC"
        paths = {i["path"] for i in payload["error"]["issues"]}
        assert "name" in paths
        assert "properties[0].dataType" in paths
        mock_config.get_client.assert_not_called()


def test_collection_create_text_mode_routes_errors_to_stderr(cli_runner):
    mock_config = MagicMock()
    with patch("weaviate_cli.main.ConfigManager", return_value=mock_config):
        result = cli_runner.invoke(
            main,
            ["--no-json", "collection", "create", "--from-json", '{"name": "Docs"}'],
        )
        assert result.exit_code == 2
        assert result.stdout == ""
        assert "Error [INVALID_COLLECTION_SPEC]" in result.stderr
        assert 'Use "class" instead of "name"' in result.stderr


def test_collection_delete_requires_confirmation(cli_runner):
    mock_client = MagicMock()
    mock_client._connection.get.return_value.json.return_value = {"class": "A"}
    mock_config = MagicMock()
    mock_config.get_client.return_value = mock_client

    with patch("weaviate_cli.main.ConfigManager", return_value=mock_config):
        blocked_single = cli_runner.invoke(main, ["collection", "delete", "A"])
        assert blocked_single.exit_code == 2
        assert (
            json.loads(blocked_single.stdout)["error"]["code"]
            == "CONFIRMATION_REQUIRED"
        )
        mock_client.collections.delete.assert_not_called()

        allowed_single = cli_runner.invoke(main, ["collection", "delete", "A", "--yes"])
        assert allowed_single.exit_code == 0, allowed_single.stdout
        assert json.loads(allowed_single.stdout)["data"] == {
            "deleted": ["A"],
            "count": 1,
        }

        mock_client.collections.delete.assert_called_once_with("A")


@pytest.mark.parametrize(
    "args", [["--yes"], ["--all"], ["--all", "--yes"], ["A", "--all", "--yes"]]
)
def test_collection_delete_requires_one_name_and_rejects_all(cli_runner, args):
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = cli_runner.invoke(main, ["collection", "delete", *args])
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["code"] == "USAGE_ERROR"
    config.return_value.get_client.assert_not_called()


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize("empty", [False, True], ids=["populated", "empty"])
def test_collection_list_renders_schema_inventory(cli_runner, mode, empty):
    schema = MagicMock(vector_config=None, vectorizer=None, vector_index_type="flat")
    schema.multi_tenancy_config.enabled = True
    schema.replication_config.factor = 2
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        client.collections.list_all.return_value = {} if empty else {"Books": schema}
        result = cli_runner.invoke(main, [mode, "collection", "list"])

    assert result.exit_code == 0, result.stdout
    client.close.assert_called_once_with()
    assert result.stderr == ""
    if mode == "--json":
        row = {
            "name": "Books",
            "multitenancy": True,
            "replication_factor": 2,
            "vector_index": "flat",
            "named_vectors": False,
            "vectorizer": "None",
        }
        assert json.loads(result.stdout) == {
            "data": {"collections": [] if empty else [row], "total": 0 if empty else 1},
            "error": None,
            "metadata": {"command": "collection list", "exit_code": 0},
        }
    elif empty:
        assert result.stdout == "No collections found.\n"
    else:
        cells = [
            [cell.strip() for cell in line.strip("|").split("|")]
            for line in result.stdout.splitlines()
            if line.startswith("|")
        ]
        assert cells == [
            [
                "Collection",
                "Multitenancy",
                "Repl. Factor",
                "Vector Index",
                "Named Vectors",
                "Vectorizer",
            ],
            ["Books", "True", "2", "flat", "False", "None"],
        ]
        assert result.stdout.endswith("Total: 1 collections\n")


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize("tenant", [None, "north"])
def test_collection_count_uses_only_selected_scope(cli_runner, mode, tenant):
    args = [mode, "collection", "count", "Books"]
    if tenant is not None:
        args += ["--tenant", tenant]
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        collection = client.collections.get.return_value
        collection.__len__.return_value = 17
        scoped = collection.with_tenant.return_value
        scoped.__len__.return_value = 0
        result = cli_runner.invoke(main, args)

    assert result.exit_code == 0, result.stdout
    client.collections.get.assert_called_once_with("Books")
    collection.tenants.get.assert_not_called()
    if tenant is None:
        collection.with_tenant.assert_not_called()
        collection.__len__.assert_called_once_with()
        expected_count = 17
    else:
        collection.with_tenant.assert_called_once_with(tenant)
        collection.__len__.assert_not_called()
        scoped.__len__.assert_called_once_with()
        expected_count = 0
    if mode == "--json":
        assert json.loads(result.stdout)["data"] == {
            "collection": "Books",
            "tenant": tenant,
            "object_count": expected_count,
        }
    else:
        assert result.stdout == f"{expected_count}\n"
    client.close.assert_called_once_with()


def test_collection_list_connection_error_exit_code_5(cli_runner):
    mock_config = MagicMock()
    mock_config.target_description = "localhost:8080"
    mock_config.source = "default_localhost"
    mock_config.get_client.side_effect = WeaviateConnectionError("connection refused")

    with patch("weaviate_cli.main.ConfigManager", return_value=mock_config):
        result = cli_runner.invoke(main, ["collection", "list"])

    assert result.exit_code == 5
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "CONNECTION_FAILED"
    assert "WEAVIATE_URL" in payload["error"]["hint"]


def test_collection_schema_evolution_cli_commands(cli_runner):
    mock_client = MagicMock()
    mock_client.collections.exists.return_value = True
    mock_client.get_meta.return_value = {
        "version": "1.41.0",
        "modules": {"text2vec-transformers": {}, "generative-openai": {}},
    }
    mock_col = MagicMock()
    mock_col.config.get.return_value = MagicMock(
        properties=[],
        references=[],
        vector_config={},
        vectorizer=None,
        vector_index_type=MagicMock(value="hnsw"),
    )
    mock_client.collections.get.return_value = mock_col
    mock_config = MagicMock()
    mock_config.get_client.return_value = mock_client

    with patch("weaviate_cli.main.ConfigManager", return_value=mock_config):
        res_prop = cli_runner.invoke(
            main,
            [
                "collection",
                "add-property",
                "Articles",
                "--name",
                "tags",
                "--data-type",
                "text[]",
                "--description",
                "Topic tags",
            ],
        )
        assert res_prop.exit_code == 0, res_prop.stdout + res_prop.stderr
        prop_payload = json.loads(res_prop.stdout)
        assert prop_payload["data"]["property"] == "tags"
        assert prop_payload["data"]["kind"] == "property"
        assert prop_payload["data"]["added"] is True

        res_ref = cli_runner.invoke(
            main,
            [
                "collection",
                "add-property",
                "Articles",
                "--name",
                "related",
                "--data-type",
                "Author",
                "--data-type",
                "Publisher",
            ],
        )
        assert res_ref.exit_code == 0, res_ref.stdout + res_ref.stderr
        assert json.loads(res_ref.stdout)["data"]["kind"] == "reference"

        res_vec = cli_runner.invoke(
            main,
            [
                "collection",
                "add-vector",
                "Articles",
                "title_vec",
                "--vectorizer",
                "text2vec-transformers",
                "--source-property",
                "title",
                "--quantizer",
                "rq",
                "--rq-bits",
                "8",
            ],
        )
        assert res_vec.exit_code == 0, res_vec.stdout + res_vec.stderr
        assert json.loads(res_vec.stdout)["data"]["added"] == ["title_vec"]

        res_del_vec = cli_runner.invoke(
            main,
            ["collection", "delete-vector", "Articles", "title_vec", "--yes"],
        )
        assert res_del_vec.exit_code == 0, res_del_vec.stdout + res_del_vec.stderr
        del_payload = json.loads(res_del_vec.stdout)
        assert del_payload["data"]["vector"] == "title_vec"
        assert del_payload["data"]["async"] is True
        mock_col.config.delete_vector_index.assert_called_once_with("title_vec")

        res_upd_dry = cli_runner.invoke(
            main,
            [
                "collection",
                "update",
                "Articles",
                "--from-json",
                '{"invertedIndexConfig": {"bm25": {"b": 0.7}}, "propertyDescriptions": {"title": "Doc title"}}',
                "--dry-run",
            ],
        )
        assert res_upd_dry.exit_code == 0, res_upd_dry.stdout + res_upd_dry.stderr
        assert json.loads(res_upd_dry.stdout)["data"]["dry_run"] is True

        res_upd = cli_runner.invoke(
            main,
            [
                "collection",
                "update",
                "Articles",
                "--from-json",
                '{"description": "Updated", "generativeConfig": {"generative-openai": {"model": "gpt-4o"}}}',
            ],
        )
        assert res_upd.exit_code == 0, res_upd.stdout + res_upd.stderr
        assert json.loads(res_upd.stdout)["data"]["updated_fields"] == [
            "description",
            "generativeConfig",
        ]
