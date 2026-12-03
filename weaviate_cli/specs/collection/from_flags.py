"""Translate CLI options into collection schema fragments without reading a cluster."""

from typing import Any


def property_spec_from_flags(
    *,
    prop_name: str | None,
    data_types: tuple[str, ...],
    description: str | None,
    tokenization: str | None,
    index_filterable: bool | None,
    index_searchable: bool | None,
    index_range_filters: bool | None,
) -> dict[str, Any]:
    raw_spec = {}
    if prop_name is not None:
        raw_spec["name"] = prop_name
    if data_types:
        expanded_types: list[str] = []
        for entry in data_types:
            for part in entry.split(","):
                cleaned = part.strip()
                if cleaned:
                    expanded_types.append(cleaned)
        raw_spec["dataType"] = expanded_types
    if description is not None:
        raw_spec["description"] = description
    if tokenization is not None:
        raw_spec["tokenization"] = tokenization
    if index_filterable is not None:
        raw_spec["indexFilterable"] = index_filterable
    if index_searchable is not None:
        raw_spec["indexSearchable"] = index_searchable
    if index_range_filters is not None:
        raw_spec["indexRangeFilters"] = index_range_filters
    return raw_spec


def vector_add_spec_from_flags(
    *,
    vectorizer: str | None,
    source_properties: tuple[str, ...],
    vector_index: str | None,
    distance: str | None,
    quantizer: str | None,
    rq_bits: int | None,
    filter_strategy: str | None,
) -> dict[str, Any]:
    mod_name = vectorizer or "none"
    mod_cfg: dict[str, Any] = {}
    if source_properties:
        mod_cfg["properties"] = list(source_properties)
    vic: dict[str, Any] = {}
    if distance is not None:
        vic["distance"] = distance
    if filter_strategy is not None:
        vic["filterStrategy"] = filter_strategy
    if quantizer == "rq" or (quantizer is None and rq_bits is not None):
        rq_obj: dict[str, Any] = {"enabled": True}
        if rq_bits is not None:
            rq_obj["bits"] = rq_bits
        vic["rq"] = rq_obj
    elif quantizer is not None:
        vic[quantizer] = {"enabled": True}

    vec_def: dict[str, Any] = {"vectorizer": {mod_name: mod_cfg}}
    if vector_index is not None:
        vec_def["vectorIndexType"] = vector_index
    if vic:
        vec_def["vectorIndexConfig"] = vic
    return vec_def
