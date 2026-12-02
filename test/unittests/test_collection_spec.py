"""Pure unit tests for weaviate_cli.specs.collection (no I/O, no mocks)."""

import copy
import json

import pytest

from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.object_ttl import ttl_patch_from_flags
from weaviate_cli.specs.async_replication import parse_async_replication_config
from weaviate_cli.specs.collection import (
    extract_referenced_modules,
    get_collection_template,
    is_cross_reference_data_type,
    parse_collection_json,
    validate_collection_spec,
    validate_collection_update_spec,
    validate_property_spec,
    validate_vector_add_spec,
)


def test_template_is_valid():
    template = get_collection_template()
    parsed = parse_collection_json(json.dumps(template))
    assert parsed == template
    prepared, issues = validate_collection_spec(parsed)
    assert issues == []
    assert prepared["class"] == "Articles"
    assert "vectorizer" not in prepared
    assert prepared["vectorConfig"] == {"default": {"vectorizer": {"none": {}}}}
    assert extract_referenced_modules(prepared) == []


def test_parse_collection_json_invalid_syntax():
    with pytest.raises(CLIError) as exc_info:
        parse_collection_json('{"class": "Articles",}', source="schema.json")
    err = exc_info.value
    assert err.code == "INVALID_JSON"
    assert err.exit_code == ExitCode.USAGE
    assert "line 1" in err.message
    assert err.hint and "--template" in err.hint


def test_parse_collection_json_non_object():
    with pytest.raises(CLIError) as exc_info:
        parse_collection_json('["Articles"]', source="schema.json")
    assert exc_info.value.code == "INVALID_COLLECTION_SPEC"
    assert exc_info.value.exit_code == ExitCode.USAGE


def test_validate_rejects_top_level_name_strictly():
    _, issues = validate_collection_spec({"name": "Articles", "vectorizer": "none"})
    assert len(issues) == 1
    assert issues[0].path == "name"
    assert issues[0].code == "INVALID_FIELD"
    assert issues[0].hint and '"class"' in issues[0].hint


def test_validate_detects_piped_cli_envelope():
    envelope = {
        "data": {"class": "Articles", "vectorizer": "none"},
        "error": None,
        "metadata": {"command": "collection get", "exit_code": 0},
    }
    _, issues = validate_collection_spec(envelope)
    assert len(issues) == 1
    assert issues[0].code == "UNEXPECTED_ENVELOPE"
    assert issues[0].hint and ".data" in issues[0].hint


def test_validate_class_name_rules():
    _, missing_issues = validate_collection_spec({"vectorizer": "none"})
    assert any(i.path == "class" and i.code == "MISSING_FIELD" for i in missing_issues)

    _, lower_issues = validate_collection_spec({"class": "supportDocs"})
    assert len(lower_issues) == 1
    assert lower_issues[0].code == "INVALID_NAME"
    assert lower_issues[0].hint and "SupportDocs" in lower_issues[0].hint

    _, bad_chars = validate_collection_spec({"class": "Support-Docs"})
    assert len(bad_chars) == 1
    assert bad_chars[0].code == "INVALID_NAME"


def test_validate_name_override_does_not_mutate_input():
    original = {"class": "Original", "vectorizer": "none"}
    snapshot = copy.deepcopy(original)
    prepared, issues = validate_collection_spec(original, name_override="Renamed")
    assert issues == []
    assert prepared["class"] == "Renamed"
    assert original == snapshot


def test_validate_unknown_top_level_field_suggests_match():
    _, issues = validate_collection_spec(
        {"class": "Articles", "multitenancyConfig": {"enabled": True}}
    )
    assert len(issues) == 1
    assert issues[0].path == "multitenancyConfig"
    assert issues[0].code == "UNKNOWN_FIELD"
    assert issues[0].hint and "multiTenancyConfig" in issues[0].hint


def test_validate_property_footguns():
    spec = {
        "class": "Articles",
        "properties": [
            {"name": "title", "dataType": "text"},
            {"name": "summary", "type": "text"},
            {"name": "count", "dataType": ["integer"]},
            {"name": "flag", "dataType": ["bool"]},
            {"name": "title", "dataType": ["text"]},
            {"name": "bad_tok", "dataType": ["text"], "tokenization": "bogus"},
        ],
    }
    _, issues = validate_collection_spec(spec)
    by_path = {(i.path, i.code): i for i in issues}

    assert ("properties[0].dataType", "INVALID_TYPE") in by_path
    assert '["text"]' in (
        by_path[("properties[0].dataType", "INVALID_TYPE")].hint or ""
    )

    assert ("properties[1].type", "INVALID_FIELD") in by_path
    assert ("properties[2].dataType[0]", "INVALID_VALUE") in by_path
    assert '"int"' in (
        by_path[("properties[2].dataType[0]", "INVALID_VALUE")].hint or ""
    )

    assert ("properties[3].dataType[0]", "INVALID_VALUE") in by_path
    assert '"boolean"' in (
        by_path[("properties[3].dataType[0]", "INVALID_VALUE")].hint or ""
    )

    assert ("properties[4].name", "DUPLICATE_PROPERTY") in by_path
    assert ("properties[5].tokenization", "INVALID_VALUE") in by_path


def test_validate_cross_reference_and_nested_properties():
    spec = {
        "class": "Articles",
        "properties": [
            {"name": "hasAuthor", "dataType": ["Author"]},
            {
                "name": "meta",
                "dataType": ["object"],
                "nestedProperties": [
                    {"name": "source", "dataType": ["text"]},
                    {"name": "score", "dataType": "number"},
                ],
            },
        ],
    }
    _, issues = validate_collection_spec(spec)
    assert len(issues) == 1
    assert issues[0].path == "properties[1].nestedProperties[1].dataType"


@pytest.mark.parametrize(
    "fields,path,code",
    [
        *[
            (
                {**legacy, "vectorConfig": {"default": {"vectorizer": {"none": {}}}}},
                "vectorConfig",
                "CONFLICTING_FIELDS",
            )
            for legacy in (
                {"vectorizer": "none"},
                {"vectorizer": "text2vec-weaviate"},
                {"vectorIndexType": "hnsw"},
            )
        ],
        *[
            (
                {
                    "vectorConfig": {
                        "default": {
                            "vectorizer": "text2vec-weaviate",
                            "vectorIndexType": "unknown_index",
                        }
                    }
                },
                f"vectorConfig.default.{field}",
                code,
            )
            for field, code in [
                ("vectorizer", "INVALID_TYPE"),
                ("vectorIndexType", "INVALID_VALUE"),
            ]
        ],
    ],
)
def test_vector_config_schema_diagnostics(fields, path, code):
    _, issues = validate_collection_spec({"class": "Articles", **fields})
    assert (path, code) in [(i.path, i.code) for i in issues]


def test_validate_multitenancy_sharding_and_replication():
    spec = {
        "class": "Articles",
        "multiTenancyConfig": {"enabled": True},
        "shardingConfig": {"desiredCount": 2},
        "replicationConfig": {"factor": 0, "deletionStrategy": "invalid"},
    }
    _, issues = validate_collection_spec(spec)
    paths = {i.path for i in issues}
    assert "shardingConfig" in paths
    assert "replicationConfig.factor" in paths
    assert "replicationConfig.deletionStrategy" in paths


def test_validate_cluster_available_modules():
    spec = {
        "class": "Articles",
        "vectorConfig": {
            "default": {
                "vectorizer": {"text2vec-transformers": {}},
                "vectorIndexType": "hnsw",
            }
        },
    }
    assert extract_referenced_modules(spec) == [
        (
            "vectorConfig.default.vectorizer.text2vec-transformers",
            "text2vec-transformers",
        )
    ]
    _, issues = validate_collection_spec(
        spec, available_modules=["text2vec-weaviate", "generative-openai"]
    )
    assert len(issues) == 1
    assert issues[0].code == "MODULE_NOT_ENABLED"
    assert "text2vec-weaviate" in (issues[0].hint or "")

    _, ok_issues = validate_collection_spec(
        {"class": "Articles", "vectorizer": "none"},
        available_modules=["text2vec-weaviate"],
    )
    assert ok_issues == []


def test_validate_surfaces_all_common_draft_errors_in_one_round():
    draft = {
        "name": "axEvalNotes",
        "properties": [
            {"name": "body", "type": "string", "tokenization": "bogus"},
            {"name": "score", "dataType": "number"},
        ],
        "vectorizer": "none",
        "vectorConfig": {"default": {"vectorizer": {"none": {}}}},
    }
    _, issues = validate_collection_spec(draft)
    by_path = {i.path: i for i in issues}

    assert set(by_path.keys()) == {
        "name",
        "properties[0].type",
        "properties[0].tokenization",
        "properties[1].dataType",
        "vectorConfig",
    }
    assert "AxEvalNotes" in (by_path["name"].hint or "")
    assert '["text"]' in (by_path["properties[0].type"].hint or "")
    assert '["number"]' in (by_path["properties[1].dataType"].hint or "")
    assert by_path["vectorConfig"].code == "CONFLICTING_FIELDS"


def test_validate_property_spec_primitive_nested_and_cross_ref():
    ok_prop, issues = validate_property_spec(
        {
            "name": "tags",
            "dataType": ["text[]"],
            "tokenization": "word",
            "indexFilterable": True,
        }
    )
    assert issues == []
    assert not is_cross_reference_data_type(ok_prop["dataType"])

    ref_prop, ref_issues = validate_property_spec(
        {"name": "related", "dataType": ["Author", "Publisher"]}
    )
    assert ref_issues == []
    assert is_cross_reference_data_type(ref_prop["dataType"])

    _, mixed_issues = validate_property_spec(
        {"name": "bad", "dataType": ["text", "Author"]}
    )
    assert any(i.code == "CONFLICTING_FIELDS" for i in mixed_issues)

    _, alias_issues = validate_property_spec({"name": "bad", "type": "string"})
    assert any(i.path == "property[0].type" for i in alias_issues)


def test_validate_vector_add_spec_map_single_and_modules():
    prepared, issues = validate_vector_add_spec(
        {
            "vectorizer": {"text2vec-transformers": {"properties": ["title"]}},
            "vectorIndexType": "hnsw",
            "vectorIndexConfig": {
                "distance": "cosine",
                "filterStrategy": "pathseer",
                "rq": {"enabled": True, "bits": 8},
            },
        },
        vector_name="title_vec",
        available_modules=["text2vec-transformers"],
    )
    assert issues == []
    assert "title_vec" in prepared

    # Unwrap {"vectorConfig": {...}} cleanly
    unwrapped, unwrap_issues = validate_vector_add_spec(
        {"vectorConfig": {"v1": {"vectorizer": {"none": {}}}}}
    )
    assert unwrap_issues == []
    assert list(unwrapped.keys()) == ["v1"]

    # Rejects disabled module and invalid RQ bits / filterStrategy
    _, bad_issues = validate_vector_add_spec(
        {
            "bad_vec": {
                "vectorizer": {"text2vec-openai": {}},
                "vectorIndexConfig": {
                    "filterStrategy": "unknown",
                    "rq": {"bits": 3},
                },
            }
        },
        available_modules=["text2vec-transformers"],
    )
    codes = {i.code for i in bad_issues}
    assert "MODULE_NOT_ENABLED" in codes
    assert "INVALID_VALUE" in codes


def test_validate_collection_update_spec_mutable_immutable_and_typos():
    ok_patch, issues = validate_collection_update_spec(
        {
            "description": "Updated",
            "propertyDescriptions": {"title": "Doc title"},
            "invertedIndexConfig": {
                "bm25": {"b": 0.7, "k1": 1.3},
                "stopwords": {"preset": "en", "additions": ["foo"]},
                "stopwordPresets": {"custom": ["bar"]},
            },
            "vectorConfig": {
                "title_vec": {
                    "vectorIndexType": "hnsw",
                    "vectorIndexConfig": {
                        "filterStrategy": "pathseer",
                        "rq": {"enabled": True, "bits": 4},
                    },
                }
            },
            "generativeConfig": {"generative-openai": {"model": "gpt-4o"}},
            "rerankerConfig": {"reranker-cohere": {"model": "rerank-v3.5"}},
        },
        available_modules=["generative-openai", "reranker-cohere"],
    )
    assert issues == []
    assert ok_patch["description"] == "Updated"

    _, bad_issues = validate_collection_update_spec(
        {
            "properties": [{"name": "x", "dataType": ["text"]}],
            "descripton": "typo",
            "multiTenancyConfig": {"enabled": True},
            "generativeConfig": {"generative-anthropic": {}},
        },
        available_modules=["generative-openai"],
    )
    by_path = {i.path: i for i in bad_issues}
    assert by_path["properties"].code == "IMMUTABLE_FIELD"
    assert "add-property" in (by_path["properties"].hint or "")
    assert by_path["descripton"].code == "UNKNOWN_FIELD"
    assert "description" in (by_path["descripton"].hint or "")
    assert by_path["multiTenancyConfig.enabled"].code == "IMMUTABLE_FIELD"
    assert by_path["generativeConfig.generative-anthropic"].code == "MODULE_NOT_ENABLED"


def test_validate_collection_update_spec_rejects_immutable_and_unknown_nested_fields():
    _, issues = validate_collection_update_spec(
        {
            "vectorIndexConfig": {
                "distance": "dot",
                "maxConnections": 32,
                "efConstruction": 128,
                "filterStratgy": "pathseer",
            },
            "vectorConfig": {
                "title_vec": {
                    "vectorizer": {"none": {}},
                    "vectorIndexConfig": {
                        "rq": {"enabled": True, "cache": True},
                        "bq": {"enabled": True},
                    },
                }
            },
            "invertedIndexConfig": {
                "indexTimestamps": True,
                "bm25": {"b": 0.7, "unknownKey": 1},
            },
            "replicationConfig": {
                "asyncConfig": {"not_a_real_key": 5},
            },
            "multiTenancyConfig": {
                "autoTenantCreaton": True,
            },
        }
    )
    by_path = {(i.path, i.code): i for i in issues}
    assert ("vectorIndexConfig.distance", "IMMUTABLE_FIELD") in by_path
    assert ("vectorIndexConfig.maxConnections", "IMMUTABLE_FIELD") in by_path
    assert ("vectorIndexConfig.efConstruction", "IMMUTABLE_FIELD") in by_path
    assert ("vectorIndexConfig.filterStratgy", "UNKNOWN_FIELD") in by_path
    assert "filterStrategy" in (
        by_path[("vectorIndexConfig.filterStratgy", "UNKNOWN_FIELD")].hint or ""
    )
    assert ("vectorConfig.title_vec.vectorizer", "IMMUTABLE_FIELD") in by_path
    assert (
        "vectorConfig.title_vec.vectorIndexConfig",
        "CONFLICTING_FIELDS",
    ) in by_path
    assert (
        "vectorConfig.title_vec.vectorIndexConfig.rq.cache",
        "IMMUTABLE_FIELD",
    ) in by_path
    assert ("invertedIndexConfig.indexTimestamps", "IMMUTABLE_FIELD") in by_path
    assert ("invertedIndexConfig.bm25.unknownKey", "UNKNOWN_FIELD") in by_path
    assert (
        "replicationConfig.asyncConfig.not_a_real_key",
        "UNKNOWN_FIELD",
    ) in by_path
    assert ("multiTenancyConfig.autoTenantCreaton", "UNKNOWN_FIELD") in by_path
    assert "autoTenantCreation" in (
        by_path[("multiTenancyConfig.autoTenantCreaton", "UNKNOWN_FIELD")].hint or ""
    )


@pytest.mark.parametrize(
    ("ttl", "expected_clocks"),
    [
        ({}, ("_creationTimeUnix",)),
        ({"enabled": True}, ("_creationTimeUnix", "_lastUpdateTimeUnix")),
        ({"deleteOn": ""}, ("_creationTimeUnix", "_lastUpdateTimeUnix")),
    ],
)
def test_object_ttl_diagnostics_name_server_clocks(ttl, expected_clocks):
    _, [issue] = validate_collection_update_spec({"objectTtlConfig": ttl})
    guidance = f"{issue.message} {issue.hint or ''}"
    for clock in expected_clocks:
        assert clock in guidance
    for property_name in ("creationTime", "updateTime"):
        assert f"'{property_name}'" not in guidance
        assert f'"{property_name}"' not in guidance


def test_validate_collection_update_spec_object_ttl_required_and_valid_cases():
    # Missing deleteOn when enabled=true must fail offline (including --dry-run)
    _, missing_issues = validate_collection_update_spec(
        {"objectTtlConfig": {"enabled": True}}
    )
    assert any(
        i.path == "objectTtlConfig.deleteOn" and i.code == "MISSING_FIELD"
        for i in missing_issues
    )

    # Disabling TTL cannot be combined with deleteOn/defaultTtl
    _, conflict_issues = validate_collection_update_spec(
        {"objectTtlConfig": {"enabled": False, "deleteOn": "creationTime"}}
    )
    assert any(
        i.path == "objectTtlConfig" and i.code == "CONFLICTING_FIELDS"
        for i in conflict_issues
    )

    # Valid disable and valid enabled patches pass
    _, ok_disable = validate_collection_update_spec(
        {"objectTtlConfig": {"enabled": False}}
    )
    assert ok_disable == []

    _, ok_enable = validate_collection_update_spec(
        {
            "objectTtlConfig": {
                "enabled": True,
                "deleteOn": "creationTime",
                "defaultTtl": 3600,
                "filterExpiredObjects": True,
            }
        }
    )
    assert ok_enable == []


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


_ALL_KEYS = {
    "max_workers": 1,
    "hashtree_height": 2,
    "frequency": 3,
    "frequency_while_propagating": 4,
    "alive_nodes_checking_frequency": 5,
    "logging_frequency": 6,
    "diff_batch_size": 7,
    "diff_per_node_timeout": 8,
    "pre_propagation_timeout": 9,
    "propagation_timeout": 10,
    "propagation_limit": 11,
    "propagation_delay": 12,
    "propagation_concurrency": 13,
    "propagation_batch_size": 14,
}


@pytest.mark.parametrize(
    "values,expected",
    [
        (None, None),
        ((), None),
        *(([reset], {}) for reset in ("reset", "Reset", "RESET", " reset ")),
        (
            ("max_workers=10", "frequency=60", "propagation_concurrency=4"),
            {"max_workers": 10, "frequency": 60, "propagation_concurrency": 4},
        ),
        (tuple(f"{k}={v}" for k, v in _ALL_KEYS.items()), _ALL_KEYS),
    ],
)
def test_parse_async_replication_config_valid(values, expected):
    assert parse_async_replication_config(values) == expected


@pytest.mark.parametrize(
    "values,token",
    [
        (("invalid_key=10",), "Unknown"),
        (("max_workers=abc",), "integer"),
        (("max_workers",), "key=value"),
        (("reset", "max_workers=10"), "key=value"),
    ],
)
def test_parse_async_replication_config_invalid(values, token):
    with pytest.raises(ValueError, match=token):
        parse_async_replication_config(values)
