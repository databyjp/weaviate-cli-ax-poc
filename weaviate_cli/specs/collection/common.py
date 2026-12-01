from __future__ import annotations

import difflib
import json
import re
from collections.abc import Collection, Iterable
from typing import Any

import weaviate.classes.config as wvc
from weaviate.collections.classes.config_vector_index import (
    VectorFilterStrategy,
    VectorIndexType,
)

from weaviate_cli.errors import CLIError, ExitCode, ValidationIssue

_CLASS_NAME_RE = re.compile(r"^[A-Z][_0-9A-Za-z]*$")
_PROPERTY_NAME_RE = re.compile(r"^[_A-Za-z][_0-9A-Za-z]*$")
_VECTOR_NAME_RE = re.compile(r"^[A-Za-z_][0-9A-Za-z_-]*$")

VALID_DATA_TYPES: frozenset[str] = frozenset(dt.value for dt in wvc.DataType)
VALID_TOKENIZATIONS: frozenset[str] = frozenset(tok.value for tok in wvc.Tokenization)
VALID_VECTOR_INDEX_TYPES: frozenset[str] = frozenset(
    vit.value for vit in VectorIndexType
)
VALID_UPDATABLE_VECTOR_INDEX_TYPES: frozenset[str] = frozenset(
    {"hnsw", "flat", "hfresh", "dynamic"}
)
VALID_DISTANCE_METRICS: frozenset[str] = frozenset(
    dist.value for dist in wvc.VectorDistances
)
VALID_DELETION_STRATEGIES: frozenset[str] = frozenset(
    ds.value for ds in wvc.ReplicationDeletionStrategy
)
VALID_FILTER_STRATEGIES: frozenset[str] = frozenset(
    fs.value for fs in VectorFilterStrategy
)
VALID_STOPWORDS_PRESETS: frozenset[str] = frozenset(
    sp.value for sp in wvc.StopwordsPreset
)
VALID_PQ_ENCODER_TYPES: frozenset[str] = frozenset(
    enc.value for enc in wvc.PQEncoderType
)
VALID_PQ_ENCODER_DISTRIBUTIONS: frozenset[str] = frozenset(
    dist.value for dist in wvc.PQEncoderDistribution
)


def parse_json_object(
    raw: str,
    *,
    source: str = "input",
    error_code: str = "INVALID_COLLECTION_SPEC",
    label: str = "Collection schema",
    hint: str | None = None,
) -> dict[str, Any]:
    """Parse raw JSON text into a dictionary, raising structured CLIError on syntax/type errors."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CLIError(
            code="INVALID_JSON",
            message=(
                f"Invalid JSON in {source} at line {exc.lineno}, column {exc.colno}: "
                f"{exc.msg}."
            ),
            exit_code=ExitCode.USAGE,
            hint=hint,
        ) from exc

    if not isinstance(parsed, dict):
        raise CLIError(
            code=error_code,
            message=f"{label} in {source} must be a JSON object.",
            exit_code=ExitCode.USAGE,
            hint=hint,
        )

    return parsed


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_allowed_keys(
    mapping: dict[str, Any],
    *,
    allowed_keys: frozenset[str],
    immutable_hints: dict[str, str] | None = None,
    path_prefix: str,
    issues: list[ValidationIssue],
) -> None:
    """Reject immutable and unknown nested keys so update patches never silently drop settings."""
    imm = immutable_hints or {}
    for key in mapping:
        if key in allowed_keys:
            continue
        full_path = f"{path_prefix}.{key}" if path_prefix else key
        if key in imm:
            issues.append(
                ValidationIssue(
                    path=full_path,
                    code="IMMUTABLE_FIELD",
                    message=f"Field '{full_path}' cannot be modified via 'collection update'.",
                    hint=imm[key],
                )
            )
            continue
        close = difflib.get_close_matches(key, sorted(allowed_keys), n=1)
        hint = (
            f"Did you mean '{close[0]}'?"
            if close
            else f"Supported update fields: {', '.join(sorted(allowed_keys))}."
        )
        issues.append(
            ValidationIssue(
                path=full_path,
                code="UNKNOWN_FIELD",
                message=f"Unsupported or unknown update field '{full_path}'.",
                hint=hint,
            )
        )


def check_not_cli_envelope(
    spec: dict[str, Any],
    issues: list[ValidationIssue],
    *,
    expected: str,
    hint: str,
    required_field: str | None = None,
) -> bool:
    """Reject wrapped input, retaining each resource's envelope detection rule."""
    data = spec.get("data")
    if not isinstance(data, dict):
        return True
    if required_field is not None:
        wrapped = required_field not in spec and required_field in data
    else:
        wrapped = "error" in spec and "metadata" in spec
    if wrapped:
        issues.append(
            ValidationIssue(
                path="data",
                code="UNEXPECTED_ENVELOPE",
                message=f"Input looks like a CLI JSON response envelope rather than {expected}.",
                hint=hint,
            )
        )
    return not wrapped


def validate_enabled_modules(
    references: Iterable[tuple[str, str]],
    available_modules: Collection[str] | None,
    issues: list[ValidationIssue],
    *,
    hint_suffix: str = "",
) -> None:
    """Append compatibility issues only when the server supplied a module list."""
    if available_modules is None:
        return
    enabled = set(available_modules)
    available = ", ".join(sorted(enabled)) or "none"
    for path, name in references:
        if name and name != "none" and name not in enabled:
            issues.append(
                ValidationIssue(
                    path=path,
                    code="MODULE_NOT_ENABLED",
                    message=f"Module '{name}' is not enabled on this Weaviate cluster.",
                    hint=f"Available modules on this cluster: {available}.{hint_suffix}",
                )
            )
