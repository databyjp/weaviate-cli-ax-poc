"""Translate validated collection settings to Weaviate SDK objects."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import weaviate.classes.config as wvc
from pydantic import BaseModel
from weaviate.collections import Collection
from weaviate.collections.classes.config_vector_index import (
    VectorFilterStrategy,
    VectorIndexConfigUpdate,
)
from weaviate.exceptions import (
    WeaviateInvalidInputError,
)

from weaviate_cli.errors import CLIError, ExitCode


def _build_property_from_spec(spec: dict[str, Any]) -> wvc.Property:
    """Convert a validated /v1/schema property dict into a weaviate Property object."""
    data_type_list = spec["dataType"]
    data_type = wvc.DataType(data_type_list[0])
    tokenization_raw = spec.get("tokenization")
    tokenization = (
        wvc.Tokenization(tokenization_raw) if tokenization_raw is not None else None
    )

    skip_vectorization = spec.get("skipVectorization")
    vectorize_property_name = spec.get("vectorizePropertyName")
    module_config = spec.get("moduleConfig")
    if isinstance(module_config, dict) and module_config:
        first_mod = next(iter(module_config.values()))
        if isinstance(first_mod, dict):
            if skip_vectorization is None and "skip" in first_mod:
                skip_vectorization = bool(first_mod["skip"])
            if vectorize_property_name is None and "vectorizePropertyName" in first_mod:
                vectorize_property_name = bool(first_mod["vectorizePropertyName"])

    nested_raw = spec.get("nestedProperties")
    nested_properties = (
        [_build_property_from_spec(np) for np in nested_raw] if nested_raw else None
    )

    text_analyzer = None
    ta_raw = spec.get("textAnalyzer")
    if isinstance(ta_raw, dict):
        text_analyzer = wvc.Configure.text_analyzer(
            ascii_fold=ta_raw.get("asciiFold"),
            ascii_fold_ignore=ta_raw.get("asciiFoldIgnore"),
            stopword_preset=ta_raw.get("stopwordPreset"),
        )

    return wvc.Property(
        name=str(spec["name"]),
        data_type=data_type,
        description=spec.get("description"),
        tokenization=tokenization,
        index_filterable=spec.get("indexFilterable"),
        index_searchable=spec.get("indexSearchable"),
        index_range_filters=spec.get("indexRangeFilters"),
        skip_vectorization=bool(skip_vectorization)
        if skip_vectorization is not None
        else False,
        vectorize_property_name=bool(vectorize_property_name)
        if vectorize_property_name is not None
        else True,
        nested_properties=nested_properties,
        text_analyzer=text_analyzer,
    )


def _build_quantizer_create(vic: dict[str, Any]) -> Any:
    """Convert a /v1/schema quantizer sub-dict into a Configure.VectorIndex.Quantizer object."""
    rq = vic.get("rq")
    if isinstance(rq, dict):
        if rq.get("enabled") is False:
            return wvc.Configure.VectorIndex.Quantizer.none()
        return wvc.Configure.VectorIndex.Quantizer.rq(
            cache=rq.get("cache"),
            bits=rq.get("bits"),
            rescore_limit=rq.get("rescoreLimit"),
            centering=rq.get("centering"),
            training_limit=rq.get("trainingLimit"),
        )

    bq = vic.get("bq")
    if isinstance(bq, dict):
        if bq.get("enabled") is False:
            return wvc.Configure.VectorIndex.Quantizer.none()
        return wvc.Configure.VectorIndex.Quantizer.bq(
            cache=bq.get("cache"),
            rescore_limit=bq.get("rescoreLimit"),
        )

    pq = vic.get("pq")
    if isinstance(pq, dict):
        if pq.get("enabled") is False:
            return wvc.Configure.VectorIndex.Quantizer.none()
        raw_encoder = pq.get("encoder")
        encoder: dict[str, Any] = raw_encoder if isinstance(raw_encoder, dict) else {}
        enc_type = encoder.get("type")
        enc_dist = encoder.get("distribution")
        return wvc.Configure.VectorIndex.Quantizer.pq(
            bit_compression=pq.get("bitCompression"),
            centroids=pq.get("centroids"),
            encoder_type=wvc.PQEncoderType(enc_type) if enc_type is not None else None,
            encoder_distribution=(
                wvc.PQEncoderDistribution(enc_dist) if enc_dist is not None else None
            ),
            segments=pq.get("segments"),
            training_limit=pq.get("trainingLimit"),
        )

    sq = vic.get("sq")
    if isinstance(sq, dict):
        if sq.get("enabled") is False:
            return wvc.Configure.VectorIndex.Quantizer.none()
        return wvc.Configure.VectorIndex.Quantizer.sq(
            cache=sq.get("cache"),
            rescore_limit=sq.get("rescoreLimit"),
            training_limit=sq.get("trainingLimit"),
        )

    return None


def _build_vector_index_create(
    index_type: str | None,
    vic: dict[str, Any] | None,
) -> Any:
    """Convert a /v1/schema vectorIndexType + vectorIndexConfig into a Configure.VectorIndex object."""
    cfg = vic or {}
    if not index_type and not cfg:
        return None

    resolved_type = (index_type or "hnsw").lower()
    distance_raw = cfg.get("distance")
    distance = wvc.VectorDistances(distance_raw) if distance_raw is not None else None
    quantizer = _build_quantizer_create(cfg)

    if resolved_type == "flat":
        return wvc.Configure.VectorIndex.flat(
            distance_metric=distance,
            vector_cache_max_objects=cfg.get("vectorCacheMaxObjects"),
            quantizer=quantizer,
        )

    if resolved_type == "hfresh":
        return wvc.Configure.VectorIndex.hfresh(
            distance_metric=distance,
            max_posting_size_kb=cfg.get("maxPostingSizeKb"),
            replicas=cfg.get("replicas"),
            search_probe=cfg.get("searchProbe"),
            quantizer=quantizer,
        )

    if resolved_type == "dynamic":
        hnsw_sub = cfg.get("hnsw")
        flat_sub = cfg.get("flat")
        return wvc.Configure.VectorIndex.dynamic(
            distance_metric=distance,
            threshold=cfg.get("threshold"),
            hnsw=(
                _build_vector_index_create("hnsw", hnsw_sub)
                if isinstance(hnsw_sub, dict)
                else None
            ),
            flat=(
                _build_vector_index_create("flat", flat_sub)
                if isinstance(flat_sub, dict)
                else None
            ),
        )

    if resolved_type == "none":
        return wvc.Configure.VectorIndex.none()

    filter_strategy_raw = cfg.get("filterStrategy")
    filter_strategy = (
        VectorFilterStrategy(filter_strategy_raw)
        if filter_strategy_raw is not None
        else None
    )
    return wvc.Configure.VectorIndex.hnsw(
        cleanup_interval_seconds=cfg.get("cleanupIntervalSeconds"),
        distance_metric=distance,
        dynamic_ef_factor=cfg.get("dynamicEfFactor"),
        dynamic_ef_max=cfg.get("dynamicEfMax"),
        dynamic_ef_min=cfg.get("dynamicEfMin"),
        ef=cfg.get("ef"),
        ef_construction=cfg.get("efConstruction"),
        filter_strategy=filter_strategy,
        flat_search_cutoff=cfg.get("flatSearchCutoff"),
        max_connections=cfg.get("maxConnections"),
        vector_cache_max_objects=cfg.get("vectorCacheMaxObjects"),
        quantizer=quantizer,
    )


def build_vector_configs(
    definitions: Iterable[tuple[str, dict[str, Any]]],
) -> list[wvc.VectorConfigCreate]:
    """Build named-vector SDK configs offline, identifying the vector rejected by the SDK."""
    configs = []
    for name, definition in definitions:
        try:
            configs.append(_build_vector_config_create(name, definition))
        except (ValueError, WeaviateInvalidInputError) as exc:
            raise CLIError(
                code="INVALID_VECTOR_SPEC",
                message=f"Invalid configuration for named vector '{name}': {exc}",
                exit_code=ExitCode.USAGE,
            ) from exc
    return configs


def _build_vector_config_create(
    name: str, vec_def: dict[str, Any]
) -> wvc.VectorConfigCreate:
    """Convert a validated named vector definition dict into a Configure.Vectors object."""
    vec_mod = vec_def["vectorizer"]
    mod_name, raw_mod_cfg = next(iter(vec_mod.items()))
    mod_cfg = dict(raw_mod_cfg) if isinstance(raw_mod_cfg, dict) else {}

    vic_create = _build_vector_index_create(
        vec_def.get("vectorIndexType"),
        vec_def.get("vectorIndexConfig"),
    )

    if mod_name == "none":
        return wvc.Configure.Vectors.self_provided(
            name=name,
            vector_index_config=vic_create,
        )

    source_properties = mod_cfg.pop("properties", None)
    return wvc.Configure.Vectors.custom(
        name=name,
        module_name=mod_name,
        module_config=mod_cfg or None,
        source_properties=source_properties,
        vector_index_config=vic_create,
    )


def _build_quantizer_update(vic: dict[str, Any]) -> Any:
    """Convert a quantizer update sub-dict into a Reconfigure.VectorIndex.Quantizer object."""
    rq = vic.get("rq")
    if isinstance(rq, dict):
        return wvc.Reconfigure.VectorIndex.Quantizer.rq(
            enabled=rq.get("enabled", True),
            bits=rq.get("bits"),
            rescore_limit=rq.get("rescoreLimit"),
            centering=rq.get("centering"),
            training_limit=rq.get("trainingLimit"),
        )

    bq = vic.get("bq")
    if isinstance(bq, dict):
        return wvc.Reconfigure.VectorIndex.Quantizer.bq(
            enabled=bq.get("enabled", True),
            rescore_limit=bq.get("rescoreLimit"),
        )

    pq = vic.get("pq")
    if isinstance(pq, dict):
        raw_encoder = pq.get("encoder")
        encoder: dict[str, Any] = raw_encoder if isinstance(raw_encoder, dict) else {}
        enc_type = encoder.get("type")
        enc_dist = encoder.get("distribution")
        return wvc.Reconfigure.VectorIndex.Quantizer.pq(
            enabled=pq.get("enabled", True),
            bit_compression=pq.get("bitCompression"),
            centroids=pq.get("centroids"),
            encoder_type=wvc.PQEncoderType(enc_type) if enc_type is not None else None,
            encoder_distribution=(
                wvc.PQEncoderDistribution(enc_dist) if enc_dist is not None else None
            ),
            segments=pq.get("segments"),
            training_limit=pq.get("trainingLimit"),
        )

    sq = vic.get("sq")
    if isinstance(sq, dict):
        return wvc.Reconfigure.VectorIndex.Quantizer.sq(
            enabled=sq.get("enabled", True),
            rescore_limit=sq.get("rescoreLimit"),
            training_limit=sq.get("trainingLimit"),
        )

    return None


def _build_vector_index_update(resolved_type: str, vic: dict[str, Any]) -> Any:
    """Build the SDK update for the index type used to validate this patch."""
    quantizer = _build_quantizer_update(vic)

    if resolved_type == "flat":
        return wvc.Reconfigure.VectorIndex.flat(
            vector_cache_max_objects=vic.get("vectorCacheMaxObjects"),
            quantizer=quantizer,
        )

    if resolved_type == "hfresh":
        return wvc.Reconfigure.VectorIndex.hfresh(
            max_posting_size_kb=vic.get("maxPostingSizeKb"),
            search_probe=vic.get("searchProbe"),
            quantizer=quantizer,
        )

    if resolved_type == "dynamic":
        hnsw_sub = vic.get("hnsw")
        flat_sub = vic.get("flat")
        return wvc.Reconfigure.VectorIndex.dynamic(
            threshold=vic.get("threshold"),
            hnsw=(
                _build_vector_index_update("hnsw", hnsw_sub)
                if isinstance(hnsw_sub, dict)
                else None
            ),
            flat=(
                _build_vector_index_update("flat", flat_sub)
                if isinstance(flat_sub, dict)
                else None
            ),
            quantizer=quantizer,
        )

    filter_strategy_raw = vic.get("filterStrategy")
    filter_strategy = (
        VectorFilterStrategy(filter_strategy_raw)
        if filter_strategy_raw is not None
        else None
    )
    return wvc.Reconfigure.VectorIndex.hnsw(
        dynamic_ef_factor=vic.get("dynamicEfFactor"),
        dynamic_ef_min=vic.get("dynamicEfMin"),
        dynamic_ef_max=vic.get("dynamicEfMax"),
        ef=vic.get("ef"),
        flat_search_cutoff=vic.get("flatSearchCutoff"),
        filter_strategy=filter_strategy,
        vector_cache_max_objects=vic.get("vectorCacheMaxObjects"),
        quantizer=quantizer,
    )


@dataclass
class PreparedUpdate:
    """SDK update arguments resolved against a collection's current configuration."""

    collection: Collection
    arguments: dict[str, Any]
    warnings: list[str]

    def preview(self) -> dict[str, Any]:
        """Describe the effective SDK settings, including inferred named-vector targets."""

        def serialize(value: Any) -> Any:
            if isinstance(value, BaseModel):
                # SDK update models exclude quantizers from model_dump even though
                # config.update merges them into the schema. Include their actual type.
                result = (
                    {"vectorIndexType": value.vector_index_type().value}
                    if isinstance(value, VectorIndexConfigUpdate)
                    else {}
                )
                for field in type(value).model_fields:
                    item = getattr(value, field)
                    if item is not None:
                        key = item.quantizer_name() if field == "quantizer" else field
                        result[key] = serialize(item)
                return result
            if isinstance(value, list):
                return [serialize(item) for item in value]
            return getattr(value, "value", value)

        return {
            key: serialize(value)
            for key, value in self.arguments.items()
            if value is not None
        }

    def apply(self) -> None:
        """Submit the prepared update once."""
        self.collection.config.update(**self.arguments)
