from __future__ import annotations

import copy
from collections.abc import Collection
from typing import Any

from weaviate_cli.errors import ValidationIssue

from .common import (
    _CLASS_NAME_RE,
    _VECTOR_NAME_RE,
    VALID_DATA_TYPES,
    VALID_DISTANCE_METRICS,
    VALID_FILTER_STRATEGIES,
    VALID_VECTOR_INDEX_TYPES,
    check_not_cli_envelope,
    validate_enabled_modules,
)
from .keys import normalize_property_keys, normalize_vector_keys
from .schema import _validate_properties

VECTOR_MODULE_HINT = ' Use {"none": {}} for bring-your-own vectors.'


def is_cross_reference_data_type(data_type: list[str]) -> bool:
    """Return True when data_type represents a Weaviate cross-reference (uppercase target class names)."""
    return bool(data_type) and all(
        dt not in VALID_DATA_TYPES and bool(_CLASS_NAME_RE.match(dt))
        for dt in data_type
    )


def validate_property_spec(
    spec: dict[str, Any],
) -> tuple[dict[str, Any], list[ValidationIssue]]:
    """Validate a single Weaviate /v1/schema property or cross-reference object."""
    prepared = copy.deepcopy(spec)
    issues: list[ValidationIssue] = []

    if not check_not_cli_envelope(
        prepared,
        issues,
        expected="a property definition",
        hint='Pass a single property object like {"name": "tags", "dataType": ["text[]"]}.',
        required_field="name",
    ):
        return prepared, issues

    normalize_property_keys(prepared, "property", issues)
    _validate_properties([prepared], path_prefix="property", issues=issues)

    # Disallow mixing primitive DataTypes and cross-reference collection targets.
    data_type = prepared.get("dataType")
    if (
        isinstance(data_type, list)
        and data_type
        and all(isinstance(d, str) for d in data_type)
    ):
        prim_entries = [d for d in data_type if d in VALID_DATA_TYPES]
        ref_entries = [
            d
            for d in data_type
            if d not in VALID_DATA_TYPES and _CLASS_NAME_RE.match(d)
        ]
        if prim_entries and ref_entries:
            issues.append(
                ValidationIssue(
                    path="property.dataType",
                    code="CONFLICTING_FIELDS",
                    message="Cannot mix primitive dataTypes and cross-reference collection targets in 'dataType'.",
                    hint='Use either a single primitive dataType (e.g. ["text"]) or one or more target collection names (e.g. ["Author"]).',
                )
            )
        elif len(prim_entries) > 1:
            issues.append(
                ValidationIssue(
                    path="property.dataType",
                    code="INVALID_VALUE",
                    message="A primitive property can only have one entry in 'dataType'.",
                    hint='Use a single primitive type like ["text"] or ["text[]"].',
                )
            )

    if ("description" in prepared and prepared["description"] is not None) and (
        not isinstance(prepared["description"], str)
    ):
        issues.append(
            ValidationIssue(
                path="property.description",
                code="INVALID_TYPE",
                message=f"'description' must be a string, got {type(prepared['description']).__name__}.",
            )
        )

    for bool_key in (
        "indexFilterable",
        "indexSearchable",
        "indexRangeFilters",
        "skipVectorization",
        "vectorizePropertyName",
    ):
        if (bool_key in prepared and prepared[bool_key] is not None) and (
            not isinstance(prepared[bool_key], bool)
        ):
            issues.append(
                ValidationIssue(
                    path=f"property.{bool_key}",
                    code="INVALID_TYPE",
                    message=f"'{bool_key}' must be a boolean, got {type(prepared[bool_key]).__name__}.",
                )
            )

    return prepared, issues


def _validate_vector_index_config_fields(
    vic: Any,
    *,
    index_type: str | None,
    path_prefix: str,
    issues: list[ValidationIssue],
) -> None:
    if not isinstance(vic, dict):
        issues.append(
            ValidationIssue(
                path=path_prefix,
                code="INVALID_TYPE",
                message=f"'{path_prefix}' must be an object, got {type(vic).__name__}.",
            )
        )
        return

    if "distance" in vic and vic["distance"] is not None:
        dist = vic["distance"]
        if not isinstance(dist, str) or dist not in VALID_DISTANCE_METRICS:
            issues.append(
                ValidationIssue(
                    path=f"{path_prefix}.distance",
                    code="INVALID_VALUE",
                    message=f"Invalid distance metric '{dist}'.",
                    hint=f"Valid values: {', '.join(sorted(VALID_DISTANCE_METRICS))}.",
                )
            )

    if "filterStrategy" in vic and vic["filterStrategy"] is not None:
        fs = vic["filterStrategy"]
        if not isinstance(fs, str) or fs not in VALID_FILTER_STRATEGIES:
            issues.append(
                ValidationIssue(
                    path=f"{path_prefix}.filterStrategy",
                    code="INVALID_VALUE",
                    message=f"Invalid filterStrategy '{fs}'.",
                    hint=f"Valid values: {', '.join(sorted(VALID_FILTER_STRATEGIES))}.",
                )
            )

    for q_key in ("bq", "pq", "sq", "rq"):
        if q_key in vic and vic[q_key] is not None and not isinstance(vic[q_key], dict):
            issues.append(
                ValidationIssue(
                    path=f"{path_prefix}.{q_key}",
                    code="INVALID_TYPE",
                    message=f"Quantizer '{q_key}' must be an object, got {type(vic[q_key]).__name__}.",
                )
            )

    rq = vic.get("rq")
    if isinstance(rq, dict) and "bits" in rq and rq["bits"] is not None:
        bits = rq["bits"]
        allowed_bits = (1,) if index_type == "hfresh" else (1, 4, 8)
        if (
            isinstance(bits, bool)
            or not isinstance(bits, int)
            or bits not in allowed_bits
        ):
            issues.append(
                ValidationIssue(
                    path=f"{path_prefix}.rq.bits",
                    code="INVALID_VALUE",
                    message=f"Invalid RQ bits value '{bits}'.",
                    hint=(
                        "HFresh requires 1-bit RQ."
                        if index_type == "hfresh"
                        else "Use 1, 4, or 8 for rotational quantization bits."
                    ),
                )
            )


def validate_vector_add_spec(
    spec: dict[str, Any],
    *,
    vector_name: str | None = None,
    available_modules: Collection[str] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[ValidationIssue]]:
    """Validate one or more named vector definitions for `collection add-vector`.

    Accepts either:
    - A single named-vector definition object when ``vector_name`` is given:
      ``{"vectorizer": {"none": {}}, "vectorIndexType": "hnsw", "vectorIndexConfig": {...}}``
    - A mapping of ``{vector_name: vector_def, ...}`` (or ``{"vectorConfig": {...}}``).
    """
    raw = copy.deepcopy(spec)
    issues: list[ValidationIssue] = []

    if not check_not_cli_envelope(
        raw,
        issues,
        expected="a vector definition",
        hint='Pass a vector map like {"title_vec": {"vectorizer": {"none": {}}}}.',
    ):
        return {}, issues

    if vector_name is not None:
        vectors_map: dict[str, Any] = {vector_name: raw}
    elif set(raw.keys()) == {"vectorConfig"} and isinstance(raw["vectorConfig"], dict):
        vectors_map = raw["vectorConfig"]
    else:
        vectors_map = raw

    if not vectors_map:
        issues.append(
            ValidationIssue(
                path="vectorConfig",
                code="MISSING_FIELD",
                message="At least one named vector definition is required.",
                hint='Example: {"title_vec": {"vectorizer": {"none": {}}, "vectorIndexType": "hnsw"}}.',
            )
        )
        return {}, issues

    prepared: dict[str, dict[str, Any]] = {}
    for name, vec_def in vectors_map.items():
        vec_path = f"vectorConfig.{name}"
        if not isinstance(name, str) or not _VECTOR_NAME_RE.match(name):
            issues.append(
                ValidationIssue(
                    path=vec_path,
                    code="INVALID_NAME",
                    message=f"Invalid named vector name '{name}'.",
                    hint="Vector names must start with an ASCII letter or underscore and contain only letters, digits, underscores, or hyphens.",
                )
            )
        if not isinstance(vec_def, dict):
            issues.append(
                ValidationIssue(
                    path=vec_path,
                    code="INVALID_TYPE",
                    message=f"Named vector '{name}' must be a JSON object, got {type(vec_def).__name__}.",
                    hint=(
                        f"If passing a single vector definition, pass VECTOR_NAME on the CLI "
                        f'or wrap it as {{"{name}": {{"vectorizer": {{"none": {{}}}}}}}}.'
                    ),
                )
            )
            continue

        normalize_vector_keys(vec_def, vec_path, issues)
        vec_mod = vec_def.get("vectorizer")
        if vec_mod is None:
            issues.append(
                ValidationIssue(
                    path=f"{vec_path}.vectorizer",
                    code="MISSING_FIELD",
                    message=f"Named vector '{name}' must include a 'vectorizer' object.",
                    hint='Example: "vectorizer": {"none": {}} or {"text2vec-transformers": {"properties": ["title"]}}.',
                )
            )
        elif not isinstance(vec_mod, dict) or len(vec_mod) != 1:
            hint = (
                f'Use an object keyed by module name: "vectorizer": {{"{vec_mod}": {{}}}}.'
                if isinstance(vec_mod, str)
                else 'Use an object with one module key, e.g. {"none": {}} or {"text2vec-weaviate": {}}.'
            )
            issues.append(
                ValidationIssue(
                    path=f"{vec_path}.vectorizer",
                    code="INVALID_TYPE",
                    message=f"Named vector '{name}' 'vectorizer' must be an object with exactly one module key.",
                    hint=hint,
                )
            )
        else:
            mod_name, mod_cfg = next(iter(vec_mod.items()))
            if mod_cfg is not None and not isinstance(mod_cfg, dict):
                issues.append(
                    ValidationIssue(
                        path=f"{vec_path}.vectorizer.{mod_name}",
                        code="INVALID_TYPE",
                        message=f"Vectorizer config for '{mod_name}' must be a JSON object.",
                    )
                )
            if isinstance(mod_name, str):
                validate_enabled_modules(
                    [(f"{vec_path}.vectorizer.{mod_name}", mod_name)],
                    available_modules,
                    issues,
                    hint_suffix=VECTOR_MODULE_HINT,
                )

        vit = vec_def.get("vectorIndexType")
        if vit is not None and (
            not isinstance(vit, str) or vit not in VALID_VECTOR_INDEX_TYPES
        ):
            issues.append(
                ValidationIssue(
                    path=f"{vec_path}.vectorIndexType",
                    code="INVALID_VALUE",
                    message=f"Invalid vectorIndexType '{vit}'.",
                    hint=f"Valid values: {', '.join(sorted(VALID_VECTOR_INDEX_TYPES))}.",
                )
            )

        if "vectorIndexConfig" in vec_def and vec_def["vectorIndexConfig"] is not None:
            _validate_vector_index_config_fields(
                vec_def["vectorIndexConfig"],
                index_type=vit,
                path_prefix=f"{vec_path}.vectorIndexConfig",
                issues=issues,
            )

        prepared[name] = vec_def

    return prepared, issues
