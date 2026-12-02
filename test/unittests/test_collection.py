"""Unit tests for CollectionManager adapter (data-only, no stdout coupling)."""

import json
import shlex
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import httpx
import pytest
import weaviate.classes.config as wvc
from weaviate.collections.classes.config_vector_index import VectorIndexType
from weaviate.exceptions import InsufficientPermissionsError, WeaviateConnectionError

from test.unittests.conftest import parse_envelope
from test.unittests.fakes import fake_collection_config, fake_named_vector
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.collection_manager import CollectionManager
from weaviate_cli.specs.collection.from_flags import update_patch_from_flags


@pytest.mark.parametrize(
    "clock",
    [
        "create",
        "creationTime",
        "update",
        "updateTime",
        "_creationTimeUnix",
        "_lastUpdateTimeUnix",
    ],
)
def test_declarative_ttl_preserves_delete_on(clock, mock_client):
    mock_client.collections = MagicMock()
    CollectionManager(mock_client).update_collection_from_spec(
        "Books", {"objectTtlConfig": {"deleteOn": clock, "defaultTtl": 3600}}
    )
    update = mock_client.collections.get.return_value.config.update.call_args.kwargs
    assert update["object_ttl_config"].model_dump()["deleteOn"] == clock


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (
            {"object_ttl_type": "create", "object_ttl_time": 60},
            {"enabled": True, "deleteOn": "_creationTimeUnix", "defaultTtl": 60},
        ),
        (
            {"object_ttl_type": "update", "object_ttl_time": 60},
            {"enabled": True, "deleteOn": "_lastUpdateTimeUnix", "defaultTtl": 60},
        ),
        (
            {
                "object_ttl_type": "property",
                "object_ttl_property_name": "create",
                "object_ttl_time": 60,
                "object_ttl_filter_expired": False,
            },
            {
                "enabled": True,
                "deleteOn": "create",
                "defaultTtl": 60,
                "filterExpiredObjects": False,
            },
        ),
        ({"object_ttl_type": "disable"}, {"enabled": False}),
        ({"description": "No TTL change"}, None),
    ],
)
def test_flag_ttl_update_sent_to_sdk(mock_client, options, expected):
    mock_client.collections = MagicMock()
    config = mock_client.collections.get.return_value.config
    config.get.return_value = fake_collection_config()

    CollectionManager(mock_client).update_collection("Books", **options)

    ttl = config.update.call_args.kwargs["object_ttl_config"]
    assert (ttl.model_dump(exclude_none=True) if ttl is not None else None) == expected


@pytest.mark.parametrize(
    ("patch", "expected"),
    [
        (
            {"delete_on": "create", "default_ttl": 0, "filter_expired_objects": False},
            {
                "enabled": True,
                "deleteOn": "create",
                "defaultTtl": 0,
                "filterExpiredObjects": False,
            },
        ),
        (
            {"deleteOn": "_creationTimeUnix"},
            {"enabled": True, "deleteOn": "_creationTimeUnix"},
        ),
        ({"enabled": False}, {"enabled": False}),
    ],
)
def test_patch_ttl_update_sent_to_sdk(mock_client, patch, expected):
    mock_client.collections = MagicMock()
    manager = CollectionManager(mock_client)
    manager.update_collection_from_spec("Books", {"objectTtlConfig": patch})
    config = mock_client.collections.get.return_value.config
    ttl = config.update.call_args.kwargs["object_ttl_config"]
    assert ttl.model_dump(exclude_none=True) == expected


def test_patch_without_ttl_does_not_send_ttl(mock_client):
    mock_client.collections = MagicMock()
    CollectionManager(mock_client).update_collection_from_spec(
        "Books", {"description": "No TTL change"}
    )
    config = mock_client.collections.get.return_value.config
    assert "object_ttl_config" not in config.update.call_args.kwargs


def test_create_collection_from_spec(mock_client):
    mock_collections = MagicMock()
    mock_client.collections = mock_collections
    mock_collections.exists.return_value = False

    manager = CollectionManager(mock_client)
    spec = {"class": "Articles", "vectorizer": "none"}
    result = manager.create_collection(spec)

    mock_collections.create_from_dict.assert_called_once_with(spec)
    assert result == {
        "collection": "Articles",
        "created": True,
        "already_exists": False,
    }


def test_create_collection_existing_raises_conflict(mock_client):
    mock_collections = MagicMock()
    mock_client.collections = mock_collections
    mock_collections.exists.return_value = True

    manager = CollectionManager(mock_client)
    with pytest.raises(CLIError) as exc_info:
        manager.create_collection({"class": "Articles", "vectorizer": "none"})

    assert exc_info.value.code == "COLLECTION_EXISTS"
    assert exc_info.value.exit_code == ExitCode.NOT_FOUND
    mock_collections.create_from_dict.assert_not_called()


def test_create_collection_existing_with_if_not_exists(mock_client):
    mock_collections = MagicMock()
    mock_client.collections = mock_collections
    mock_collections.exists.return_value = True

    manager = CollectionManager(mock_client)
    result = manager.create_collection(
        {"class": "Articles", "vectorizer": "none"}, if_not_exists=True
    )

    assert result == {
        "collection": "Articles",
        "created": False,
        "already_exists": True,
    }
    mock_collections.create_from_dict.assert_not_called()


def test_create_collection_missing_class_raises(mock_client):
    manager = CollectionManager(mock_client)
    with pytest.raises(CLIError) as exc_info:
        manager.create_collection({"vectorizer": "none"})
    assert exc_info.value.code == "INVALID_COLLECTION_SPEC"
    assert exc_info.value.exit_code == ExitCode.USAGE


def test_get_collection_returns_dict_and_raises_not_found(mock_client):
    mock_client._connection = MagicMock()
    response = mock_client._connection.get.return_value
    native = {
        "class": "Articles",
        "vectorIndexConfig": {"distance": "dot"},
        "invertedIndexConfig": {"tokenizerUserDict": {"dict": "example"}},
    }
    response.status_code = 200
    response.json.return_value = native
    manager = CollectionManager(mock_client)
    assert manager.get_collection("ns1:Articles") == native
    assert (
        mock_client._connection.get.call_args.kwargs["path"] == "/schema/ns1:Articles"
    )

    response.status_code = 404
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
    mock_client.collections = MagicMock()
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
    mock_collections = MagicMock()
    mock_client.collections = mock_collections
    manager = CollectionManager(mock_client)

    mock_client._connection.get.return_value.json.return_value = {"class": "Articles"}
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
    response = mock_client._connection.get.return_value
    response.status_code = status
    response.json.return_value = schema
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
        ("update_collection_from_spec", ({"description": "new"},)),
        ("update_collection", ()),
    ],
)
def test_mutation_rejects_missing_collection(mock_client, operation, args):
    mock_client.collections = MagicMock()
    mock_client.collections.exists.return_value = False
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
    mock_client.collections.exists.assert_called_once_with("Missing")
    mock_client.collections.get.assert_not_called()
    mock_client.collections.delete.assert_not_called()


@pytest.mark.filterwarnings(
    "ignore:Dep029:DeprecationWarning", "ignore:Dep030:DeprecationWarning"
)
def test_update_collection_with_ttl_and_warnings(mock_client):
    mock_collections = MagicMock()
    mock_client.collections = mock_collections
    mock_collections.exists.return_value = True
    mock_client.get_meta.return_value = {"version": "1.37.3"}

    mock_collection = MagicMock()
    mock_collections.get.return_value = mock_collection
    mock_collection.config.get.return_value = fake_collection_config(mt_enabled=True)
    mock_collection.config.get.return_value.multi_tenancy_config.auto_tenant_creation = False
    mock_collection.config.get.return_value.multi_tenancy_config.auto_tenant_activation = False

    manager = CollectionManager(mock_client)
    res = manager.update_collection(
        collection="Articles",
        description="Updated",
        replication_factor=3,
        async_enabled=True,
        auto_tenant_creation=True,
        object_ttl_type="property",
        object_ttl_time=3600,
        object_ttl_filter_expired=True,
        object_ttl_property_name="expiresAt",
        async_replication_config={"max_workers": 10},
    )

    assert res["collection"] == "Articles"
    assert res["updated"] is True
    assert any("max_workers removed" in w for w in res["warnings"])
    mock_collection.config.update.assert_called_once()
    ttl = mock_collection.config.update.call_args.kwargs["object_ttl_config"]
    assert ttl.model_dump() == {
        "enabled": True,
        "deleteOn": "expiresAt",
        "defaultTtl": 3600,
        "filterExpiredObjects": True,
    }


def test_update_collection_guardrails(mock_client):
    mock_collections = MagicMock()
    mock_client.collections = mock_collections
    manager = CollectionManager(mock_client)

    with pytest.raises(CLIError) as exc_info:
        manager.update_collection(
            collection="Articles",
            object_ttl_type="create",
            object_ttl_property_name="expiresAt",
        )
    assert exc_info.value.code == "INVALID_TTL_CONFIG"
    assert exc_info.value.exit_code == ExitCode.USAGE


def test_add_property_primitive_nested_and_references(mock_client):
    mock_collections = MagicMock()
    mock_client.collections = mock_collections
    mock_collections.exists.return_value = True

    mock_col = MagicMock()
    mock_col.config.get.return_value = fake_collection_config(
        properties=[SimpleNamespace(name="existing")]
    )
    mock_collections.get.return_value = mock_col

    manager = CollectionManager(mock_client)

    # Primitive + nested property
    res = manager.add_property(
        "Articles",
        {
            "name": "meta",
            "dataType": ["object"],
            "description": "Metadata",
            "nestedProperties": [{"name": "source", "dataType": ["text"]}],
        },
    )
    assert res == {
        "collection": "Articles",
        "property": "meta",
        "kind": "property",
        "data_type": ["object"],
        "added": True,
        "already_exists": False,
    }
    mock_col.config.add_property.assert_called_once()
    added_prop = mock_col.config.add_property.call_args[0][0]
    assert isinstance(added_prop, wvc.Property)
    assert added_prop.name == "meta"
    assert added_prop.nestedProperties is not None

    # Single-target cross-reference
    res_ref = manager.add_property(
        "Articles", {"name": "hasAuthor", "dataType": ["Author"]}
    )
    assert res_ref["kind"] == "reference"
    assert isinstance(
        mock_col.config.add_reference.call_args[0][0], wvc.ReferenceProperty
    )

    # Multi-target cross-reference
    res_multi = manager.add_property(
        "Articles", {"name": "related", "dataType": ["Author", "Publisher"]}
    )
    assert res_multi["kind"] == "reference"
    assert isinstance(
        mock_col.config.add_reference.call_args[0][0], wvc.ReferencePropertyMultiTarget
    )

    # Existing property: conflict by default, idempotent with --if-not-exists
    with pytest.raises(CLIError) as exists_exc:
        manager.add_property("Articles", {"name": "existing", "dataType": ["text"]})
    assert exists_exc.value.code == "PROPERTY_EXISTS"
    assert exists_exc.value.exit_code == ExitCode.NOT_FOUND

    skipped = manager.add_property(
        "Articles",
        {"name": "existing", "dataType": ["text"]},
        if_not_exists=True,
    )
    assert skipped["added"] is False
    assert skipped["already_exists"] is True


def test_add_vector_and_delete_vector(mock_client):
    mock_collections = MagicMock()
    mock_client.collections = mock_collections
    mock_collections.exists.return_value = True

    mock_col = MagicMock()
    mock_col.config.get.return_value = fake_collection_config(
        vector_config={"existing_vec": fake_named_vector()}
    )
    mock_collections.get.return_value = mock_col

    manager = CollectionManager(mock_client)

    res = manager.add_vector(
        "Articles",
        {
            "title_vec": {
                "vectorizer": {"text2vec-transformers": {"properties": ["title"]}},
                "vectorIndexType": "hfresh",
                "vectorIndexConfig": {"distance": "cosine", "rq": {"bits": 8}},
            }
        },
    )
    assert res == {"collection": "Articles", "added": ["title_vec"], "skipped": []}
    mock_col.config.add_vector.assert_called_once()
    vec_cfg = mock_col.config.add_vector.call_args.kwargs["vector_config"]
    assert vec_cfg.name == "title_vec"

    # Existing vector conflict & if_not_exists skip
    with pytest.raises(CLIError) as exc_info:
        manager.add_vector("Articles", {"existing_vec": {"vectorizer": {"none": {}}}})
    assert exc_info.value.code == "VECTOR_EXISTS"
    assert exc_info.value.exit_code == ExitCode.NOT_FOUND

    res_skip = manager.add_vector(
        "Articles",
        {"existing_vec": {"vectorizer": {"none": {}}}},
        if_not_exists=True,
    )
    assert res_skip == {
        "collection": "Articles",
        "added": [],
        "skipped": ["existing_vec"],
    }

    mock_client.get_meta.return_value = {"version": "1.40.0"}
    del_res = manager.delete_vector("Articles", "title_vec")
    mock_col.config.delete_vector_index.assert_called_once_with("title_vec")
    assert del_res["deleted"] is True
    assert del_res["async"] is True


@pytest.mark.parametrize("version", ["1.39.17", "1.40.0-rc.1"])
def test_delete_vector_never_calls_experimental_endpoint(mock_client, version):
    mock_client.collections.exists.return_value = True
    mock_client.get_meta.return_value = {"version": version}
    with pytest.raises(CLIError) as exc_info:
        CollectionManager(mock_client).delete_vector("Articles", "title_vec")
    assert exc_info.value.code == "UNSUPPORTED_SERVER_VERSION"
    mock_client.collections.get.assert_not_called()


def test_update_collection_from_spec_and_named_vector_flags(mock_client):
    mock_client.get_meta.return_value = {"version": "1.40.7"}
    mock_collections = MagicMock()
    mock_client.collections = mock_collections
    mock_collections.exists.return_value = True

    mock_col = MagicMock()
    mock_vec = fake_named_vector()
    mock_col.config.get.return_value = fake_collection_config(
        vector_config={"title_vec": mock_vec}
    )
    mock_collections.get.return_value = mock_col

    manager = CollectionManager(mock_client)

    # Declarative spec update covering BM25/stopwords, named vector RQ+PathSeer, generative & reranker
    res = manager.update_collection_from_spec(
        "Articles",
        {
            "description": "Evolved",
            "propertyDescriptions": {"title": "Article title"},
            "invertedIndexConfig": {
                "bm25": {"b": 0.7, "k1": 1.3},
                "stopwords": {"preset": "en", "additions": ["the"]},
            },
            "vectorConfig": {
                "title_vec": {
                    "vectorIndexConfig": {
                        "filterStrategy": "pathseer",
                        "rq": {"enabled": True, "bits": 8},
                    }
                }
            },
            "generativeConfig": {"generative-openai": {"model": "gpt-4o"}},
            "rerankerConfig": {"reranker-cohere": {"model": "rerank-v3.5"}},
        },
    )
    assert res["updated"] is True
    update_kwargs = mock_col.config.update.call_args.kwargs
    assert update_kwargs["description"] == "Evolved"
    assert update_kwargs["property_descriptions"] == {"title": "Article title"}
    assert update_kwargs["inverted_index_config"] is not None
    assert update_kwargs["vector_config"].name == "title_vec"
    assert update_kwargs["generative_config"] is not None
    assert update_kwargs["reranker_config"] is not None

    # Flag-based update auto-targets single named vector with RQ + PathSeer
    mock_col.config.update.reset_mock()
    manager.update_collection(
        collection="Articles",
        vector_index="hnsw_rq",
        rq_bits=4,
        filter_strategy="pathseer",
    )
    flag_kwargs = mock_col.config.update.call_args.kwargs
    assert flag_kwargs["vectorizer_config"] is None
    assert flag_kwargs["vector_config"].name == "title_vec"
    assert flag_kwargs["vector_config"].vectorIndexConfig.quantizer.bits == 4
    assert (
        flag_kwargs["vector_config"].vectorIndexConfig.filterStrategy
        == wvc.VectorFilterStrategy.PATHSEER
    )

    # Multiple named vectors without --vector-name raises MISSING_VECTOR_NAME
    mock_col.config.get.return_value.vector_config = {
        "title_vec": mock_vec,
        "body_vec": mock_vec,
    }
    with pytest.raises(CLIError) as multi_exc:
        manager.update_collection(collection="Articles", vector_index="hnsw_pathseer")
    assert multi_exc.value.code == "MISSING_VECTOR_NAME"
    assert multi_exc.value.exit_code == ExitCode.USAGE


def test_declarative_update_builds_inferred_hfresh_and_nested_dynamic_indexes(
    mock_client,
):
    mock_client.collections = MagicMock()
    mock_client.collections.exists.return_value = True
    manager = CollectionManager(mock_client)
    config = mock_client.collections.get.return_value.config
    current = config.get.return_value = fake_collection_config()
    manager.update_collection_from_spec(
        "Articles", {"vectorIndexConfig": {"searchProbe": 13}}
    )
    assert config.update.call_args.kwargs["vectorizer_config"].searchProbe == 13

    current.vector_config = {"body": fake_named_vector("dynamic")}
    manager.update_collection_from_spec(
        "Articles",
        {
            "vectorConfig": {
                "body": {
                    "vectorIndexConfig": {
                        "threshold": 6000,
                        "hnsw": {"ef": 54},
                        "flat": {"vectorCacheMaxObjects": 700},
                    }
                }
            }
        },
    )
    vector = config.update.call_args.kwargs["vector_config"]
    assert vector.name == "body"
    index = vector.vectorIndexConfig
    assert (index.threshold, index.hnsw.ef, index.flat.vectorCacheMaxObjects) == (
        6000,
        54,
        700,
    )


@pytest.mark.parametrize(
    "named,index_type,patch",
    [
        (named, kind, patch)
        for named in (False, True)
        for kind, patch in [("hnsw", {"searchProbe": 64}), ("flat", {"ef": 128})]
    ]
    + [
        (True, "flat", {"filterStrategy": "pathseer"}),
        (False, "flat", {"vectorIndexType": "hnsw", "ef": 64}),
    ],
)
def test_update_rejects_incompatible_live_index(mock_client, named, index_type, patch):
    mock_client.get_meta.return_value = {"version": "1.40.7"}
    config = mock_client.collections.get.return_value.config
    config.get.return_value = fake_collection_config(
        vector_config={"body": fake_named_vector(index_type)} if named else None,
        vector_index_type=index_type,
    )
    spec = {"vectorIndexConfig": patch}
    with pytest.raises(CLIError) as err:
        CollectionManager(mock_client).update_collection_from_spec(
            "Articles", {"vectorConfig": {"body": spec}} if named else spec
        )
    assert err.value.code == "INVALID_UPDATE_SPEC" and err.value.exit_code == 2
    config.update.assert_not_called()


def test_delete_property_index(mock_client):
    mock_collections = MagicMock()
    mock_client.collections = mock_collections
    mock_collections.exists.return_value = True
    mock_col = MagicMock()
    mock_col.config.delete_property_index.return_value = True
    mock_collections.get.return_value = mock_col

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

    mock_collections = MagicMock()
    mock_client.collections = mock_collections
    mock_collections.exists.side_effect = InsufficientPermissionsError(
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


@pytest.fixture
def live_config():
    client = MagicMock()
    client.get_meta.return_value = {"version": "1.36.0"}
    config = client.collections.get.return_value.config
    config.get.return_value = SimpleNamespace(
        replication_config=SimpleNamespace(factor=2),
        multi_tenancy_config=SimpleNamespace(
            enabled=True, auto_tenant_creation=False, auto_tenant_activation=True
        ),
        vector_index_type="hnsw",
        vectorizer=None,
        vector_config={"title_vec": object()},
    )
    return CollectionManager(client), config


def test_description_only_inputs_share_patch_but_not_live_defaults(live_config):
    manager, config = live_config
    patch = update_patch_from_flags(description="new")
    assert patch == {"description": "new"}
    manager.update_collection_from_spec("Books", patch)
    config.update.assert_called_once_with(description="new")
    config.update.reset_mock()
    manager.update_collection("Books", description="new")
    config.update.assert_called_once_with(
        description="new",
        vectorizer_config=None,
        object_ttl_config=None,
        replication_config=wvc.Reconfigure.replication(factor=2),
        multi_tenancy_config=wvc.Reconfigure.multi_tenancy(
            auto_tenant_creation=False, auto_tenant_activation=True
        ),
    )


@pytest.mark.filterwarnings("ignore:Dep030:DeprecationWarning")
def test_explicit_fields_have_equivalent_sdk_models(live_config):
    manager, config = live_config
    manager.update_collection("Books", async_enabled=True, auto_tenant_creation=True)
    flags = config.update.call_args.kwargs
    manager.update_collection_from_spec(
        "Books",
        {
            "replicationConfig": {"asyncEnabled": True, "factor": 2},
            "multiTenancyConfig": {
                "autoTenantCreation": True,
                "autoTenantActivation": True,
            },
        },
    )
    assert config.update.call_args.kwargs == {
        k: v for k, v in flags.items() if v is not None
    }


def test_top_level_vector_only_auto_targets_in_flag_mode(live_config):
    manager, config = live_config
    manager.update_collection("Books", vector_index="hnsw_rq", rq_bits=4)
    named = config.update.call_args.kwargs["vector_config"]
    assert named.name == "title_vec"
    manager.update_collection_from_spec(
        "Books", {"vectorIndexConfig": {"rq": {"bits": 4}}}
    )
    assert config.update.call_args.kwargs == {
        "vectorizer_config": named.vectorIndexConfig
    }


@pytest.mark.filterwarnings("ignore:Dep030:DeprecationWarning")
@pytest.mark.parametrize("version,allowed", [("1.37.9", True), ("1.38.0", False)])
@pytest.mark.parametrize(
    "mode,key,enabled",
    [
        ("create", "asyncEnabled", False),
        ("patch", "asyncEnabled", True),
        ("patch", "async_enabled", False),
        ("flags", "async_enabled", True),
    ],
)
def test_async_replication_version_gate(
    mock_client, version, allowed, mode, key, enabled
):
    manager = CollectionManager(mock_client)
    mock_client.get_meta.return_value = {"version": version, "modules": {}}
    config = mock_client.collections.get.return_value.config
    config.get.return_value = fake_collection_config()
    mock_client.collections.exists.return_value = mode != "create"
    spec = {"description": "other change", "replicationConfig": {key: enabled}}
    with nullcontext() if allowed else pytest.raises(CLIError) as error:
        if mode == "create":
            manager.create_collection({"class": "Books", **spec})
        elif mode == "flags":
            manager.update_collection(
                "Books", async_enabled=enabled, description="other change"
            )
        else:
            manager.update_collection_from_spec("Books", spec)
    if not allowed:
        assert (
            error is not None and error.value.code == "UNSUPPORTED_REPLICATION_SETTING"
        )
        config.update.assert_not_called()
        mock_client.collections.create_from_dict.assert_not_called()
    elif mode == "create":
        mock_client.collections.create_from_dict.assert_called_once_with(
            {"class": "Books", **spec}
        )
    else:
        args = config.update.call_args.kwargs
        assert (
            args["replication_config"].asyncEnabled is enabled
            and args["description"] == "other change"
        )


# CLI wiring and stream contracts.
@pytest.mark.parametrize("action,flags", [("create", ["--dry-run"]), ("update", [])])
def test_async_replication_cli_rejection(action, flags, invoke_json, mock_target):
    mock_target.client.get_meta.return_value = {"version": "1.38.0", "modules": {}}
    _, payload = invoke_json(
        [
            "collection",
            action,
            "Books",
            "--from-json",
            '{"replicationConfig":{"asyncEnabled":false}}',
            *flags,
        ],
        expect_exit=2,
    )
    assert payload["error"]["code"] == "UNSUPPORTED_REPLICATION_SETTING"
    mock_target.client.collections.create_from_dict.assert_not_called()
    mock_target.client.collections.get.return_value.config.update.assert_not_called()


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_collection_get_emits_native_schema(mock_target, invoke_cli, mode):
    native = {
        "class": "Articles",
        "vectorIndexConfig": {"distance": "dot"},
        "invertedIndexConfig": {"tokenizerUserDict": {"dict": "sample"}},
    }
    response = mock_target.client._connection.get.return_value
    response.status_code = 200
    response.json.return_value = native
    result = invoke_cli([mode, "collection", "get", "Articles"])
    assert result.exit_code == 0
    rendered = json.loads(result.stdout)
    assert (rendered["data"] if mode == "--json" else rendered) == native


def test_collection_create_from_json_and_envelope(mock_target, invoke_cli):
    mock_client = mock_target.client
    mock_client.collections.exists.return_value = False
    mock_client.get_meta.return_value = {"version": "1.37.1", "modules": {}}

    schema = {"class": "Articles", "vectorizer": "none"}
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


def test_collection_create_from_file_and_stdin_with_name_override(
    mock_target, invoke_cli, tmp_path
):
    schema_file = tmp_path / "schema.json"
    schema_file.write_text(
        json.dumps({"class": "Original", "vectorizer": "none"}), encoding="utf-8"
    )
    mock_client = mock_target.client
    mock_client.collections.exists.return_value = False
    mock_client.get_meta.return_value = {"version": "1.37.1", "modules": {}}

    res_file = invoke_cli(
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
    mock_client.collections.exists.return_value = False
    mock_client.get_meta.return_value = {
        "version": "1.37.1",
        "modules": {"text2vec-weaviate": {}},
    }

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

    # The live preview rejects modules missing from this cluster.
    live = invoke_cli(
        [
            "collection",
            "create",
            "--from-json",
            '{"class": "Articles", "vectorizer": "text2vec-transformers"}',
            "--dry-run",
        ],
    )
    assert live.exit_code == 2
    payload = parse_envelope(live)
    assert payload["error"]["code"] == "INVALID_COLLECTION_SPEC"
    assert payload["error"]["issues"][0]["code"] == "MODULE_NOT_ENABLED"
    assert "text2vec-weaviate" in payload["error"]["issues"][0]["hint"]
    mock_client.collections.create_from_dict.assert_not_called()


@pytest.mark.parametrize(
    "args,code",
    [
        ([], "MISSING_SCHEMA_INPUT"),
        (["--from-json", '{"name":"Articles"}'], "INVALID_COLLECTION_SPEC"),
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
    assert 'Use "class" instead of "name"' in result.stderr


def test_collection_delete_requires_confirmation(mock_target, invoke_cli):
    mock_client = mock_target.client
    mock_client._connection.get.return_value.json.return_value = {"class": "A"}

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
        ("collection create SupportDocs --template", "SupportDocs"),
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


@pytest.mark.parametrize(
    "args,expected",
    [
        (
            "add-property Articles --name tags --data-type text[] --description 'Topic tags'",
            {"property": "tags", "kind": "property", "added": True},
        ),
        (
            "add-property Articles --name related --data-type Author --data-type Publisher",
            {"kind": "reference"},
        ),
        (
            "add-vector Articles title_vec --vectorizer text2vec-transformers --source-property title --quantizer rq --rq-bits 8",
            {"added": ["title_vec"]},
        ),
        (
            "delete-vector Articles title_vec --yes",
            {"vector": "title_vec", "async": True},
        ),
        (
            "delete-property-index Articles title --index-type range-filters --yes",
            {"index_type": "rangeFilters"},
        ),
        (
            [
                "update",
                "Articles",
                "--from-json",
                '{"invertedIndexConfig":{"bm25":{"b":0.7}},"propertyDescriptions":{"title":"Doc title"}}',
                "--dry-run",
            ],
            {"dry_run": True},
        ),
        (
            [
                "update",
                "Articles",
                "--from-json",
                '{"description":"Updated","generativeConfig":{"generative-openai":{"model":"gpt-4o"}}}',
            ],
            {"updated_fields": ["description", "generativeConfig"]},
        ),
    ],
)
def test_schema_evolution_cli(args, expected, invoke_json, mock_target):
    client = mock_target.client
    client.get_meta.return_value = {
        "version": "1.41.0",
        "modules": {"text2vec-transformers": {}, "generative-openai": {}},
    }
    config = client.collections.get.return_value.config
    config.get.return_value = fake_collection_config(
        vector_config={}, vector_index_type="hnsw"
    )
    config.delete_property_index.return_value = True
    _, payload = invoke_json(
        ["collection", *(shlex.split(args) if isinstance(args, str) else args)]
    )
    assert {key: payload["data"][key] for key in expected} == expected
    if payload["metadata"]["command"] == "collection delete-vector":
        config.delete_vector_index.assert_called_once_with("title_vec")


@pytest.mark.parametrize("action", ["create", "update"])
def test_validation_does_not_guess_replication_compatibility(
    mock_target, invoke_cli, action
):
    spec = {"replicationConfig": {"asyncEnabled": False}}
    result = invoke_cli(
        [
            "collection",
            action,
            "Books",
            "--from-json",
            json.dumps(spec),
            "--validate",
        ],
    )
    assert result.stderr == ""
    assert result.exit_code == 0, result.stdout
    assert parse_envelope(result)["data"]["valid"] is True
    mock_target.config.get_client.assert_not_called()


@pytest.mark.parametrize("version", ["1.37.2", "1.37.3"])
@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_removed_async_replication_key_warning(mock_target, invoke_cli, version, mode):
    client = mock_target.client
    client.get_meta.return_value = {"version": version}
    current = client.collections.get.return_value.config.get.return_value
    current.replication_config.factor = 1
    current.multi_tenancy_config.enabled = False
    with pytest.warns(DeprecationWarning, match="Dep029"):
        result = invoke_cli(
            [
                mode,
                "collection",
                "update",
                "Books",
                "--async-replication-config",
                "max_workers=10",
            ],
        )

    assert result.exit_code == 0, result.exception
    warning = "max_workers removed from the Weaviate server schema in v1.37.3. This server will ignore these settings."
    assert result.stderr == (f"Warning: {warning}\n" if version == "1.37.3" else "")
    if mode == "--json":
        envelope = parse_envelope(result)
        assert envelope["data"]["updated"] is True
        if version == "1.37.3":
            assert envelope["metadata"]["warnings"] == [warning]
        else:
            assert "warnings" not in envelope["metadata"]
    else:
        assert warning not in result.stdout


@pytest.mark.parametrize(
    "options,outcome",
    [
        (["--object-ttl-time", "3600"], "reject"),
        (["--object-ttl-time", "3600", "--yes"], "apply"),
        (
            [
                "--from-json",
                '{"objectTtlConfig":{"deleteOn":"_creationTimeUnix","defaultTtl":3600}}',
            ],
            "reject",
        ),
        (["--from-file", "-", "--yes"], "apply"),
        (["--from-file", "-", "--dry-run"], "dry-run"),
        (["--object-ttl-type", "disable"], "apply"),
        (["--from-json", '{"objectTtlConfig":{"enabled":false}}'], "apply"),
    ],
)
def test_ttl_confirmation_before_mutation(invoke_cli, mock_target, options, outcome):
    config = mock_target.factory
    client = config.return_value.get_client
    collection = client.return_value.collections.get.return_value
    collection.config.get.return_value.replication_config.factor = 1
    collection.config.get.return_value.multi_tenancy_config.enabled = False
    result = invoke_cli(
        ["collection", "update", "Books", *options],
        input='{"objectTtlConfig":{"deleteOn":"_creationTimeUnix","defaultTtl":3600}}',
    )
    if outcome == "dry-run":
        assert result.exit_code == 0, result.stdout
        assert parse_envelope(result)["data"]["dry_run"]
        collection.config.get.assert_called_once()
        collection.config.update.assert_not_called()
    elif outcome == "apply":
        assert result.exit_code == 0, result.stdout
        collection.config.update.assert_called_once()
    else:
        assert result.exit_code == 2, result.stdout
        assert parse_envelope(result)["error"]["code"] == "CONFIRMATION_REQUIRED"
        client.assert_not_called()


@pytest.mark.parametrize(
    "options", ["", "--vector-index hnsw_pq"], ids=["no-options", "pq"]
)
def test_collection_update_preserves_unspecified_settings(
    invoke_json, mock_target, options
):
    client = mock_target.client
    config = client.collections.get.return_value.config
    current = config.get.return_value = fake_collection_config(factor=2)
    current.multi_tenancy_config.enabled = True
    current.multi_tenancy_config.auto_tenant_creation = True
    current.multi_tenancy_config.auto_tenant_activation = False

    invoke_json(f"collection update Books {options}")

    config.update.assert_called_once()
    kwargs = config.update.call_args.kwargs
    assert kwargs["replication_config"].model_dump(exclude_none=True) == {"factor": 2}
    assert kwargs["multi_tenancy_config"].model_dump(exclude_none=True) == {
        "autoTenantCreation": True,
        "autoTenantActivation": False,
    }
    assert kwargs["description"] is None and kwargs["object_ttl_config"] is None
    if options:
        assert kwargs["vectorizer_config"].quantizer.trainingLimit == 10000
    else:
        assert kwargs["vectorizer_config"] is None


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
def test_add_vector_rejects_hfresh_rq8_before_connecting(
    mock_target, invoke_cli, definition, mode
):
    result = invoke_cli(
        ["collection", "add-vector", "Books", "index", *definition, *mode]
    )
    assert result.exit_code == 2, result.stdout
    issue = parse_envelope(result)["error"]["issues"][0]
    assert issue["path"] == "vectorConfig.index.vectorIndexConfig.rq.bits"
    assert issue["hint"] == "HFresh requires 1-bit RQ."
    mock_target.config.get_client.assert_not_called()


@pytest.mark.parametrize(
    "exists,options,expected",
    [
        (False, [], "create"),
        (True, ["--if-not-exists"], "skip"),
        (True, [], "COLLECTION_EXISTS"),
    ],
)
def test_create_preview(reads, invoke_preview, exists, options, expected):
    reads.client.collections.exists.return_value = exists
    conflict = expected == "COLLECTION_EXISTS"
    result = invoke_preview(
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
def test_missing_target_is_not_a_successful_preview(reads, invoke_preview, command):
    reads.client.collections.exists.return_value = False
    reads.client._connection.get.return_value = httpx.Response(404)
    assert invoke_preview(*command, exit_code=4)["code"] == "COLLECTION_NOT_FOUND"
    reads.config_get.assert_not_called()


def test_flag_preview_resolves_named_vector_and_quantizer(reads, invoke_preview):
    reads.schema.vector_config = {"body": object()}
    data = invoke_preview(
        "collection", "update", "Books", "--vector-index", "hnsw_rq", "--rq-bits", "4"
    )
    vector = data["settings"]["vector_config"]
    assert vector["name"] == "body"
    assert vector["vectorIndexConfig"]["rq"]["bits"] == 4
    reads.config_get.assert_called_once()


def test_update_patch_previews_module_name_and_settings(reads, invoke_preview):
    reads.client.get_meta.return_value = {"modules": {"generative-openai": {}}}
    data = invoke_preview(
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


def test_update_patch_checks_live_module_compatibility(reads, invoke_preview):
    error = invoke_preview(
        "collection",
        "update",
        "Books",
        "--from-json",
        '{"generativeConfig":{"generative-openai":{}}}',
        exit_code=2,
    )
    assert error["issues"][0]["code"] == "MODULE_NOT_ENABLED"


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
    reads.client.collections.exists.side_effect = InsufficientPermissionsError(
        httpx.Response(403, json={"error": [{"message": "forbidden"}]})
    )
    data = invoke_preview(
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
    reads, invoke_preview, exists, options, expected
):
    reads.schema.references = [SimpleNamespace(name="author")] if exists else []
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
        assert result["kind"] == "reference"
    reads.config_get.assert_called_once()


@pytest.mark.parametrize("mode", ["--validate", "--dry-run"])
@pytest.mark.parametrize("encoder", [{"type": "bogus"}, {"distribution": "bogus"}])
def test_vector_preview_rejects_invalid_sdk_definition_before_connecting(
    mock_target, invoke_cli, mode, encoder
):
    definitions = {
        "body": {"vectorizer": {"none": {}}},
        "title": {
            "vectorizer": {"none": {}},
            "vectorIndexConfig": {"pq": {"encoder": encoder}},
        },
    }
    config = mock_target.factory
    mock_target.factory.side_effect = AssertionError("unexpected target")
    result = invoke_cli(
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
    error = parse_envelope(result)["error"]
    assert error["code"] == "INVALID_VECTOR_SPEC"
    assert "title" in error["message"] and "bogus" in error["message"]
    config.assert_not_called()


def test_vector_preview_partitions_requested_names(reads, invoke_preview):
    reads.schema.vector_config = {"title": object()}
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
    reads.config_get.assert_called_once()
