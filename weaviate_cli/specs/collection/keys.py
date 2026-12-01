"""Canonicalize CLI-owned fields on a validator's private copy of a schema or patch."""

from typing import Any

from weaviate_cli.errors import ValidationIssue


def _aliases(*names: str) -> dict[str, str]:
    return {
        name: name.split("_")[0]
        + "".join(word.capitalize() for word in name.split("_")[1:])
        for name in names
    }


_SECTION_ALIASES = {
    "invertedIndexConfig": _aliases("cleanup_interval_seconds", "stopword_presets"),
    "replicationConfig": _aliases("async_enabled", "async_config", "deletion_strategy"),
    "multiTenancyConfig": _aliases("auto_tenant_creation", "auto_tenant_activation"),
    "objectTtlConfig": _aliases("default_ttl", "delete_on", "filter_expired_objects"),
}
_INDEX = _aliases(
    "filter_strategy",
    "vector_cache_max_objects",
    "dynamic_ef_factor",
    "dynamic_ef_min",
    "dynamic_ef_max",
    "ef_construction",
    "flat_search_cutoff",
    "max_connections",
    "max_posting_size_kb",
    "search_probe",
    "cleanup_interval_seconds",
    "vector_index_type",
)
_QUANTIZER = _aliases("training_limit", "rescore_limit", "bit_compression")
_ANALYZER = _aliases("ascii_fold", "ascii_fold_ignore", "stopword_preset")


def normalize_keys_to_camel(
    mapping: dict[str, Any],
    alias_map: dict[str, str],
    path: str,
    issues: list[ValidationIssue],
) -> None:
    """Rename only registered aliases; report both spellings even when their values agree."""
    for snake, camel in alias_map.items():
        if snake not in mapping:
            continue
        if camel in mapping:
            issues.append(
                ValidationIssue(
                    path=f"{path}.{camel}",
                    code="CONFLICTING_KEYS",
                    message=f"Specify only one of '{camel}' and '{snake}'.",
                )
            )
        else:
            mapping[camel] = mapping[snake]
        del mapping[snake]


def _normalize_index(index: Any, path: str, issues: list[ValidationIssue]) -> None:
    if not isinstance(index, dict):
        return
    normalize_keys_to_camel(index, _INDEX, path, issues)
    for quantizer in ("rq", "sq", "bq", "pq"):
        settings = index.get(quantizer)
        if isinstance(settings, dict):
            normalize_keys_to_camel(settings, _QUANTIZER, f"{path}.{quantizer}", issues)
    for nested in ("hnsw", "flat"):
        if nested in index:
            _normalize_index(index[nested], f"{path}.{nested}", issues)


def normalize_vector_keys(
    vector: dict[str, Any], path: str, issues: list[ValidationIssue]
) -> None:
    normalize_keys_to_camel(
        vector,
        {
            "vector_index_type": "vectorIndexType",
            "vector_index_config": "vectorIndexConfig",
        },
        path,
        issues,
    )
    if "vectorIndexConfig" in vector:
        _normalize_index(
            vector["vectorIndexConfig"], f"{path}.vectorIndexConfig", issues
        )
    else:
        _normalize_index(vector, path, issues)


def normalize_property_keys(
    prop: dict[str, Any], path: str, issues: list[ValidationIssue]
) -> None:
    analyzer = prop.get("textAnalyzer")
    if isinstance(analyzer, dict):
        normalize_keys_to_camel(analyzer, _ANALYZER, f"{path}.textAnalyzer", issues)


def normalize_collection_keys(
    spec: dict[str, Any], issues: list[ValidationIssue]
) -> None:
    for section, aliases in _SECTION_ALIASES.items():
        mapping = spec.get(section)
        if isinstance(mapping, dict):
            normalize_keys_to_camel(mapping, aliases, section, issues)
    _normalize_index(spec.get("vectorIndexConfig"), "vectorIndexConfig", issues)
    vectors = spec.get("vectorConfig")
    if isinstance(vectors, dict):
        for name, vector in vectors.items():
            if isinstance(vector, dict):
                normalize_vector_keys(vector, f"vectorConfig.{name}", issues)
    properties = spec.get("properties")
    if isinstance(properties, list):
        for i, prop in enumerate(properties):
            if isinstance(prop, dict):
                normalize_property_keys(prop, f"properties[{i}]", issues)
