import pytest

from weaviate_cli.errors import CLIError
from weaviate_cli.managers.object_ttl import ttl_patch_from_flags
from weaviate_cli.specs.collection import validate_collection_update_spec


@pytest.mark.parametrize(
    "section,camel,snake,value",
    [
        ("objectTtlConfig", "defaultTtl", "default_ttl", 10),
        ("multiTenancyConfig", "autoTenantCreation", "auto_tenant_creation", False),
        ("replicationConfig", "asyncEnabled", "async_enabled", True),
        (
            "invertedIndexConfig",
            "cleanupIntervalSeconds",
            "cleanup_interval_seconds",
            60,
        ),
        ("vectorIndexConfig", "searchProbe", "search_probe", 4),
    ],
)
def test_duplicate_alias_is_not_resolved_by_dict_order(section, camel, snake, value):
    spec = {section: {snake: value, camel: value}}
    _, issues = validate_collection_update_spec(spec)
    assert (f"{section}.{camel}", "CONFLICTING_KEYS") in [
        (i.path, i.code) for i in issues
    ]


def test_normalize_only_cli_owned_keys():
    patch = {
        "vectorConfig": {"title_vec": {"rq": {"rescore_limit": 4}}},
        "generativeConfig": {"text_model": {"default_ttl": 2, "defaultTtl": 7}},
        "propertyDescriptions": {"title_vec": "Title"},
    }
    prepared, issues = validate_collection_update_spec(patch)
    assert not issues
    assert prepared["vectorConfig"] == {"title_vec": {"rq": {"rescoreLimit": 4}}}
    assert prepared["generativeConfig"] == patch["generativeConfig"]
    assert prepared["propertyDescriptions"] == patch["propertyDescriptions"]
    assert "rescore_limit" in patch["vectorConfig"]["title_vec"]["rq"]


def test_ttl_usage_error_names_existing_flags():
    with pytest.raises(CLIError) as exc:
        ttl_patch_from_flags(
            "property", seconds=10, property_name=None, filter_expired=None
        )
    assert "--object-ttl-property-name" in str(exc.value)
    assert "--object-ttl-type" in str(exc.value)
