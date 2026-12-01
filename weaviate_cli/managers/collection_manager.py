"""Collection adapter translating CLI operations onto weaviate.WeaviateClient.

This module performs no stdout/stderr printing and renders no tables; it returns
structured Python dictionaries and raises typed CLIError or Weaviate SDK exceptions.
"""

from __future__ import annotations

from typing import Any

import weaviate.classes.config as wvc
from weaviate.client import WeaviateClient
from weaviate.collections import Collection
from weaviate.collections.classes.config import _CollectionConfigSimple
from weaviate.connect import executor
from weaviate.connect.v4 import _ExpectedStatusCodes
from weaviate.exceptions import (
    InsufficientPermissionsError,
    MissingScopeError,
    UnexpectedStatusCodeError,
)

from weaviate_cli.errors import CLIError, ExitCode, ValidationIssue
from weaviate_cli.managers.collection_sdk import (
    PreparedUpdate,
    _build_property_from_spec,
    _build_vector_index_update,
    build_vector_configs,
)
from weaviate_cli.managers.object_ttl import ttl_from_patch
from weaviate_cli.specs.async_replication import (
    ASYNC_REPLICATION_CONFIG_DEPRECATED_KEYS,
    ASYNC_REPLICATION_CONFIG_REMOVED_VERSION,
)
from weaviate_cli.specs.collection import (
    is_cross_reference_data_type,
    validate_collection_update_spec,
    validate_vector_index_update_fields,
)
from weaviate_cli.specs.collection.from_flags import update_patch_from_flags
from weaviate_cli.specs.collection.patch import resolve_vector_index_type
from weaviate_cli.version import older_than_version, require_server_version


def _enum_str(value: object) -> str:
    return str(getattr(value, "value", value))


def _prepare_vector_index_update(
    collection: str,
    patch: dict[str, Any],
    *,
    live_type: str | None,
    explicit_type: str | None,
    vector_name: str | None = None,
    nested: bool = False,
    flag_mode: bool = False,
) -> Any:
    if flag_mode:
        # Flags choose an SDK preset rather than asserting the immutable server index type.
        assert explicit_type is not None
        return _build_vector_index_update(explicit_type, patch)
    named = vector_name is not None
    subject = f"Named vector '{vector_name}'" if named else f"Collection '{collection}'"
    if (
        isinstance(explicit_type, str)
        and live_type
        and explicit_type.lower() != live_type.lower()
    ):
        target = "vector" if named else "collection"
        raise CLIError(
            "INVALID_UPDATE_SPEC",
            f"{subject} uses vector index type '{live_type}', cannot update as '{explicit_type}'.",
            exit_code=ExitCode.USAGE,
            hint=f"The vector index type of an existing {target} is immutable.",
        )
    resolved = resolve_vector_index_type(explicit_type, patch, live_type)
    path = f"vectorConfig.{vector_name}" if named else "vectorIndexConfig"
    issues: list[ValidationIssue] = []
    validate_vector_index_update_fields(
        patch,
        path_prefix=f"{path}.vectorIndexConfig" if nested else path,
        issues=issues,
        index_type=resolved,
        allow_vector_index_type=not nested,
    )
    if issues:
        target = f"named vector '{vector_name}'" if named else f"'{collection}'"
        raise CLIError(
            "INVALID_UPDATE_SPEC",
            f"Vector index update validation failed for {target} ({resolved} index) with {len(issues)} issue(s).",
            exit_code=ExitCode.USAGE,
            issues=issues,
        )
    return _build_vector_index_update(resolved, patch)


def _resolve_flag_defaults(patch: dict[str, Any], current: Any) -> dict[str, Any]:
    # Flag updates historically resend live replication and tenant siblings, even for a description-only update.
    resolved = {
        **patch,
        "replicationConfig": {
            "factor": current.replication_config.factor,
            **patch.get("replicationConfig", {}),
        },
    }
    tenant = current.multi_tenancy_config
    if tenant.enabled:
        resolved["multiTenancyConfig"] = {
            "autoTenantCreation": tenant.auto_tenant_creation,
            "autoTenantActivation": tenant.auto_tenant_activation,
            **patch.get("multiTenancyConfig", {}),
        }
    return resolved


def _target_single_vector(
    collection: str, spec: dict[str, Any], current_cfg: Any
) -> dict[str, Any]:
    if "vectorIndexConfig" not in spec or current_cfg.vectorizer:
        return spec
    named = current_cfg.vector_config
    if not isinstance(named, dict) or not named:
        return spec
    if len(named) > 1:
        raise CLIError(
            "MISSING_VECTOR_NAME",
            f"Collection '{collection}' has multiple named vectors; specify --vector-name to choose which vector index to update.",
            exit_code=ExitCode.USAGE,
            hint=f"Available named vectors: {', '.join(sorted(named))}. Or use --from-json to update multiple vectors at once.",
        )
    targeted = dict(spec)
    targeted["vectorConfig"] = {next(iter(named)): targeted.pop("vectorIndexConfig")}
    return targeted


def _named_vector_updates(
    collection: str, vector_config: dict[str, Any], current_cfg: Any, *, flag_mode: bool
) -> Any:
    existing_vc = current_cfg.vector_config or {}
    vec_updates: list[Any] = []
    for vec_name, vec_patch in vector_config.items():
        if existing_vc and vec_name not in existing_vc:
            available = ", ".join(sorted(existing_vc.keys()))
            raise CLIError(
                code="VECTOR_NOT_FOUND",
                message=f"Named vector '{vec_name}' does not exist in collection '{collection}'.",
                exit_code=ExitCode.NOT_FOUND,
                hint=f"Available named vectors: {available}."
                + (
                    ""
                    if flag_mode
                    else " Use 'collection add-vector' to add a new vector."
                ),
            )
        existing_type = None
        if not flag_mode and vec_name in existing_vc:
            existing_type = _enum_str(
                existing_vc[vec_name].vector_index_config.vector_index_type()
            )
        nested = isinstance(vec_patch.get("vectorIndexConfig"), dict)
        index_update = _prepare_vector_index_update(
            collection,
            vec_patch["vectorIndexConfig"] if nested else vec_patch,
            vector_name=vec_name,
            nested=nested,
            flag_mode=flag_mode,
            live_type=existing_type,
            explicit_type=vec_patch.get("vectorIndexType"),
        )
        vec_updates.append(
            wvc.Reconfigure.Vectors.update(
                name=vec_name, vector_index_config=index_update
            )
        )
    return vec_updates[0] if len(vec_updates) == 1 else vec_updates


class CollectionManager:
    """Adapter for collection DDL and operational config updates."""

    def __init__(self, client: WeaviateClient) -> None:
        self.client = client

    def get_all_collections(self) -> dict[str, _CollectionConfigSimple]:
        return self.client.collections.list_all()

    def get_available_modules(self) -> list[str] | None:
        """Return enabled module names from /v1/meta, or None if unavailable."""
        meta = self.client.get_meta()
        if not isinstance(meta, dict):
            return None
        modules = meta.get("modules")
        if not isinstance(modules, dict):
            return None
        return sorted(str(name) for name in modules)

    def check_server_compatibility(self, spec: dict[str, Any]) -> None:
        """Reject unsupported live vector or replication settings before writing."""
        indexes = [spec.get("vectorIndexConfig") or {}]
        for vector in (spec.get("vectorConfig") or {}).values():
            indexes.append(vector.get("vectorIndexConfig", vector))
        if any(
            index.get("filterStrategy") == "pathseer"
            or (index.get("hnsw") or {}).get("filterStrategy") == "pathseer"
            for index in indexes
            if isinstance(index, dict)
        ):
            require_server_version(self.client, "1.40.0", "PathSeer")
        replication = spec.get("replicationConfig")
        if isinstance(replication, dict) and (
            "asyncEnabled" in replication or "async_enabled" in replication
        ):
            self._require_async_enabled_support()

    def _require_async_enabled_support(self) -> None:
        if not older_than_version(self.client, "1.38.0"):
            raise CLIError(
                "UNSUPPORTED_REPLICATION_SETTING",
                "Weaviate 1.38 and newer ignore the per-collection asyncEnabled setting.",
                exit_code=ExitCode.USAGE,
                hint="Remove --async-enabled or the asyncEnabled field from replicationConfig. The server controls async replication.",
            )

    def _collect_async_replication_warnings(
        self, async_replication_config: dict[str, Any] | None
    ) -> list[str]:
        warnings: list[str] = []
        if async_replication_config is not None and older_than_version(
            self.client, "1.36.0"
        ):
            warnings.append(
                "--async-replication-config requires Weaviate >= v1.36.0. "
                "The server may ignore or reject these settings."
            )

        if async_replication_config:
            removed = sorted(
                ASYNC_REPLICATION_CONFIG_DEPRECATED_KEYS & set(async_replication_config)
            )
            if removed and not older_than_version(
                self.client, ASYNC_REPLICATION_CONFIG_REMOVED_VERSION
            ):
                warnings.append(
                    f"{', '.join(removed)} removed from the Weaviate server schema in "
                    f"v{ASYNC_REPLICATION_CONFIG_REMOVED_VERSION}. "
                    "This server will ignore these settings."
                )
        return warnings

    def list_collections(self) -> list[dict[str, Any]]:
        """Return a schema inventory without querying objects or tenants."""
        collections = self.client.collections.list_all(simple=False)
        rows: list[dict[str, Any]] = []
        for col_name, schema in collections.items():
            vectorizer = "None"
            vector_index_type = "None"
            named_vectors = False

            if schema.vector_config and not schema.vectorizer:
                named_vectors = True
                first_vec = next(iter(schema.vector_config.values()))
                vectorizer = _enum_str(first_vec.vectorizer.vectorizer)
                if not schema.vector_index_type:
                    vector_index_type = _enum_str(
                        first_vec.vector_index_config.vector_index_type()
                    )
                else:
                    vector_index_type = _enum_str(schema.vector_index_type)
            else:
                if schema.vectorizer:
                    vectorizer = _enum_str(schema.vectorizer)
                if schema.vector_index_type:
                    vector_index_type = _enum_str(schema.vector_index_type)

            rows.append(
                {
                    "name": col_name,
                    "multitenancy": bool(schema.multi_tenancy_config.enabled),
                    "replication_factor": schema.replication_config.factor,
                    "vector_index": vector_index_type,
                    "named_vectors": named_vectors,
                    "vectorizer": vectorizer,
                }
            )

        return rows

    def count_objects(self, collection: str, *, tenant: str | None = None) -> int:
        """Run one server-side count. Multi-tenant collections require a tenant."""
        target = self.client.collections.get(collection)
        if tenant is not None:
            target = target.with_tenant(tenant)
        return len(target)

    def get_collection(self, collection: str) -> dict[str, Any]:
        """Return the native /v1/schema dict for a single collection."""
        # The typed SDK schema discards unknown fields and renames some index
        # settings. Use the authenticated SDK transport without that conversion.
        namespace, separator, name = collection.rpartition(":")
        canonical = namespace + separator + name[:1].upper() + name[1:]
        response = executor.result(
            self.client._connection.get(
                path=f"/schema/{canonical}",
                status_codes=_ExpectedStatusCodes(
                    ok_in=[200, 404], error="get collection schema"
                ),
            )
        )
        if response.status_code == 404:
            raise CLIError(
                code="COLLECTION_NOT_FOUND",
                message=f"Collection '{collection}' does not exist.",
                exit_code=ExitCode.NOT_FOUND,
                hint="Run 'weaviatectl collection list' to see existing collections.",
            )
        return response.json()

    def plan_create(
        self,
        spec: dict[str, Any],
        *,
        if_not_exists: bool = False,
    ) -> bool | None:
        """Check for conflict without creating. Return None if RBAC conceals existence."""
        collection = spec.get("class")
        if not isinstance(collection, str) or not collection.strip():
            raise CLIError(
                code="INVALID_COLLECTION_SPEC",
                message="Collection schema must include a non-empty 'class' name.",
                exit_code=ExitCode.USAGE,
            )

        self.check_server_compatibility(spec)
        try:
            exists = self.client.collections.exists(collection)
        except (InsufficientPermissionsError, MissingScopeError):
            # Caller may lack read_collections (either create-only RBAC or unauthorized).
            # Fall through to create_from_dict so the server evaluates create_collections.
            exists = None
        except UnexpectedStatusCodeError as exc:
            if getattr(exc, "status_code", None) == 403:
                exists = None
            else:
                raise

        if exists and not if_not_exists:
            raise CLIError(
                code="COLLECTION_EXISTS",
                message=f"Collection '{collection}' already exists.",
                exit_code=ExitCode.NOT_FOUND,
                hint=(
                    "Pass --if-not-exists to succeed idempotently, provide a different NAME, "
                    f"or delete it first with 'weaviatectl collection delete {collection} --yes'."
                ),
            )

        return exists

    def create_collection(
        self, spec: dict[str, Any], *, if_not_exists: bool = False
    ) -> dict[str, Any]:
        """Create a collection unless the preflight found an idempotent match."""
        exists = self.plan_create(spec, if_not_exists=if_not_exists)
        collection = spec["class"]
        if exists:
            return {"collection": collection, "created": False, "already_exists": True}
        try:
            self.client.collections.create_from_dict(spec)
        except UnexpectedStatusCodeError as exc:
            if (
                if_not_exists
                and getattr(exc, "status_code", None) in (409, 422)
                and "already exists" in str(exc).lower()
            ):
                return {
                    "collection": collection,
                    "created": False,
                    "already_exists": True,
                }
            raise
        return {
            "collection": collection,
            "created": True,
            "already_exists": False,
        }

    def require_existing_collection(self, collection: str) -> None:
        """Check the named target, preserving read failures and distinguishing absence."""
        if not self.client.collections.exists(collection):
            raise CLIError(
                code="COLLECTION_NOT_FOUND",
                message=f"Collection '{collection}' does not exist.",
                exit_code=ExitCode.NOT_FOUND,
                hint="Run 'weaviatectl collection list' to see existing collections.",
            )

    def plan_property_addition(
        self,
        collection: str,
        prop_spec: dict[str, Any],
        *,
        if_not_exists: bool = False,
    ) -> dict[str, Any]:
        """Check the shared property/reference namespace without adding a field."""
        self.require_existing_collection(collection)

        prop_name = str(prop_spec["name"])
        data_type = list(prop_spec["dataType"])
        is_ref = is_cross_reference_data_type(data_type)
        kind = "reference" if is_ref else "property"

        col_obj: Collection = self.client.collections.get(collection)
        current_cfg = col_obj.config.get()
        existing_names = {p.name for p in (current_cfg.properties or ())} | {
            r.name for r in (current_cfg.references or ())
        }

        exists = prop_name in existing_names
        if exists and not if_not_exists:
            raise CLIError(
                code="PROPERTY_EXISTS",
                message=f"{kind.capitalize()} '{prop_name}' already exists in collection '{collection}'.",
                exit_code=ExitCode.NOT_FOUND,
                hint="Pass --if-not-exists to succeed idempotently or choose a different property name.",
            )

        return {
            "collection": collection,
            "property": prop_name,
            "kind": kind,
            "data_type": data_type,
            "already_exists": exists,
        }

    def add_property(
        self, collection: str, prop_spec: dict[str, Any], *, if_not_exists: bool = False
    ) -> dict[str, Any]:
        """Add a validated property or reference, optionally skipping an existing name."""
        plan = self.plan_property_addition(
            collection, prop_spec, if_not_exists=if_not_exists
        )
        if plan["already_exists"]:
            return {**plan, "added": False}
        col_obj = self.client.collections.get(collection)
        prop_name, data_type = plan["property"], plan["data_type"]
        if plan["kind"] == "reference":
            ref: wvc.ReferenceProperty | wvc.ReferencePropertyMultiTarget
            if len(data_type) == 1:
                ref = wvc.ReferenceProperty(
                    name=prop_name,
                    target_collection=data_type[0],
                    description=prop_spec.get("description"),
                )
            else:
                ref = wvc.ReferencePropertyMultiTarget(
                    name=prop_name,
                    target_collections=data_type,
                    description=prop_spec.get("description"),
                )
            col_obj.config.add_reference(ref)
        else:
            col_obj.config.add_property(_build_property_from_spec(prop_spec))

        return {**plan, "added": True}

    def plan_vector_addition(
        self,
        collection: str,
        vectors_spec: dict[str, dict[str, Any]],
        *,
        if_not_exists: bool = False,
    ) -> dict[str, Any]:
        """Partition requested named vectors into additions and skips, or raise on conflict."""
        self.require_existing_collection(collection)

        col_obj: Collection = self.client.collections.get(collection)
        current_cfg = col_obj.config.get()
        existing_vectors = set((current_cfg.vector_config or {}).keys())

        added_names: list[str] = []
        skipped_names: list[str] = []

        for vec_name in vectors_spec:
            if vec_name in existing_vectors:
                if if_not_exists:
                    skipped_names.append(vec_name)
                    continue
                raise CLIError(
                    code="VECTOR_EXISTS",
                    message=f"Named vector '{vec_name}' already exists in collection '{collection}'.",
                    exit_code=ExitCode.NOT_FOUND,
                    hint="Pass --if-not-exists to skip existing vectors or choose a different vector name.",
                )
            added_names.append(vec_name)

        self.check_server_compatibility(
            {"vectorConfig": {name: vectors_spec[name] for name in added_names}}
        )
        return {
            "collection": collection,
            "would_add": added_names,
            "would_skip": skipped_names,
        }

    def add_vector(
        self,
        collection: str,
        vectors_spec: dict[str, dict[str, Any]],
        *,
        if_not_exists: bool = False,
    ) -> dict[str, Any]:
        """Add the named vectors whose names are available on this collection."""
        plan = self.plan_vector_addition(
            collection, vectors_spec, if_not_exists=if_not_exists
        )
        added_names, skipped_names = plan["would_add"], plan["would_skip"]
        to_add = build_vector_configs(
            (name, vectors_spec[name]) for name in added_names
        )
        if to_add:
            self.client.collections.get(collection).config.add_vector(
                vector_config=to_add[0] if len(to_add) == 1 else to_add
            )

        return {
            "collection": collection,
            "added": added_names,
            "skipped": skipped_names,
        }

    def delete_vector(
        self,
        collection: str,
        vector_name: str,
    ) -> dict[str, Any]:
        """Drop a named vector asynchronously only on servers with the GA endpoint."""
        self.require_existing_collection(collection)
        require_server_version(self.client, "1.40.0", "Named-vector deletion")

        col_obj: Collection = self.client.collections.get(collection)
        col_obj.config.delete_vector_index(vector_name)
        return {
            "collection": collection,
            "vector": vector_name,
            "deleted": True,
            "async": True,
        }

    def delete_property_index(
        self,
        collection: str,
        property_name: str,
        index_name: str,
    ) -> dict[str, Any]:
        """Drop an inverted index (searchable, filterable, or rangeFilters) from a property."""
        index_map = {
            "searchable": "searchable",
            "filterable": "filterable",
            "range-filters": "rangeFilters",
            "rangefilters": "rangeFilters",
        }
        resolved = index_map.get(index_name.lower())
        if resolved is None:
            raise CLIError(
                code="INVALID_INDEX_TYPE",
                message=f"Invalid property index type '{index_name}'.",
                exit_code=ExitCode.USAGE,
                hint="Valid index types: searchable, filterable, range-filters.",
            )

        self.require_existing_collection(collection)

        col_obj: Collection = self.client.collections.get(collection)
        deleted = bool(
            col_obj.config.delete_property_index(
                property_name=property_name,
                index_name=resolved,  # type: ignore[arg-type]
            )
        )
        return {
            "collection": collection,
            "property": property_name,
            "index_type": resolved,
            "deleted": deleted,
        }

    def update_collection_from_spec(
        self,
        collection: str,
        spec: dict[str, Any],
    ) -> dict[str, Any]:
        """Apply a validated declarative JSON update patch to an existing collection."""
        prepared, issues = validate_collection_update_spec(spec)
        if issues:
            raise CLIError(
                "INVALID_UPDATE_SPEC",
                "Collection update patch validation failed.",
                exit_code=ExitCode.USAGE,
                issues=issues,
            )
        plan = self.prepare_update(collection, prepared)
        plan.apply()
        return {
            "collection": collection,
            "updated": True,
            "updated_fields": sorted(spec),
            "warnings": plan.warnings,
        }

    def prepare_update(
        self,
        collection: str,
        spec: dict[str, Any],
        *,
        flag_mode: bool = False,
        auto_target_single_vector: bool = False,
    ) -> PreparedUpdate:
        """Resolve a validated patch against the live schema without updating it."""
        self.check_server_compatibility(spec)
        self.require_existing_collection(collection)

        col_obj: Collection = self.client.collections.get(collection)
        current_cfg = col_obj.config.get()
        warnings: list[str] = []

        update_kwargs: dict[str, Any] = {}

        if flag_mode:
            spec = _resolve_flag_defaults(spec, current_cfg)
            update_kwargs.update(
                description=None,
                vectorizer_config=None,
                multi_tenancy_config=None,
                object_ttl_config=None,
            )
        if auto_target_single_vector:
            spec = _target_single_vector(collection, spec, current_cfg)
        if "description" in spec:
            update_kwargs["description"] = spec["description"]

        if "propertyDescriptions" in spec:
            update_kwargs["property_descriptions"] = spec["propertyDescriptions"]

        if "invertedIndexConfig" in spec and spec["invertedIndexConfig"] is not None:
            inv = spec["invertedIndexConfig"]
            bm25 = inv.get("bm25") if isinstance(inv.get("bm25"), dict) else {}
            sw = inv.get("stopwords") if isinstance(inv.get("stopwords"), dict) else {}
            preset_raw = sw.get("preset")
            update_kwargs["inverted_index_config"] = wvc.Reconfigure.inverted_index(
                bm25_b=bm25.get("b"),
                bm25_k1=bm25.get("k1"),
                cleanup_interval_seconds=inv.get("cleanupIntervalSeconds"),
                stopwords_preset=(
                    wvc.StopwordsPreset(preset_raw) if preset_raw is not None else None
                ),
                stopwords_additions=sw.get("additions"),
                stopwords_removals=sw.get("removals"),
                stopword_presets=inv.get("stopwordPresets"),
            )

        if "replicationConfig" in spec and spec["replicationConfig"] is not None:
            repl = spec["replicationConfig"]
            async_cfg = repl.get("asyncConfig")
            if isinstance(async_cfg, dict):
                warnings.extend(self._collect_async_replication_warnings(async_cfg))
            strategy_raw = repl.get("deletionStrategy")
            update_kwargs["replication_config"] = wvc.Reconfigure.replication(
                factor=repl.get("factor"),
                async_enabled=repl.get("asyncEnabled"),
                deletion_strategy=(
                    wvc.ReplicationDeletionStrategy(strategy_raw)
                    if strategy_raw is not None
                    else None
                ),
                async_config=(
                    wvc.Reconfigure.Replication.async_config(**async_cfg)
                    if isinstance(async_cfg, dict)
                    else None
                ),
            )

        if "multiTenancyConfig" in spec and spec["multiTenancyConfig"] is not None:
            if not current_cfg.multi_tenancy_config.enabled:
                raise CLIError(
                    "MULTI_TENANCY_DISABLED",
                    f"Collection '{collection}' must have multi-tenancy enabled to change tenant settings.",
                    exit_code=ExitCode.USAGE,
                )
            mt = spec["multiTenancyConfig"]
            update_kwargs["multi_tenancy_config"] = wvc.Reconfigure.multi_tenancy(
                auto_tenant_creation=mt.get("autoTenantCreation"),
                auto_tenant_activation=mt.get("autoTenantActivation"),
            )

        if (ttl_patch := spec.get("objectTtlConfig")) is not None:
            update_kwargs["object_ttl_config"] = ttl_from_patch(ttl_patch)

        if "vectorIndexConfig" in spec and spec["vectorIndexConfig"] is not None:
            vic = spec["vectorIndexConfig"]
            fallback_type = (
                _enum_str(current_cfg.vector_index_type)
                if current_cfg.vector_index_type
                else None
            )
            update_kwargs["vectorizer_config"] = _prepare_vector_index_update(
                collection,
                vic,
                flag_mode=flag_mode,
                live_type=fallback_type,
                explicit_type=vic.get("vectorIndexType"),
            )

        if spec.get("vectorConfig") is not None:
            update_kwargs["vector_config"] = _named_vector_updates(
                collection, spec["vectorConfig"], current_cfg, flag_mode=flag_mode
            )

        if "generativeConfig" in spec and spec["generativeConfig"] is not None:
            mod_name, mod_cfg = next(iter(spec["generativeConfig"].items()))
            update_kwargs["generative_config"] = wvc.Reconfigure.Generative.custom(
                module_name=mod_name,
                module_config=mod_cfg or None,
            )

        if "rerankerConfig" in spec and spec["rerankerConfig"] is not None:
            mod_name, mod_cfg = next(iter(spec["rerankerConfig"].items()))
            update_kwargs["reranker_config"] = wvc.Reconfigure.Reranker.custom(
                module_name=mod_name,
                module_config=mod_cfg or None,
            )

        return PreparedUpdate(col_obj, update_kwargs, warnings)

    def update_collection(
        self, collection: str | None = None, *args: Any, **options: Any
    ) -> dict[str, Any]:
        """Apply operational flag settings to an existing collection."""
        if not collection:
            raise CLIError(
                "MISSING_COLLECTION_NAME",
                "Collection name is required.",
                exit_code=ExitCode.USAGE,
            )
        patch = update_patch_from_flags(*args, **options)
        plan = self.prepare_update(
            collection,
            patch,
            flag_mode=True,
            auto_target_single_vector="vectorConfig" not in patch,
        )
        plan.apply()
        return {"collection": collection, "updated": True, "warnings": plan.warnings}

    def require_deletion_target(self, collection: str) -> None:
        """Require a literal collection without listing collections or reading aliases."""
        # The schema endpoint resolves aliases; its class field names the actual target.
        if self.get_collection(collection)["class"] != collection:
            raise CLIError(
                "COLLECTION_IS_ALIAS",
                f"'{collection}' is an alias, not a collection.",
                exit_code=ExitCode.USAGE,
                hint="Use 'alias delete' to remove the mapping without deleting its collection.",
            )

    def delete_collection(self, collection: str) -> dict[str, Any]:
        """Delete only a literal collection; reject aliases and missing targets."""
        self.require_deletion_target(collection)

        self.client.collections.delete(collection)
        return {"deleted": [collection], "count": 1}
