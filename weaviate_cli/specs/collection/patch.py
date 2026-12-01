from __future__ import annotations

import copy
import difflib
from collections.abc import Collection
from typing import Any

from weaviate_cli.errors import ValidationIssue
from weaviate_cli.utils import ASYNC_REPLICATION_CONFIG_KEYS

from .common import (
    VALID_DELETION_STRATEGIES,
    VALID_FILTER_STRATEGIES,
    VALID_PQ_ENCODER_DISTRIBUTIONS,
    VALID_PQ_ENCODER_TYPES,
    VALID_STOPWORDS_PRESETS,
    VALID_UPDATABLE_VECTOR_INDEX_TYPES,
    _check_allowed_keys,
    _is_int,
    _is_number,
    check_not_cli_envelope,
    validate_enabled_modules,
)
from .keys import normalize_collection_keys

KNOWN_UPDATE_TOP_LEVEL_KEYS: frozenset[str] = frozenset(
    {
        "description",
        "propertyDescriptions",
        "invertedIndexConfig",
        "replicationConfig",
        "multiTenancyConfig",
        "objectTtlConfig",
        "vectorIndexConfig",
        "vectorConfig",
        "generativeConfig",
        "rerankerConfig",
    }
)

_IMMUTABLE_UPDATE_KEY_HINTS: dict[str, str] = {
    "class": "Collection names cannot be changed; use 'weaviate-cli alias' for zero-downtime renames.",
    "name": "Collection names cannot be changed; remove 'name' from the update patch.",
    "properties": "Use 'weaviate-cli collection add-property <COLLECTION> ...' to add new properties, or 'propertyDescriptions' to update descriptions.",
    "vectorizer": "The vectorizer of an existing collection is immutable; use 'weaviate-cli collection add-vector <COLLECTION> ...' to add a new named vector.",
    "vectorIndexType": "The vector index type of an existing vector is immutable.",
    "shardingConfig": "Sharding configuration is immutable after collection creation.",
    "moduleConfig": "Use 'generativeConfig' or 'rerankerConfig' in the update patch instead of raw 'moduleConfig'.",
}
_IMMUTABLE_INVERTED_INDEX_HINTS: dict[str, str] = {
    "indexTimestamps": "'indexTimestamps' is immutable after collection creation.",
    "indexPropertyLength": "'indexPropertyLength' is immutable after collection creation.",
    "indexNullState": "'indexNullState' is immutable after collection creation.",
    "usingBlockMaxWAND": "'usingBlockMaxWAND' is immutable after collection creation.",
}

_ALLOWED_INVERTED_INDEX_UPDATE_KEYS: frozenset[str] = frozenset(
    {
        "bm25",
        "cleanupIntervalSeconds",
        "cleanup_interval_seconds",
        "stopwords",
        "stopwordPresets",
        "stopword_presets",
    }
)
_ALLOWED_BM25_UPDATE_KEYS: frozenset[str] = frozenset({"b", "k1"})
_ALLOWED_STOPWORDS_UPDATE_KEYS: frozenset[str] = frozenset(
    {"preset", "additions", "removals"}
)
_ALLOWED_REPLICATION_UPDATE_KEYS: frozenset[str] = frozenset(
    {
        "factor",
        "asyncEnabled",
        "async_enabled",
        "deletionStrategy",
        "deletion_strategy",
        "asyncConfig",
        "async_config",
    }
)
_ALLOWED_MULTI_TENANCY_UPDATE_KEYS: frozenset[str] = frozenset(
    {
        "autoTenantCreation",
        "auto_tenant_creation",
        "autoTenantActivation",
        "auto_tenant_activation",
    }
)
_ALLOWED_OBJECT_TTL_UPDATE_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "deleteOn",
        "delete_on",
        "defaultTtl",
        "default_ttl",
        "filterExpiredObjects",
        "filter_expired_objects",
    }
)
_OBJECT_TTL_TARGET_KEYS: frozenset[str] = frozenset(
    {
        "deleteOn",
        "delete_on",
        "defaultTtl",
        "default_ttl",
        "filterExpiredObjects",
        "filter_expired_objects",
    }
)
_IMMUTABLE_VECTOR_INDEX_HINTS: dict[str, str] = {
    "distance": "Vector distance metric is immutable after creation.",
    "maxConnections": "'maxConnections' is immutable after HNSW index creation.",
    "max_connections": "'max_connections' is immutable after HNSW index creation.",
    "efConstruction": "'efConstruction' is immutable after HNSW index creation.",
    "ef_construction": "'ef_construction' is immutable after HNSW index creation.",
    "cleanupIntervalSeconds": (
        "Vector index 'cleanupIntervalSeconds' is immutable after creation "
        "(only invertedIndexConfig.cleanupIntervalSeconds can be updated)."
    ),
    "cleanup_interval_seconds": (
        "Vector index 'cleanup_interval_seconds' is immutable after creation "
        "(only invertedIndexConfig.cleanupIntervalSeconds can be updated)."
    ),
    "skip": "Vector index 'skip' is immutable after creation.",
    "replicas": "HFresh 'replicas' is immutable after creation.",
    "multivector": "Multivector configuration is immutable after creation.",
}

_HNSW_UPDATE_KEYS: frozenset[str] = frozenset(
    {
        "ef",
        "dynamicEfFactor",
        "dynamic_ef_factor",
        "dynamicEfMin",
        "dynamic_ef_min",
        "dynamicEfMax",
        "dynamic_ef_max",
        "flatSearchCutoff",
        "flat_search_cutoff",
        "filterStrategy",
        "filter_strategy",
        "vectorCacheMaxObjects",
        "vector_cache_max_objects",
        "rq",
        "bq",
        "pq",
        "sq",
    }
)
_FLAT_UPDATE_KEYS: frozenset[str] = frozenset(
    {
        "vectorCacheMaxObjects",
        "vector_cache_max_objects",
        "rq",
        "bq",
    }
)
_HFRESH_UPDATE_KEYS: frozenset[str] = frozenset(
    {
        "maxPostingSizeKb",
        "max_posting_size_kb",
        "searchProbe",
        "search_probe",
        "rq",
    }
)
_DYNAMIC_UPDATE_KEYS: frozenset[str] = frozenset(
    {
        "threshold",
        "hnsw",
        "flat",
        "bq",
    }
)
_VECTOR_INDEX_UPDATE_KEYS_BY_TYPE: dict[str, frozenset[str]] = {
    "hnsw": _HNSW_UPDATE_KEYS,
    "flat": _FLAT_UPDATE_KEYS,
    "hfresh": _HFRESH_UPDATE_KEYS,
    "dynamic": _DYNAMIC_UPDATE_KEYS,
}

_QUANTIZER_UPDATE_KEYS: dict[str, frozenset[str]] = {
    "rq": frozenset(
        {
            "enabled",
            "bits",
            "rescoreLimit",
            "rescore_limit",
            "centering",
            "trainingLimit",
            "training_limit",
        }
    ),
    "bq": frozenset({"enabled", "rescoreLimit", "rescore_limit"}),
    "pq": frozenset(
        {
            "enabled",
            "bitCompression",
            "bit_compression",
            "centroids",
            "encoder",
            "segments",
            "trainingLimit",
            "training_limit",
        }
    ),
    "sq": frozenset(
        {
            "enabled",
            "rescoreLimit",
            "rescore_limit",
            "trainingLimit",
            "training_limit",
        }
    ),
}
_QUANTIZER_IMMUTABLE_HINTS: dict[str, dict[str, str]] = {
    "rq": {"cache": "Quantizer 'cache' can only be configured when creating an index."},
    "bq": {"cache": "Quantizer 'cache' can only be configured when creating an index."},
    "pq": {},
    "sq": {"cache": "Quantizer 'cache' can only be configured when creating an index."},
}
_ALLOWED_PQ_ENCODER_KEYS: frozenset[str] = frozenset({"type", "distribution"})


def _validate_quantizer_update(
    q_key: str,
    q_cfg: Any,
    *,
    path_prefix: str,
    issues: list[ValidationIssue],
) -> None:
    q_path = f"{path_prefix}.{q_key}"
    if not isinstance(q_cfg, dict):
        issues.append(
            ValidationIssue(
                path=q_path,
                code="INVALID_TYPE",
                message=f"Quantizer '{q_key}' must be an object, got {type(q_cfg).__name__}.",
            )
        )
        return

    _check_allowed_keys(
        q_cfg,
        allowed_keys=_QUANTIZER_UPDATE_KEYS[q_key],
        immutable_hints=_QUANTIZER_IMMUTABLE_HINTS[q_key],
        path_prefix=q_path,
        issues=issues,
    )

    if (
        "enabled" in q_cfg
        and q_cfg["enabled"] is not None
        and not isinstance(q_cfg["enabled"], bool)
    ):
        issues.append(
            ValidationIssue(
                path=f"{q_path}.enabled",
                code="INVALID_TYPE",
                message=f"'{q_path}.enabled' must be a boolean.",
            )
        )

    for int_key in (
        "rescoreLimit",
        "rescore_limit",
        "trainingLimit",
        "training_limit",
        "centroids",
        "segments",
    ):
        if (
            int_key in q_cfg
            and q_cfg[int_key] is not None
            and not _is_int(q_cfg[int_key])
        ):
            issues.append(
                ValidationIssue(
                    path=f"{q_path}.{int_key}",
                    code="INVALID_TYPE",
                    message=f"'{q_path}.{int_key}' must be an integer.",
                )
            )

    for bool_key in ("centering", "bitCompression", "bit_compression"):
        if (
            bool_key in q_cfg
            and q_cfg[bool_key] is not None
            and not isinstance(q_cfg[bool_key], bool)
        ):
            issues.append(
                ValidationIssue(
                    path=f"{q_path}.{bool_key}",
                    code="INVALID_TYPE",
                    message=f"'{q_path}.{bool_key}' must be a boolean.",
                )
            )

    if q_key == "rq" and "bits" in q_cfg and q_cfg["bits"] is not None:
        bits = q_cfg["bits"]
        if not _is_int(bits) or bits not in (1, 4, 8):
            issues.append(
                ValidationIssue(
                    path=f"{q_path}.bits",
                    code="INVALID_VALUE",
                    message=f"Invalid RQ bits value '{bits}'.",
                    hint="Use 1, 4, or 8 for rotational quantization bits.",
                )
            )

    if q_key == "pq" and "encoder" in q_cfg and q_cfg["encoder"] is not None:
        encoder = q_cfg["encoder"]
        enc_path = f"{q_path}.encoder"
        if not isinstance(encoder, dict):
            issues.append(
                ValidationIssue(
                    path=enc_path,
                    code="INVALID_TYPE",
                    message=f"'{enc_path}' must be an object with 'type' and/or 'distribution'.",
                )
            )
        else:
            _check_allowed_keys(
                encoder,
                allowed_keys=_ALLOWED_PQ_ENCODER_KEYS,
                path_prefix=enc_path,
                issues=issues,
            )
            enc_type = encoder.get("type")
            if enc_type is not None and (
                not isinstance(enc_type, str) or enc_type not in VALID_PQ_ENCODER_TYPES
            ):
                issues.append(
                    ValidationIssue(
                        path=f"{enc_path}.type",
                        code="INVALID_VALUE",
                        message=f"Invalid PQ encoder type '{enc_type}'.",
                        hint=f"Valid values: {', '.join(sorted(VALID_PQ_ENCODER_TYPES))}.",
                    )
                )
            enc_dist = encoder.get("distribution")
            if enc_dist is not None and (
                not isinstance(enc_dist, str)
                or enc_dist not in VALID_PQ_ENCODER_DISTRIBUTIONS
            ):
                issues.append(
                    ValidationIssue(
                        path=f"{enc_path}.distribution",
                        code="INVALID_VALUE",
                        message=f"Invalid PQ encoder distribution '{enc_dist}'.",
                        hint=f"Valid values: {', '.join(sorted(VALID_PQ_ENCODER_DISTRIBUTIONS))}.",
                    )
                )


def resolve_vector_index_type(
    explicit_type: str | None,
    vic: dict[str, Any],
    fallback_type: str | None,
) -> str:
    """Prefer a declared or live index type; infer from mutable fields only if both are unknown."""
    if explicit_type:
        return explicit_type.lower()
    if fallback_type:
        return fallback_type.lower()
    if any(
        k in vic
        for k in (
            "maxPostingSizeKb",
            "max_posting_size_kb",
            "searchProbe",
            "search_probe",
        )
    ):
        return "hfresh"
    if "threshold" in vic or "hnsw" in vic or "flat" in vic:
        return "dynamic"
    return "hnsw"


def validate_vector_index_update_fields(
    vic: Any,
    *,
    path_prefix: str,
    issues: list[ValidationIssue],
    index_type: str | None = None,
    allow_vector_index_type: bool = False,
    allow_bare_preset: bool = False,
) -> None:
    """Validate a vectorIndexConfig update patch strictly against mutable fields."""
    if not isinstance(vic, dict):
        issues.append(
            ValidationIssue(
                path=path_prefix,
                code="INVALID_TYPE",
                message=f"'{path_prefix}' must be an object, got {type(vic).__name__}.",
            )
        )
        return

    effective_keys = {k for k in vic if k != "vectorIndexType"}
    if not effective_keys and not allow_bare_preset:
        issues.append(
            ValidationIssue(
                path=path_prefix,
                code="EMPTY_UPDATE",
                message=f"'{path_prefix}' must specify at least one mutable vector index field.",
            )
        )
        return

    explicit_vit = vic.get("vectorIndexType") if allow_vector_index_type else None
    if allow_vector_index_type and "vectorIndexType" in vic:
        if (
            not isinstance(explicit_vit, str)
            or explicit_vit.lower() not in VALID_UPDATABLE_VECTOR_INDEX_TYPES
        ):
            issues.append(
                ValidationIssue(
                    path=f"{path_prefix}.vectorIndexType",
                    code="INVALID_VALUE",
                    message=f"Invalid or non-updatable vectorIndexType '{explicit_vit}'.",
                    hint=f"Updatable index types: {', '.join(sorted(VALID_UPDATABLE_VECTOR_INDEX_TYPES))}.",
                )
            )
            explicit_vit = None

    resolved_type = resolve_vector_index_type(index_type, vic, explicit_vit)
    if resolved_type not in VALID_UPDATABLE_VECTOR_INDEX_TYPES:
        issues.append(
            ValidationIssue(
                path=path_prefix,
                code="IMMUTABLE_FIELD",
                message=f"Vector index type '{index_type}' does not support configuration updates.",
                hint=f"Updatable index types: {', '.join(sorted(VALID_UPDATABLE_VECTOR_INDEX_TYPES))}.",
            )
        )
        return

    allowed = _VECTOR_INDEX_UPDATE_KEYS_BY_TYPE[resolved_type]
    if allow_vector_index_type:
        allowed = allowed | {"vectorIndexType"}

    _check_allowed_keys(
        vic,
        allowed_keys=allowed,
        immutable_hints=_IMMUTABLE_VECTOR_INDEX_HINTS,
        path_prefix=path_prefix,
        issues=issues,
    )

    for fs_key in ("filterStrategy", "filter_strategy"):
        if fs_key in vic and vic[fs_key] is not None and fs_key in allowed:
            fs = vic[fs_key]
            if not isinstance(fs, str) or fs not in VALID_FILTER_STRATEGIES:
                issues.append(
                    ValidationIssue(
                        path=f"{path_prefix}.{fs_key}",
                        code="INVALID_VALUE",
                        message=f"Invalid {fs_key} '{fs}'.",
                        hint=f"Valid values: {', '.join(sorted(VALID_FILTER_STRATEGIES))}.",
                    )
                )

    for int_key in (
        "ef",
        "dynamicEfFactor",
        "dynamic_ef_factor",
        "dynamicEfMin",
        "dynamic_ef_min",
        "dynamicEfMax",
        "dynamic_ef_max",
        "flatSearchCutoff",
        "flat_search_cutoff",
        "vectorCacheMaxObjects",
        "vector_cache_max_objects",
        "maxPostingSizeKb",
        "max_posting_size_kb",
        "searchProbe",
        "search_probe",
        "threshold",
    ):
        if (
            int_key in vic
            and vic[int_key] is not None
            and int_key in allowed
            and not _is_int(vic[int_key])
        ):
            issues.append(
                ValidationIssue(
                    path=f"{path_prefix}.{int_key}",
                    code="INVALID_TYPE",
                    message=f"'{path_prefix}.{int_key}' must be an integer.",
                )
            )

    if resolved_type == "dynamic":
        if "hnsw" in vic and vic["hnsw"] is not None:
            validate_vector_index_update_fields(
                vic["hnsw"],
                path_prefix=f"{path_prefix}.hnsw",
                issues=issues,
                index_type="hnsw",
            )
        if "flat" in vic and vic["flat"] is not None:
            validate_vector_index_update_fields(
                vic["flat"],
                path_prefix=f"{path_prefix}.flat",
                issues=issues,
                index_type="flat",
            )

    present_quantizers = [
        q_key for q_key in ("rq", "bq", "pq", "sq") if q_key in vic and q_key in allowed
    ]
    if len(present_quantizers) > 1:
        issues.append(
            ValidationIssue(
                path=path_prefix,
                code="CONFLICTING_FIELDS",
                message=(
                    f"Only one quantizer can be updated at a time, got: "
                    f"{', '.join(present_quantizers)}."
                ),
                hint="Specify only one of 'rq', 'bq', 'pq', or 'sq' in the vector index update.",
            )
        )
    for q_key in present_quantizers:
        _validate_quantizer_update(
            q_key,
            vic[q_key],
            path_prefix=path_prefix,
            issues=issues,
        )


def _validate_property_descriptions_patch(
    prepared: dict[str, Any], issues: list[ValidationIssue]
) -> None:
    if "propertyDescriptions" in prepared:
        prop_descs = prepared["propertyDescriptions"]
        if not isinstance(prop_descs, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in prop_descs.items()
        ):
            issues.append(
                ValidationIssue(
                    path="propertyDescriptions",
                    code="INVALID_TYPE",
                    message="'propertyDescriptions' must be an object mapping property names to description strings.",
                )
            )
        elif not prop_descs:
            issues.append(
                ValidationIssue(
                    path="propertyDescriptions",
                    code="EMPTY_UPDATE",
                    message="'propertyDescriptions' must specify at least one property description.",
                )
            )


def _validate_inverted_index_patch(
    prepared: dict[str, Any], issues: list[ValidationIssue]
) -> None:
    if "invertedIndexConfig" in prepared:
        inv = prepared["invertedIndexConfig"]
        if not isinstance(inv, dict):
            issues.append(
                ValidationIssue(
                    path="invertedIndexConfig",
                    code="INVALID_TYPE",
                    message=f"'invertedIndexConfig' must be an object, got {type(inv).__name__}.",
                )
            )
        elif not inv:
            issues.append(
                ValidationIssue(
                    path="invertedIndexConfig",
                    code="EMPTY_UPDATE",
                    message="'invertedIndexConfig' must specify at least one mutable field.",
                )
            )
        else:
            _check_allowed_keys(
                inv,
                allowed_keys=_ALLOWED_INVERTED_INDEX_UPDATE_KEYS,
                immutable_hints=_IMMUTABLE_INVERTED_INDEX_HINTS,
                path_prefix="invertedIndexConfig",
                issues=issues,
            )
            for cis_key in ("cleanupIntervalSeconds", "cleanup_interval_seconds"):
                if cis_key in inv and inv[cis_key] is not None:
                    if not _is_int(inv[cis_key]) or inv[cis_key] < 0:
                        issues.append(
                            ValidationIssue(
                                path=f"invertedIndexConfig.{cis_key}",
                                code="INVALID_VALUE",
                                message=f"'invertedIndexConfig.{cis_key}' must be an integer >= 0.",
                            )
                        )
            if "bm25" in inv:
                bm25 = inv["bm25"]
                if not isinstance(bm25, dict):
                    issues.append(
                        ValidationIssue(
                            path="invertedIndexConfig.bm25",
                            code="INVALID_TYPE",
                            message="'invertedIndexConfig.bm25' must be an object with 'b' and/or 'k1'.",
                        )
                    )
                elif not bm25:
                    issues.append(
                        ValidationIssue(
                            path="invertedIndexConfig.bm25",
                            code="EMPTY_UPDATE",
                            message="'invertedIndexConfig.bm25' must specify 'b' and/or 'k1'.",
                        )
                    )
                else:
                    _check_allowed_keys(
                        bm25,
                        allowed_keys=_ALLOWED_BM25_UPDATE_KEYS,
                        path_prefix="invertedIndexConfig.bm25",
                        issues=issues,
                    )
                    for num_key in ("b", "k1"):
                        if (
                            num_key in bm25
                            and bm25[num_key] is not None
                            and not _is_number(bm25[num_key])
                        ):
                            issues.append(
                                ValidationIssue(
                                    path=f"invertedIndexConfig.bm25.{num_key}",
                                    code="INVALID_TYPE",
                                    message=f"'invertedIndexConfig.bm25.{num_key}' must be a number.",
                                )
                            )
            if "stopwords" in inv:
                stopwords = inv["stopwords"]
                if not isinstance(stopwords, dict):
                    issues.append(
                        ValidationIssue(
                            path="invertedIndexConfig.stopwords",
                            code="INVALID_TYPE",
                            message="'invertedIndexConfig.stopwords' must be an object.",
                        )
                    )
                elif not stopwords:
                    issues.append(
                        ValidationIssue(
                            path="invertedIndexConfig.stopwords",
                            code="EMPTY_UPDATE",
                            message="'invertedIndexConfig.stopwords' must specify at least one field ('preset', 'additions', or 'removals').",
                        )
                    )
                else:
                    _check_allowed_keys(
                        stopwords,
                        allowed_keys=_ALLOWED_STOPWORDS_UPDATE_KEYS,
                        path_prefix="invertedIndexConfig.stopwords",
                        issues=issues,
                    )
                    preset = stopwords.get("preset")
                    if preset is not None and (
                        not isinstance(preset, str)
                        or preset not in VALID_STOPWORDS_PRESETS
                    ):
                        issues.append(
                            ValidationIssue(
                                path="invertedIndexConfig.stopwords.preset",
                                code="INVALID_VALUE",
                                message=f"Invalid stopwords preset '{preset}'.",
                                hint=f"Valid values: {', '.join(sorted(VALID_STOPWORDS_PRESETS))}.",
                            )
                        )
                    for list_key in ("additions", "removals"):
                        if list_key in stopwords and stopwords[list_key] is not None:
                            val = stopwords[list_key]
                            if not isinstance(val, list) or not all(
                                isinstance(item, str) for item in val
                            ):
                                issues.append(
                                    ValidationIssue(
                                        path=f"invertedIndexConfig.stopwords.{list_key}",
                                        code="INVALID_TYPE",
                                        message=f"'invertedIndexConfig.stopwords.{list_key}' must be a list of strings.",
                                    )
                                )
            for presets_key in ("stopwordPresets", "stopword_presets"):
                if presets_key in inv:
                    presets = inv[presets_key]
                    if not isinstance(presets, dict) or not all(
                        isinstance(k, str)
                        and isinstance(v, list)
                        and all(isinstance(item, str) for item in v)
                        for k, v in presets.items()
                    ):
                        issues.append(
                            ValidationIssue(
                                path=f"invertedIndexConfig.{presets_key}",
                                code="INVALID_TYPE",
                                message=f"'invertedIndexConfig.{presets_key}' must map preset names to lists of strings.",
                            )
                        )


def _validate_replication_patch(
    prepared: dict[str, Any], issues: list[ValidationIssue]
) -> None:
    if "replicationConfig" in prepared:
        repl = prepared["replicationConfig"]
        if not isinstance(repl, dict):
            issues.append(
                ValidationIssue(
                    path="replicationConfig",
                    code="INVALID_TYPE",
                    message=f"'replicationConfig' must be an object, got {type(repl).__name__}.",
                )
            )
        elif not repl:
            issues.append(
                ValidationIssue(
                    path="replicationConfig",
                    code="EMPTY_UPDATE",
                    message="'replicationConfig' must specify at least one mutable field.",
                )
            )
        else:
            _check_allowed_keys(
                repl,
                allowed_keys=_ALLOWED_REPLICATION_UPDATE_KEYS,
                path_prefix="replicationConfig",
                issues=issues,
            )
            factor = repl.get("factor")
            if factor is not None and (not _is_int(factor) or factor < 1):
                issues.append(
                    ValidationIssue(
                        path="replicationConfig.factor",
                        code="INVALID_VALUE",
                        message="'replicationConfig.factor' must be an integer >= 1.",
                    )
                )
            for ae_key in ("asyncEnabled", "async_enabled"):
                if (
                    ae_key in repl
                    and repl[ae_key] is not None
                    and not isinstance(repl[ae_key], bool)
                ):
                    issues.append(
                        ValidationIssue(
                            path=f"replicationConfig.{ae_key}",
                            code="INVALID_TYPE",
                            message=f"'replicationConfig.{ae_key}' must be a boolean.",
                        )
                    )
            for ds_key in ("deletionStrategy", "deletion_strategy"):
                strategy = repl.get(ds_key)
                if strategy is not None and (
                    not isinstance(strategy, str)
                    or strategy not in VALID_DELETION_STRATEGIES
                ):
                    issues.append(
                        ValidationIssue(
                            path=f"replicationConfig.{ds_key}",
                            code="INVALID_VALUE",
                            message=f"Invalid {ds_key} '{strategy}'.",
                            hint=f"Valid values: {', '.join(sorted(VALID_DELETION_STRATEGIES))}.",
                        )
                    )
            for ac_key in ("asyncConfig", "async_config"):
                if ac_key in repl and repl[ac_key] is not None:
                    async_cfg = repl[ac_key]
                    ac_path = f"replicationConfig.{ac_key}"
                    if not isinstance(async_cfg, dict):
                        issues.append(
                            ValidationIssue(
                                path=ac_path,
                                code="INVALID_TYPE",
                                message=f"'{ac_path}' must be an object mapping async replication keys to integers.",
                            )
                        )
                    else:
                        _check_allowed_keys(
                            async_cfg,
                            allowed_keys=frozenset(ASYNC_REPLICATION_CONFIG_KEYS),
                            path_prefix=ac_path,
                            issues=issues,
                        )
                        for k, v in async_cfg.items():
                            if (
                                k in ASYNC_REPLICATION_CONFIG_KEYS
                                and v is not None
                                and not _is_int(v)
                            ):
                                issues.append(
                                    ValidationIssue(
                                        path=f"{ac_path}.{k}",
                                        code="INVALID_TYPE",
                                        message=f"'{ac_path}.{k}' must be an integer.",
                                    )
                                )


def _validate_multi_tenancy_patch(
    prepared: dict[str, Any], issues: list[ValidationIssue]
) -> None:
    if "multiTenancyConfig" in prepared:
        mt = prepared["multiTenancyConfig"]
        if not isinstance(mt, dict):
            issues.append(
                ValidationIssue(
                    path="multiTenancyConfig",
                    code="INVALID_TYPE",
                    message=f"'multiTenancyConfig' must be an object, got {type(mt).__name__}.",
                )
            )
        elif not mt:
            issues.append(
                ValidationIssue(
                    path="multiTenancyConfig",
                    code="EMPTY_UPDATE",
                    message="'multiTenancyConfig' must specify 'autoTenantCreation' and/or 'autoTenantActivation'.",
                )
            )
        else:
            _check_allowed_keys(
                mt,
                allowed_keys=_ALLOWED_MULTI_TENANCY_UPDATE_KEYS,
                immutable_hints={
                    "enabled": "Only 'autoTenantCreation' and 'autoTenantActivation' can be updated."
                },
                path_prefix="multiTenancyConfig",
                issues=issues,
            )
            for bkey in _ALLOWED_MULTI_TENANCY_UPDATE_KEYS:
                if bkey in mt and not isinstance(mt[bkey], bool):
                    issues.append(
                        ValidationIssue(
                            path=f"multiTenancyConfig.{bkey}",
                            code="INVALID_TYPE",
                            message=f"'multiTenancyConfig.{bkey}' must be a boolean.",
                        )
                    )


def _validate_object_ttl_patch(
    prepared: dict[str, Any], issues: list[ValidationIssue]
) -> None:
    if "objectTtlConfig" in prepared:
        ttl = prepared["objectTtlConfig"]
        if not isinstance(ttl, dict):
            issues.append(
                ValidationIssue(
                    path="objectTtlConfig",
                    code="INVALID_TYPE",
                    message=f"'objectTtlConfig' must be an object, got {type(ttl).__name__}.",
                )
            )
        elif not ttl:
            issues.append(
                ValidationIssue(
                    path="objectTtlConfig",
                    code="EMPTY_UPDATE",
                    message="'objectTtlConfig' must specify 'enabled: false' or a valid 'deleteOn' target.",
                    hint='Example: {"enabled": false} or {"enabled": true, "deleteOn": "_creationTimeUnix", "defaultTtl": 3600}.',
                )
            )
        else:
            _check_allowed_keys(
                ttl,
                allowed_keys=_ALLOWED_OBJECT_TTL_UPDATE_KEYS,
                path_prefix="objectTtlConfig",
                issues=issues,
            )
            enabled = ttl.get("enabled")
            if "enabled" in ttl and not isinstance(enabled, bool):
                issues.append(
                    ValidationIssue(
                        path="objectTtlConfig.enabled",
                        code="INVALID_TYPE",
                        message="'objectTtlConfig.enabled' must be a boolean.",
                    )
                )
            for ttl_key in ("defaultTtl", "default_ttl"):
                if (
                    ttl_key in ttl
                    and ttl[ttl_key] is not None
                    and not _is_int(ttl[ttl_key])
                ):
                    issues.append(
                        ValidationIssue(
                            path=f"objectTtlConfig.{ttl_key}",
                            code="INVALID_TYPE",
                            message=f"'objectTtlConfig.{ttl_key}' must be an integer (seconds).",
                        )
                    )
            for fe_key in ("filterExpiredObjects", "filter_expired_objects"):
                if (
                    fe_key in ttl
                    and ttl[fe_key] is not None
                    and not isinstance(ttl[fe_key], bool)
                ):
                    issues.append(
                        ValidationIssue(
                            path=f"objectTtlConfig.{fe_key}",
                            code="INVALID_TYPE",
                            message=f"'objectTtlConfig.{fe_key}' must be a boolean.",
                        )
                    )

            delete_on_present = "deleteOn" in ttl or "delete_on" in ttl
            delete_on = ttl["deleteOn"] if "deleteOn" in ttl else ttl.get("delete_on")
            if delete_on_present and delete_on is not None:
                if not isinstance(delete_on, str) or not delete_on.strip():
                    issues.append(
                        ValidationIssue(
                            path="objectTtlConfig.deleteOn",
                            code="INVALID_VALUE",
                            message="'objectTtlConfig.deleteOn' must be '_creationTimeUnix', '_lastUpdateTimeUnix', or a non-empty date property name.",
                        )
                    )

            if enabled is False:
                extra_ttl_keys = [
                    k
                    for k in _OBJECT_TTL_TARGET_KEYS
                    if k in ttl and ttl[k] is not None
                ]
                if extra_ttl_keys:
                    issues.append(
                        ValidationIssue(
                            path="objectTtlConfig",
                            code="CONFLICTING_FIELDS",
                            message=(
                                "Cannot combine 'enabled: false' with "
                                f"{', '.join(sorted(extra_ttl_keys))}."
                            ),
                            hint='Pass {"enabled": false} alone to disable object TTL.',
                        )
                    )
            elif enabled is True or "enabled" not in ttl:
                if not isinstance(delete_on, str) or not delete_on.strip():
                    if not delete_on_present or delete_on is None:
                        issues.append(
                            ValidationIssue(
                                path="objectTtlConfig.deleteOn",
                                code="MISSING_FIELD",
                                message="objectTtlConfig requires 'deleteOn' unless 'enabled' is false.",
                                hint=(
                                    "Set 'deleteOn' to '_creationTimeUnix', '_lastUpdateTimeUnix', "
                                    'or a date property name. To disable TTL, pass {"enabled": false}.'
                                ),
                            )
                        )


def _validate_default_vector_patch(
    prepared: dict[str, Any], issues: list[ValidationIssue], *, flag_mode: bool
) -> None:
    if "vectorIndexConfig" in prepared:
        validate_vector_index_update_fields(
            prepared["vectorIndexConfig"],
            path_prefix="vectorIndexConfig",
            issues=issues,
            allow_vector_index_type=True,
            allow_bare_preset=flag_mode,
        )


def _validate_named_vectors_patch(
    prepared: dict[str, Any], issues: list[ValidationIssue], *, flag_mode: bool
) -> None:
    if "vectorConfig" in prepared:
        vc = prepared["vectorConfig"]
        if not isinstance(vc, dict):
            issues.append(
                ValidationIssue(
                    path="vectorConfig",
                    code="INVALID_TYPE",
                    message=f"'vectorConfig' must be an object mapping vector names to index updates, got {type(vc).__name__}.",
                )
            )
        elif not vc:
            issues.append(
                ValidationIssue(
                    path="vectorConfig",
                    code="EMPTY_UPDATE",
                    message="'vectorConfig' must specify at least one named vector to update.",
                )
            )
        else:
            for vec_name, vec_patch in vc.items():
                vec_path = f"vectorConfig.{vec_name}"
                if not isinstance(vec_patch, dict):
                    issues.append(
                        ValidationIssue(
                            path=vec_path,
                            code="INVALID_TYPE",
                            message=f"Vector update for '{vec_name}' must be an object.",
                        )
                    )
                    continue
                if "vectorizer" in vec_patch:
                    issues.append(
                        ValidationIssue(
                            path=f"{vec_path}.vectorizer",
                            code="IMMUTABLE_FIELD",
                            message=f"Field '{vec_path}.vectorizer' cannot be modified via 'collection update'.",
                            hint="The vectorizer of an existing named vector is immutable; use 'weaviate-cli collection add-vector' to add a new named vector.",
                        )
                    )
                vit = vec_patch.get("vectorIndexType")
                resolved_vit: str | None = None
                if "vectorIndexType" in vec_patch:
                    if (
                        not isinstance(vit, str)
                        or vit.lower() not in VALID_UPDATABLE_VECTOR_INDEX_TYPES
                    ):
                        issues.append(
                            ValidationIssue(
                                path=f"{vec_path}.vectorIndexType",
                                code="INVALID_VALUE",
                                message=f"Invalid or non-updatable vectorIndexType '{vit}'.",
                                hint=f"Updatable index types: {', '.join(sorted(VALID_UPDATABLE_VECTOR_INDEX_TYPES))}.",
                            )
                        )
                    else:
                        resolved_vit = vit.lower()

                if "vectorIndexConfig" in vec_patch:
                    for extra_key in vec_patch:
                        if extra_key in (
                            "vectorIndexConfig",
                            "vectorIndexType",
                            "vectorizer",
                        ):
                            continue
                        issues.append(
                            ValidationIssue(
                                path=f"{vec_path}.{extra_key}",
                                code="UNKNOWN_FIELD",
                                message=(
                                    f"Field '{extra_key}' at '{vec_path}' would be ignored "
                                    "because 'vectorIndexConfig' is also set."
                                ),
                                hint=f"Move mutable vector index settings inside '{vec_path}.vectorIndexConfig'.",
                            )
                        )
                    validate_vector_index_update_fields(
                        vec_patch["vectorIndexConfig"],
                        path_prefix=f"{vec_path}.vectorIndexConfig",
                        issues=issues,
                        index_type=resolved_vit,
                    )
                else:
                    shorthand_patch = {
                        k: v for k, v in vec_patch.items() if k != "vectorizer"
                    }
                    if shorthand_patch:
                        validate_vector_index_update_fields(
                            shorthand_patch,
                            path_prefix=vec_path,
                            issues=issues,
                            index_type=resolved_vit,
                            allow_vector_index_type=True,
                            allow_bare_preset=flag_mode,
                        )
                    elif "vectorizer" not in vec_patch:
                        issues.append(
                            ValidationIssue(
                                path=vec_path,
                                code="EMPTY_UPDATE",
                                message=f"Vector update for '{vec_name}' must specify at least one mutable vector index field.",
                            )
                        )


def referenced_update_modules(spec: dict[str, Any]) -> list[tuple[str, str]]:
    """Return the module references from a structurally validated update patch."""
    return [
        (f"{field}.{module}", module)
        for field in ("generativeConfig", "rerankerConfig")
        for module in spec.get(field, {})
    ]


def _validate_modules_patch(
    prepared: dict[str, Any],
    issues: list[ValidationIssue],
    available_modules: Collection[str] | None,
) -> None:
    for mod_field in ("generativeConfig", "rerankerConfig"):
        if mod_field in prepared:
            mod_obj = prepared[mod_field]
            if not isinstance(mod_obj, dict) or len(mod_obj) != 1:
                issues.append(
                    ValidationIssue(
                        path=mod_field,
                        code="INVALID_TYPE",
                        message=f'\'{mod_field}\' must be an object with exactly one module key (e.g. {{"generative-openai": {{"model": "gpt-4o"}}}}).',
                    )
                )
            else:
                mod_name, mod_cfg = next(iter(mod_obj.items()))
                if mod_cfg is not None and not isinstance(mod_cfg, dict):
                    issues.append(
                        ValidationIssue(
                            path=f"{mod_field}.{mod_name}",
                            code="INVALID_TYPE",
                            message=f"Module config for '{mod_name}' must be an object.",
                        )
                    )
                if isinstance(mod_name, str):
                    validate_enabled_modules(
                        [(f"{mod_field}.{mod_name}", mod_name)],
                        available_modules,
                        issues,
                        hint_suffix="",
                    )


def validate_collection_update_spec(
    spec: dict[str, Any],
    *,
    flag_mode: bool = False,
    available_modules: Collection[str] | None = None,
) -> tuple[dict[str, Any], list[ValidationIssue]]:
    """Validate a declarative collection update patch JSON object."""
    prepared = copy.deepcopy(spec)
    issues: list[ValidationIssue] = []

    if not check_not_cli_envelope(
        prepared,
        issues,
        expected="an update patch",
        hint="Unwrap the inner '.data' object and include only mutable collection fields.",
    ):
        return prepared, issues

    normalize_collection_keys(prepared, issues)

    if not prepared and not flag_mode:
        issues.append(
            ValidationIssue(
                path="",
                code="EMPTY_UPDATE",
                message="Collection update patch must specify at least one mutable field.",
                hint=f"Mutable fields: {', '.join(sorted(KNOWN_UPDATE_TOP_LEVEL_KEYS))}.",
            )
        )
        return prepared, issues

    for key in prepared:
        if key in KNOWN_UPDATE_TOP_LEVEL_KEYS:
            continue
        if key in _IMMUTABLE_UPDATE_KEY_HINTS:
            issues.append(
                ValidationIssue(
                    path=key,
                    code="IMMUTABLE_FIELD",
                    message=f"Field '{key}' cannot be modified via 'collection update'.",
                    hint=_IMMUTABLE_UPDATE_KEY_HINTS[key],
                )
            )
            continue
        close = difflib.get_close_matches(key, sorted(KNOWN_UPDATE_TOP_LEVEL_KEYS), n=1)
        hint = (
            f"Did you mean '{close[0]}'?"
            if close
            else f"Mutable top-level keys: {', '.join(sorted(KNOWN_UPDATE_TOP_LEVEL_KEYS))}."
        )
        issues.append(
            ValidationIssue(
                path=key,
                code="UNKNOWN_FIELD",
                message=f"Unknown collection update field '{key}'.",
                hint=hint,
            )
        )

    if "description" in prepared and not isinstance(prepared["description"], str):
        issues.append(
            ValidationIssue(
                path="description",
                code="INVALID_TYPE",
                message=f"'description' must be a string, got {type(prepared['description']).__name__}.",
            )
        )

    _validate_property_descriptions_patch(prepared, issues)

    _validate_inverted_index_patch(prepared, issues)

    _validate_replication_patch(prepared, issues)

    _validate_multi_tenancy_patch(prepared, issues)

    _validate_object_ttl_patch(prepared, issues)

    _validate_default_vector_patch(prepared, issues, flag_mode=flag_mode)

    _validate_named_vectors_patch(prepared, issues, flag_mode=flag_mode)

    _validate_modules_patch(prepared, issues, available_modules)

    return prepared, issues
