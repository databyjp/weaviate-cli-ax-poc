"""Translate CLI options into collection schema fragments without reading a cluster."""

from typing import Any

from weaviate.classes.config import ReplicationDeletionStrategy

from weaviate_cli.defaults import UpdateCollectionDefaults
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.object_ttl import ttl_patch_from_flags


def property_spec_from_flags(
    *,
    prop_name: str | None,
    data_types: tuple[str, ...],
    description: str | None,
    tokenization: str | None,
    index_filterable: bool | None,
    index_searchable: bool | None,
    index_range_filters: bool | None,
    skip_vectorization: bool | None,
    vectorize_property_name: bool | None,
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
    if skip_vectorization is not None:
        raw_spec["skipVectorization"] = skip_vectorization
    if vectorize_property_name is not None:
        raw_spec["vectorizePropertyName"] = vectorize_property_name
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


def update_patch_from_flags(
    description: str | None = UpdateCollectionDefaults.description,
    vector_index: str | None = UpdateCollectionDefaults.vector_index,
    vector_name: str | None = None,
    rq_bits: int | None = None,
    filter_strategy: str | None = None,
    training_limit: int = UpdateCollectionDefaults.training_limit,
    async_enabled: bool | None = UpdateCollectionDefaults.async_enabled,
    replication_factor: int | None = UpdateCollectionDefaults.replication_factor,
    auto_tenant_creation: bool | None = UpdateCollectionDefaults.auto_tenant_creation,
    auto_tenant_activation: bool
    | None = UpdateCollectionDefaults.auto_tenant_activation,
    replication_deletion_strategy: str
    | None = UpdateCollectionDefaults.replication_deletion_strategy,
    object_ttl_type: str = UpdateCollectionDefaults.object_ttl_type,
    object_ttl_time: int | None = UpdateCollectionDefaults.object_ttl_time,
    object_ttl_filter_expired: bool
    | None = UpdateCollectionDefaults.object_ttl_filter_expired,
    object_ttl_property_name: str
    | None = UpdateCollectionDefaults.object_ttl_property_name,
    async_replication_config: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Validate flag combinations and build index/TTL settings without a client."""
    ttl = ttl_patch_from_flags(
        object_ttl_type,
        seconds=object_ttl_time,
        property_name=object_ttl_property_name,
        filter_expired=object_ttl_filter_expired,
    )
    if async_replication_config is not None and async_enabled is False:
        raise CLIError(
            code="INVALID_REPLICATION_CONFIG",
            message="--async-replication-config cannot be used when --async-enabled is False.",
            exit_code=ExitCode.USAGE,
        )
    if rq_bits is not None and rq_bits not in (1, 4, 8):
        raise CLIError(
            code="INVALID_VECTOR_INDEX_CONFIG",
            message=f"Invalid --rq-bits value '{rq_bits}'.",
            exit_code=ExitCode.USAGE,
            hint="Use 1, 4, or 8 for rotational quantization bits.",
        )

    patch: dict[str, Any] = {}
    if description is not None:
        patch["description"] = description
    if ttl is not None:
        patch["objectTtlConfig"] = ttl
    replication: dict[str, Any] = {}
    if replication_factor is not None:
        replication["factor"] = replication_factor
    if async_enabled is not None:
        replication["asyncEnabled"] = async_enabled
    if async_replication_config is not None:
        replication["asyncConfig"] = async_replication_config
    if replication_deletion_strategy is not None:
        replication["deletionStrategy"] = ReplicationDeletionStrategy[
            replication_deletion_strategy.upper()
        ].value
    if replication:
        patch["replicationConfig"] = replication
    mt = {
        key: value
        for key, value in (
            ("autoTenantCreation", auto_tenant_creation),
            ("autoTenantActivation", auto_tenant_activation),
        )
        if value is not None
    }
    if mt:
        patch["multiTenancyConfig"] = mt
    if vector_index is None and filter_strategy is None:
        if vector_name is not None:
            raise CLIError(
                "INVALID_OPTIONS",
                "--vector-name requires --vector-index or --filter-strategy.",
                exit_code=ExitCode.USAGE,
            )
        return patch
    index_type, _, preset = (vector_index or "hnsw").partition("_")
    index: dict[str, Any] = {"vectorIndexType": index_type}
    if index_type == "hnsw" and (filter_strategy or preset in {"acorn", "pathseer"}):
        index["filterStrategy"] = (
            preset if preset in {"acorn", "pathseer"} else filter_strategy
        )
    if preset in {"pq", "sq"}:
        index[preset] = {"trainingLimit": training_limit}
    elif preset == "bq":
        index[preset] = {}
    elif preset == "rq":
        index[preset] = {"bits": rq_bits} if rq_bits is not None else {}
    if vector_name is None:
        patch["vectorIndexConfig"] = index
    else:
        patch["vectorConfig"] = {vector_name: index}
    return patch
