"""Flag compatibility must not populate fields in declarative JSON patches."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import weaviate.classes.config as wvc

from weaviate_cli.managers.collection_manager import CollectionManager
from weaviate_cli.specs.collection.from_flags import update_patch_from_flags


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
