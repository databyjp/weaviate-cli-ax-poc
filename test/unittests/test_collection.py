"""Collection manager behavior, CLI contracts, and read-only mutation previews."""

import json
from types import SimpleNamespace
from unittest.mock import call

import httpx
import pytest
from grpc import StatusCode
from grpc.aio import AioRpcError, Metadata
from weaviate.collections.classes.config_vector_index import VectorIndexType
from weaviate.exceptions import (
    InsufficientPermissionsError,
    WeaviateConnectionError,
    WeaviateQueryError,
)

from test.unittests.conftest import parse_envelope
from test.unittests.fakes import fake_collection_config, fake_named_vector
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.collection_manager import CollectionManager

# Manager behavior


def _live(client, record=None, *, exists=True, version="1.40.7", modules=()):
    client.collections.exists.return_value = exists
    client._connection.get.return_value = (
        httpx.Response(200, json={"class": "Articles"})
        if exists
        else httpx.Response(404)
    )
    client.get_meta.return_value = {
        "version": version,
        "modules": {name: {} for name in modules},
    }
    collection = client.collections.get.return_value
    collection.config.get.return_value = (
        fake_collection_config() if record is None else record
    )
    return collection


def test_create_collection_from_spec(mock_client):
    _live(mock_client, exists=False)

    manager = CollectionManager(mock_client)
    spec = {"class": "articles", "vectorizer": "none"}
    mock_client.collections.create_from_dict.return_value = SimpleNamespace(
        name="Articles"
    )
    result = manager.create_collection(spec)

    mock_client.collections.create_from_dict.assert_called_once_with(spec)
    assert result == {
        "collection": "Articles",
        "created": True,
        "already_exists": False,
    }


def test_create_collection_existing_raises_conflict(mock_client):
    _live(mock_client)

    manager = CollectionManager(mock_client)
    with pytest.raises(CLIError) as exc_info:
        manager.create_collection({"class": "Articles", "vectorizer": "none"})

    assert exc_info.value.code == "COLLECTION_EXISTS"
    assert exc_info.value.exit_code == ExitCode.NOT_FOUND
    mock_client.collections.create_from_dict.assert_not_called()


def test_create_collection_existing_with_if_not_exists(mock_client):
    _live(mock_client)

    manager = CollectionManager(mock_client)
    result = manager.create_collection(
        {"class": "articles", "vectorizer": "none"}, if_not_exists=True
    )

    assert result == {
        "collection": "Articles",
        "created": False,
        "already_exists": True,
    }
    mock_client.collections.create_from_dict.assert_not_called()


def test_create_collection_missing_class_raises(mock_client):
    manager = CollectionManager(mock_client)
    with pytest.raises(CLIError) as exc_info:
        manager.create_collection({"vectorizer": "none"})
    assert exc_info.value.code == "INVALID_COLLECTION_SPEC"
    assert exc_info.value.exit_code == ExitCode.USAGE


def test_get_collection_returns_dict_and_raises_not_found(mock_client):
    native = {
        "class": "Articles",
        "vectorIndexConfig": {"distance": "dot"},
        "invertedIndexConfig": {"tokenizerUserDict": {"dict": "example"}},
    }
    mock_client._connection.get.side_effect = [
        httpx.Response(200, json=native),
        httpx.Response(404),
    ]
    manager = CollectionManager(mock_client)
    assert manager.get_collection("ns1:Articles") == native
    assert (
        mock_client._connection.get.call_args.kwargs["path"] == "/schema/ns1:Articles"
    )

    with pytest.raises(CLIError) as exc_info:
        manager.get_collection("Missing")
    assert exc_info.value.code == "COLLECTION_NOT_FOUND"
    assert exc_info.value.exit_code == ExitCode.NOT_FOUND


def test_list_collections_reads_full_schemas_once(mock_client):
    legacy = fake_collection_config(
        vectorizer="text2vec-weaviate", vector_index_type=VectorIndexType.HNSW
    )
    named = fake_collection_config(
        vector_config={
            "title": fake_named_vector(VectorIndexType.FLAT, "text2vec-transformers")
        },
        mt_enabled=True,
        factor=3,
    )
    mock_client.collections.list_all.return_value = {"Articles": legacy, "Books": named}

    rows = CollectionManager(mock_client).list_collections()
    assert mock_client.mock_calls == [call.collections.list_all(simple=False)]
    assert rows == [
        {
            "name": "Articles",
            "multitenancy": False,
            "replication_factor": 1,
            "vector_index": "hnsw",
            "named_vectors": False,
            "vectorizer": "text2vec-weaviate",
        },
        {
            "name": "Books",
            "multitenancy": True,
            "replication_factor": 3,
            "vector_index": "flat",
            "named_vectors": True,
            "vectorizer": "text2vec-transformers",
        },
    ]


def test_delete_only_named_collection(mock_client):
    mock_collections = mock_client.collections
    manager = CollectionManager(mock_client)

    mock_client._connection.get.return_value = httpx.Response(
        200, json={"class": "Articles"}
    )
    res = manager.delete_collection("Articles")
    assert res == {"deleted": ["Articles"], "count": 1}
    mock_collections.delete.assert_called_once_with("Articles")

    mock_collections.list_all.assert_not_called()


@pytest.mark.parametrize(
    ("status", "schema", "error"),
    [
        (404, {}, "COLLECTION_NOT_FOUND"),
        (200, {"class": "Books"}, "COLLECTION_IS_ALIAS"),
    ],
)
def test_delete_rejects_missing_or_aliased_target(mock_client, status, schema, error):
    mock_client._connection.get.return_value = httpx.Response(status, json=schema)
    with pytest.raises(CLIError) as exc_info:
        CollectionManager(mock_client).delete_collection("Other")
    assert exc_info.value.code == error
    mock_client.collections.delete.assert_not_called()


@pytest.mark.parametrize(
    "operation, args",
    [
        ("add_property", ({"name": "title", "dataType": ["text"]},)),
        ("add_vector", ({"title": {}},)),
        ("delete_vector", ("title",)),
        ("delete_property_index", ("title", "searchable")),
        ("replace_definition", ({"class": "Missing"},)),
    ],
)
def test_mutation_rejects_missing_collection(mock_client, operation, args):
    _live(mock_client, exists=False)
    mock_client._connection.get.return_value = httpx.Response(404)
    manager = CollectionManager(mock_client)

    with pytest.raises(CLIError) as exc_info:
        getattr(manager, operation)("Missing", *args)

    assert exc_info.value.code == "COLLECTION_NOT_FOUND"
    assert exc_info.value.exit_code == ExitCode.NOT_FOUND
    assert exc_info.value.message == "Collection 'Missing' does not exist."
    assert (
        exc_info.value.hint
        == "Run 'weaviatectl collection list' to see existing collections."
    )
    mock_client._connection.put.assert_not_called()
    mock_client._connection.post.assert_not_called()
    mock_client.collections.get.assert_not_called()
    mock_client.collections.delete.assert_not_called()


@pytest.mark.parametrize("version", ["1.39.17", "1.40.0-rc.1", "1.40.0"])
def test_delete_vector_only_calls_ga_endpoint(mock_client, version):
    collection = _live(mock_client, version=version)
    if version == "1.40.0":
        CollectionManager(mock_client).delete_vector("Articles", "title_vec")
        collection.config.delete_vector_index.assert_called_once_with("title_vec")
        return
    with pytest.raises(CLIError) as exc_info:
        CollectionManager(mock_client).delete_vector("Articles", "title_vec")
    assert exc_info.value.code == "UNSUPPORTED_SERVER_VERSION"
    mock_client.collections.get.assert_not_called()


def test_delete_property_index(mock_client):
    mock_col = _live(mock_client)
    mock_col.config.delete_property_index.return_value = True

    manager = CollectionManager(mock_client)
    res = manager.delete_property_index("Articles", "price", "range-filters")
    assert res == {
        "collection": "Articles",
        "property": "price",
        "index_type": "rangeFilters",
        "deleted": True,
    }
    mock_col.config.delete_property_index.assert_called_once_with(
        property_name="price", index_name="rangeFilters"
    )


def test_create_collection_falls_through_when_exists_is_forbidden(mock_client):
    import httpx
    from weaviate.exceptions import (
        InsufficientPermissionsError,
        UnexpectedStatusCodeError,
    )

    mock_collections = mock_client.collections
    mock_collections.create_from_dict.return_value = SimpleNamespace(name="Articles")
    mock_client._connection.get.side_effect = InsufficientPermissionsError(
        httpx.Response(
            403,
            json={
                "error": [
                    {
                        "message": "insufficient permissions to read_collections [Articles]"
                    }
                ]
            },
        )
    )

    manager = CollectionManager(mock_client)
    spec = {"class": "Articles", "vectorizer": "none"}

    # Caller with create_collections (but without read_collections) succeeds.
    res = manager.create_collection(spec)
    assert res == {"collection": "Articles", "created": True, "already_exists": False}
    mock_collections.create_from_dict.assert_called_once_with(spec)

    # Caller with neither read nor create sees the real create_collections denial.
    mock_collections.create_from_dict.side_effect = InsufficientPermissionsError(
        httpx.Response(
            403,
            json={
                "error": [
                    {
                        "message": "insufficient permissions to create_collections [Articles]"
                    }
                ]
            },
        )
    )
    with pytest.raises(InsufficientPermissionsError) as exc_info:
        manager.create_collection(spec)
    assert "create_collections" in str(exc_info.value)

    # --if-not-exists still succeeds idempotently on 422 already-exists after 403 exists.
    resp = httpx.Response(
        422, json={"error": [{"message": "class Articles already exists"}]}
    )
    mock_collections.create_from_dict.side_effect = UnexpectedStatusCodeError(
        "Collection may not have been created properly.", resp
    )
    res_skip = manager.create_collection(spec, if_not_exists=True)
    assert res_skip == {
        "collection": "Articles",
        "created": False,
        "already_exists": True,
    }


# CLI contracts


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_collection_get_emits_native_schema(mock_target, invoke_cli, mode):
    native = {
        "class": "Articles",
        "vectorIndexConfig": {"distance": "dot"},
        "invertedIndexConfig": {"tokenizerUserDict": {"dict": "sample"}},
    }
    mock_target.client._connection.get.return_value = httpx.Response(200, json=native)
    result = invoke_cli([mode, "collection", "get", "Articles"])
    assert result.exit_code == 0
    rendered = json.loads(result.stdout)
    assert (rendered["data"] if mode == "--json" else rendered) == native


def test_collection_create_from_json_and_envelope(mock_target, invoke_cli):
    mock_client = mock_target.client
    _live(mock_client, exists=False, version="1.37.1")

    mock_client.collections.create_from_dict.return_value = SimpleNamespace(
        name="Articles"
    )
    schema = {
        "Class": "articles",
        "futureSetting": {"snake_case": 12},
        "properties": [{"newField": True}],
    }
    result = invoke_cli(
        ["collection", "create", "--from-json", json.dumps(schema)],
    )

    assert result.exit_code == 0, result.stdout + result.stderr
    mock_client.collections.create_from_dict.assert_called_once_with(schema)
    payload = parse_envelope(result)
    assert payload["data"] == {
        "collection": "Articles",
        "created": True,
        "already_exists": False,
    }
    assert payload["error"] is None
    assert payload["metadata"]["command"] == "collection create"
    assert payload["metadata"]["exit_code"] == 0


def test_collection_create_from_file_and_stdin(mock_target, invoke_cli, tmp_path):
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(
        json.dumps({"class": "Original", "vectorizer": "none"}), encoding="utf-8"
    )
    mock_client = mock_target.client
    _live(mock_client, exists=False, version="1.37.1")

    mock_client.collections.create_from_dict.side_effect = [
        SimpleNamespace(name="Original"),
        SimpleNamespace(name="FromStdin"),
    ]
    res_file = invoke_cli(
        [
            "collection",
            "create",
            "--from-file",
            str(schema_file),
        ],
    )
    assert res_file.exit_code == 0, res_file.stdout
    mock_client.collections.create_from_dict.assert_called_with(
        {"class": "Original", "vectorizer": "none"}
    )

    res_stdin = invoke_cli(
        ["collection", "create", "--from-file", "-"],
        input=json.dumps({"class": "FromStdin", "vectorizer": "none"}),
    )
    assert res_stdin.exit_code == 0, res_stdin.stdout
    mock_client.collections.create_from_dict.assert_called_with(
        {"class": "FromStdin", "vectorizer": "none"}
    )


def test_collection_create_validate_offline_and_dry_run_live(mock_target, invoke_cli):
    mock_client = mock_target.client
    _live(mock_client, exists=False, version="1.37.1", modules=("text2vec-weaviate",))

    offline = invoke_cli(
        [
            "collection",
            "create",
            "--from-json",
            '{"class": "Articles", "vectorizer": "text2vec-transformers"}',
            "--validate",
        ],
    )
    assert offline.exit_code == 0, offline.stdout
    mock_target.config.get_client.assert_not_called()
    assert parse_envelope(offline)["data"]["cluster_checked"] is False

    # Preview checks existence, not whether the cluster accepts this vectorizer.
    live = invoke_cli(
        [
            "collection",
            "create",
            "--from-json",
            '{"class": "Articles", "vectorizer": "text2vec-transformers"}',
            "--dry-run",
        ],
    )
    assert live.exit_code == 0
    assert parse_envelope(live)["data"]["action"] == "create"
    mock_client.collections.create_from_dict.assert_not_called()


@pytest.mark.parametrize(
    "args,code",
    [
        ([], "MISSING_SCHEMA_INPUT"),
        (["--from-json", '{"name":"Articles"}'], "INVALID_COLLECTION_SPEC"),
        (
            ["--from-json", '{"class":"Books","CLASS":"Books"}'],
            "INVALID_COLLECTION_SPEC",
        ),
        (
            ["--from-json", '{"Class":"Books","class":"Other"}'],
            "INVALID_COLLECTION_SPEC",
        ),
    ],
)
def test_collection_create_invalid_input(mock_target, invoke_json, args, code):
    _, result = invoke_json(["collection", "create", *args], expect_exit=2)
    assert result["error"]["code"] == code
    mock_target.config.get_client.assert_not_called()


def test_collection_create_text_mode_routes_errors_to_stderr(mock_target, invoke_cli):
    result = invoke_cli(
        ["--no-json", "collection", "create", "--from-json", '{"name": "Docs"}'],
    )
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "Error [INVALID_COLLECTION_SPEC]" in result.stderr
    assert "class" in result.stderr


@pytest.mark.parametrize("key", ["objectTtlConfig", "objectTTLConfig"])
def test_replacing_with_ttl_requires_confirmation_before_connecting(
    mock_target, invoke_cli, key
):
    definition = {"CLASS": "Books", key: {"enabled": True, "defaultTtl": 10}}
    args = [
        "collection",
        "update",
        "Books",
        "--definition-json",
        json.dumps(definition),
    ]
    refused = invoke_cli(args)
    assert refused.exit_code == 2 and "--yes" in refused.stdout
    mock_target.config.get_client.assert_not_called()
    mock_target.client._connection.get.return_value = httpx.Response(
        200, json={"class": "Books"}
    )
    allowed = invoke_cli([*args, "--yes"])
    assert allowed.exit_code == 0, allowed.stdout
    assert (
        mock_target.client._connection.put.call_args.kwargs["weaviate_object"]
        == definition
    )


def test_collection_delete_requires_confirmation(mock_target, invoke_cli):
    mock_client = mock_target.client
    mock_client._connection.get.return_value = httpx.Response(200, json={"class": "A"})

    blocked_single = invoke_cli(["collection", "delete", "A"])
    assert blocked_single.exit_code == 2
    assert parse_envelope(blocked_single)["error"]["code"] == "CONFIRMATION_REQUIRED"
    mock_client.collections.delete.assert_not_called()

    allowed_single = invoke_cli(["collection", "delete", "A", "--yes"])
    assert allowed_single.exit_code == 0, allowed_single.stdout
    assert parse_envelope(allowed_single)["data"] == {
        "deleted": ["A"],
        "count": 1,
    }

    mock_client.collections.delete.assert_called_once_with("A")


@pytest.mark.parametrize(
    "args", [["--yes"], ["--all"], ["--all", "--yes"], ["A", "--all", "--yes"]]
)
def test_collection_delete_requires_one_name_and_rejects_all(
    mock_target, invoke_cli, args
):
    result = invoke_cli(["collection", "delete", *args])
    assert result.exit_code == 2
    assert parse_envelope(result)["error"]["code"] == "USAGE_ERROR"
    mock_target.config.get_client.assert_not_called()


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize("empty", [False, True], ids=["populated", "empty"])
def test_collection_list_renders_schema_inventory(mock_target, invoke_cli, mode, empty):
    schema = fake_collection_config(vector_index_type="flat", mt_enabled=True, factor=2)
    client = mock_target.client
    client.collections.list_all.return_value = {} if empty else {"Books": schema}
    result = invoke_cli([mode, "collection", "list"])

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
        assert parse_envelope(result) == {
            "data": {"collections": [] if empty else [row], "total": 0 if empty else 1},
            "error": None,
            "metadata": {"command": "collection list", "exit_code": 0},
        }
    elif empty:
        assert result.stdout == "No collections visible to this identity.\n"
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
        assert result.stdout.endswith("Visible collections: 1\n")


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize("tenant", [None, "north"])
def test_collection_count_uses_only_selected_scope(
    mock_target, invoke_cli, mode, tenant
):
    args = [mode, "collection", "count", "Books"]
    if tenant is not None:
        args += ["--tenant", tenant]
    client = mock_target.client
    collection = client.collections.get.return_value
    collection.__len__.return_value = 17
    scoped = collection.with_tenant.return_value
    scoped.__len__.return_value = 0
    result = invoke_cli(args)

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
        assert parse_envelope(result)["data"] == {
            "collection": "Books",
            "tenant": tenant,
            "object_count": expected_count,
        }
    else:
        assert result.stdout == f"{expected_count}\n"
    client.close.assert_called_once_with()


@pytest.mark.parametrize(
    "message,code,exit_code",
    [
        (
            "parse params: could not find class Books in schema",
            "COLLECTION_NOT_FOUND",
            4,
        ),
        (
            "aggregate: class Books has multi-tenancy enabled, but request was without tenant",
            "TENANT_REQUIRED",
            2,
        ),
        ("aggregate: unrelated failure", "RUNTIME_ERROR", 1),
    ],
)
def test_count_classifies_known_aggregate_errors_without_preflight(
    mock_target, invoke_json, message, code, exit_code
):
    rpc = AioRpcError(StatusCode.UNKNOWN, Metadata(), Metadata(), message)
    error = WeaviateQueryError(str(rpc), "GRPC search")
    error.__context__ = rpc
    client = mock_target.client
    collection = client.collections.get.return_value
    collection.__len__.side_effect = error
    _, envelope = invoke_json("collection count Books", expect_exit=exit_code)
    assert envelope["error"]["code"] == code
    assert message in envelope["error"]["message"]
    if code == "TENANT_REQUIRED":
        assert "--tenant" in envelope["error"]["hint"]
    client.collections.get.assert_called_once_with("Books")
    collection.__len__.assert_called_once_with()
    client.collections.exists.assert_not_called()
    collection.config.get.assert_not_called()


def test_collection_list_connection_error_exit_code_5(mock_target, invoke_cli):
    mock_config = mock_target.config
    mock_config.target_description = "localhost:8080"
    mock_config.source = "default_localhost"
    mock_config.get_client.side_effect = WeaviateConnectionError("connection refused")

    result = invoke_cli(["collection", "list"])

    assert result.exit_code == 5
    payload = parse_envelope(result)
    assert payload["error"]["code"] == "CONNECTION_FAILED"
    assert "WEAVIATE_URL" in payload["error"]["hint"]


@pytest.mark.parametrize(
    "args,name",
    [
        ("collection create --template", "Articles"),
        ("--json collection create --template", "Articles"),
        ("collection create --template --json", "Articles"),
    ],
)
def test_template_stays_file_ready(args, name, invoke_cli, mock_target):
    result = invoke_cli(args)
    assert result.exit_code == 0 and not result.stderr
    schema = json.loads(result.stdout)
    assert schema["class"] == name and "properties" in schema and "data" not in schema
    mock_target.config.get_client.assert_not_called()


@pytest.mark.parametrize(
    "options,code",
    [
        ("--template", None),
        ("--template --from-json '{}'", "CONFLICTING_OPTIONS"),
        ("--from-json '{}'", "INVALID_CONFIG"),
    ],
)
def test_collection_create_with_malformed_default_profile(
    tmp_path, isolated_env, invoke_cli, options, code
):
    profile = tmp_path / ".config/weaviate/config.json"
    profile.parent.mkdir(parents=True)
    profile.write_text("{")
    with isolated_env():
        result = invoke_cli(f"collection create {options}")
    if code:
        assert result.exit_code == 2 and parse_envelope(result)["error"]["code"] == code
    else:
        assert result.exit_code == 0 and result.stderr == ""
        assert json.loads(result.stdout)["class"] == "Articles"


# Read-only previews


@pytest.mark.parametrize(
    "exists,options,expected",
    [
        (False, [], "create"),
        (True, ["--if-not-exists"], "skip"),
        (True, [], "COLLECTION_EXISTS"),
    ],
)
def test_create_preview(reads, invoke_preview, exists, options, expected):
    reads.client._connection.get.return_value = (
        httpx.Response(200, json={"class": "Books"}) if exists else httpx.Response(404)
    )
    conflict = expected == "COLLECTION_EXISTS"
    result = invoke_preview(
        "collection",
        "create",
        "--from-json",
        '{"class":"Books"}',
        *options,
        exit_code=4 if conflict else 0,
    )
    assert result["code" if conflict else "action"] == expected
    assert reads.client._connection.get.call_args.kwargs["path"] == "/schema/Books"


@pytest.mark.parametrize(
    "command",
    [
        ["collection", "update", "Books", "--definition-json", '{"class":"Books"}'],
        ["collection", "delete", "Books"],
    ],
)
def test_missing_target_is_not_a_successful_preview(reads, invoke_preview, command):
    reads.client.collections.exists.return_value = False
    reads.client._connection.get.return_value = httpx.Response(404)
    assert invoke_preview(*command, exit_code=4)["code"] == "COLLECTION_NOT_FOUND"
    reads.config_get.assert_not_called()


@pytest.mark.parametrize("confirmation", [[], ["--yes"]])
def test_delete_preview_reads_only_the_target_schema(
    reads, invoke_preview, confirmation
):
    data = invoke_preview("collection", "delete", "Books", *confirmation)
    assert data["action"] == "delete" and data["collection"] == "Books"
    assert reads.client._connection.get.call_args.kwargs["path"] == "/schema/Books"
    reads.client.collections.get.assert_not_called()


def test_forbidden_create_preview_does_not_fall_through_to_create(
    reads, invoke_preview
):
    reads.client._connection.get.side_effect = InsufficientPermissionsError(
        httpx.Response(403, json={"error": [{"message": "forbidden"}]})
    )
    data = invoke_preview(
        "collection", "create", "--from-json", '{"class":"Books"}', "--if-not-exists"
    )
    assert data["action"] == "create"
    assert data["already_exists"] is None
    reads.client._connection.get.assert_called_once()


@pytest.mark.parametrize(
    "exists,options,expected",
    [
        (False, [], "add"),
        (True, ["--if-not-exists"], "skip"),
        (True, [], "PROPERTY_EXISTS"),
    ],
)
def test_property_preview_uses_shared_reference_namespace(
    reads, invoke_preview, exists, options, expected
):
    reads.client._connection.get.return_value = httpx.Response(
        200,
        json={
            "class": "Books",
            "properties": [{"name": "author", "dataType": ["Author"]}]
            if exists
            else [],
        },
    )
    conflict = expected == "PROPERTY_EXISTS"
    result = invoke_preview(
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
        assert result["property"] == "author"
    reads.client._connection.get.assert_called_once()


@pytest.mark.parametrize("options", [[], ["--dry-run"]])
def test_create_if_not_exists_rejects_alias(reads, invoke_json, options):
    reads.client._connection.get.return_value = httpx.Response(
        200, json={"class": "Primary"}
    )
    _, envelope = invoke_json(
        [
            "collection",
            "create",
            "--from-json",
            '{"class":"Blue"}',
            "--if-not-exists",
            *options,
        ],
        expect_exit=2,
    )
    error = envelope["error"]
    assert error["code"] == "COLLECTION_IS_ALIAS"
    assert "Blue" in error["message"] and "Primary" in error["message"]
    reads.client._connection.get.assert_called_once()
    reads.client.alias.get.assert_not_called()


@pytest.mark.parametrize(
    "definition,options",
    [
        ({"name": "title", "Name": "summary"}, []),
        ({"Name": "summary", "name": "title"}, ["--dry-run"]),
        ({"name": "title", "NAME": "title"}, ["--validate"]),
    ],
)
def test_add_property_rejects_ambiguous_name(
    mock_target, invoke_json, definition, options
):
    _, envelope = invoke_json(
        [
            "collection",
            "add-property",
            "Books",
            "--from-json",
            json.dumps(definition),
            *options,
        ],
        expect_exit=2,
    )
    assert envelope["error"]["code"] == "INVALID_PROPERTY_SPEC"
    mock_target.config.get_client.assert_not_called()


def test_reference_add_posts_supplied_fields(mock_target, invoke_json):
    connection = mock_target.client._connection
    connection.get.return_value = httpx.Response(200, json={"class": "Books"})
    definition = {"Name": "author", "dataType": ["Authors"], "indexSearchable": False}
    _, envelope = invoke_json(
        ["collection", "add-property", "Books", "--from-json", json.dumps(definition)]
    )
    assert envelope["data"]["property"] == "author"
    assert connection.post.call_args.kwargs["path"] == "/schema/Books/properties"
    assert connection.post.call_args.kwargs["weaviate_object"] == definition


def test_vector_wrapper_requires_unwrapping_or_explicit_name(mock_target, invoke_json):
    args = ["collection", "add-vector", "Books"]
    vector = {"vectorizer": {"none": {}}}
    wrapped = {"vectorConfig": {"title": vector}}
    _, rejected = invoke_json(
        [*args, "--from-json", json.dumps(wrapped)], expect_exit=2
    )
    assert rejected["error"]["code"] == "INVALID_VECTOR_SPEC"
    assert "VECTOR_NAME" in rejected["error"]["hint"]
    mock_target.config.get_client.assert_not_called()

    _, valid = invoke_json(
        [*args, "vectorConfig", "--from-json", json.dumps(vector), "--validate"]
    )
    assert valid["data"]["vectors"] == {"vectorConfig": vector}


def test_vector_preview_partitions_requested_names(reads, invoke_preview):
    current = {
        "class": "Books",
        "vectorConfig": {"title": {"vectorizer": {"none": {}}}},
        "newServerField": 42,
    }
    reads.client._connection.get.return_value = httpx.Response(200, json=current)
    definitions = {name: {"vectorizer": {"none": {}}} for name in ("title", "body")}
    data = invoke_preview(
        "collection",
        "add-vector",
        "Books",
        "--from-json",
        json.dumps(definitions),
        "--if-not-exists",
    )
    assert data["would_add"] == ["body"] and data["would_skip"] == ["title"]
    assert data["definition"] == {
        **current,
        "vectorConfig": {**current["vectorConfig"], "body": definitions["body"]},
    }
