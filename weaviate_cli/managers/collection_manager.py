"""Collection adapter translating CLI operations onto weaviate.WeaviateClient.

This module performs no stdout/stderr printing and renders no tables; it returns
structured Python dictionaries and raises typed CLIError or Weaviate SDK exceptions.
"""

from __future__ import annotations

import re
from typing import Any

from grpc import StatusCode
from weaviate.client import WeaviateClient
from weaviate.collections import Collection
from weaviate.collections.classes.config import _CollectionConfigSimple
from weaviate.connect import executor
from weaviate.connect.v4 import _ExpectedStatusCodes
from weaviate.exceptions import (
    InsufficientPermissionsError,
    MissingScopeError,
    UnexpectedStatusCodeError,
    WeaviateQueryError,
)

from weaviate_cli.errors import CLIError, ExitCode, grpc_failure_details
from weaviate_cli.specs.collection.schema import collection_name, require_name
from weaviate_cli.version import require_server_version


def _enum_str(value: object) -> str:
    return str(getattr(value, "value", value))


def _canonical_collection_name(collection: str) -> str:
    namespace, separator, name = collection.rpartition(":")
    return namespace + separator + name[:1].upper() + name[1:]


class CollectionManager:
    """Adapter for collection DDL and operational config updates."""

    def __init__(self, client: WeaviateClient) -> None:
        self.client = client

    def get_all_collections(self) -> dict[str, _CollectionConfigSimple]:
        return self.client.collections.list_all()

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
        try:
            return len(target)
        except WeaviateQueryError as exc:
            # These Aggregate failures share UNKNOWN on supported servers.
            message = grpc_failure_details(exc, StatusCode.UNKNOWN)
            if message and re.fullmatch(
                r"parse params: could not find class .+ in schema", message
            ):
                raise CLIError(
                    "COLLECTION_NOT_FOUND", message, exit_code=ExitCode.NOT_FOUND
                ) from exc
            if (
                tenant is None
                and message
                and re.fullmatch(
                    r"aggregate: class .+ has multi-tenancy enabled, but request was without tenant",
                    message,
                )
            ):
                raise CLIError(
                    "TENANT_REQUIRED",
                    message,
                    exit_code=ExitCode.USAGE,
                    hint="Pass --tenant <name> to count objects in that tenant.",
                ) from exc
            raise

    def _find_collection(self, collection: str) -> dict[str, Any] | None:
        # The typed SDK schema discards unknown fields and renames some index
        # settings. Use the authenticated SDK transport without that conversion.
        response = executor.result(
            self.client._connection.get(
                path=f"/schema/{_canonical_collection_name(collection)}",
                status_codes=_ExpectedStatusCodes(
                    ok_in=[200, 404], error="get collection schema"
                ),
            )
        )
        return None if response.status_code == 404 else response.json()

    def get_collection(self, collection: str) -> dict[str, Any]:
        """Return the native /v1/schema dict for a single collection."""
        definition = self._find_collection(collection)
        if definition is None:
            raise CLIError(
                code="COLLECTION_NOT_FOUND",
                message=f"Collection '{collection}' does not exist.",
                exit_code=ExitCode.NOT_FOUND,
                hint="Run 'weaviatectl collection list' to see existing collections.",
            )
        return definition

    def plan_create(
        self,
        spec: dict[str, Any],
        *,
        if_not_exists: bool = False,
    ) -> tuple[str, bool | None]:
        """Return the existing name or requested target, and None for existence if RBAC hides it."""
        collection = collection_name(spec)

        try:
            existing = self._find_collection(collection)
        except (InsufficientPermissionsError, MissingScopeError):
            # Caller may lack read_collections (either create-only RBAC or unauthorized).
            # Fall through to create_from_dict so the server evaluates create_collections.
            return collection, None
        except UnexpectedStatusCodeError as exc:
            if exc.status_code == 403:
                return collection, None
            raise

        if existing is None:
            return collection, False
        existing_name = existing["class"]
        if existing_name != _canonical_collection_name(collection):
            raise CLIError(
                "COLLECTION_IS_ALIAS",
                f"'{collection}' is an alias for '{existing_name}', not the requested collection.",
                exit_code=ExitCode.USAGE,
            )
        if not if_not_exists:
            raise CLIError(
                code="COLLECTION_EXISTS",
                message=f"Collection '{collection}' already exists.",
                exit_code=ExitCode.NOT_FOUND,
                hint=(
                    "Pass --if-not-exists to succeed idempotently, choose another 'class' name, "
                    f"or delete it first with 'weaviatectl collection delete {collection} --yes'."
                ),
            )

        return existing_name, True

    def create_collection(
        self, spec: dict[str, Any], *, if_not_exists: bool = False
    ) -> dict[str, Any]:
        """Create a collection unless the preflight found an idempotent match."""
        collection, exists = self.plan_create(spec, if_not_exists=if_not_exists)
        if exists:
            return {"collection": collection, "created": False, "already_exists": True}
        try:
            created = self.client.collections.create_from_dict(spec)
        except UnexpectedStatusCodeError as exc:
            if (
                if_not_exists
                and getattr(exc, "status_code", None) in (409, 422)
                and "already exists" in str(exc).lower()
            ):
                # A concurrent create may now be visible. A create-only role
                # cannot read its schema; use the canonical request name then.
                if exists is False:
                    collection, exists = self.plan_create(spec, if_not_exists=True)
                return {
                    "collection": collection
                    if exists
                    else _canonical_collection_name(collection),
                    "created": False,
                    "already_exists": True,
                }
            raise
        return {
            "collection": created.name,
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

    def add_property(
        self,
        collection: str,
        definition: dict[str, Any],
        *,
        dry_run: bool = False,
        if_not_exists: bool = False,
    ) -> dict[str, Any]:
        """Post a property definition, or preview the same addition without writing."""
        name = require_name(definition, "name", "INVALID_PROPERTY_SPEC")
        current = self._get_write_target(collection)
        exists = any(prop["name"] == name for prop in current.get("properties") or [])
        if exists and not if_not_exists:
            raise CLIError(
                "PROPERTY_EXISTS",
                f"Property '{name}' already exists in '{collection}'.",
                exit_code=ExitCode.NOT_FOUND,
            )
        result = {"collection": collection, "property": name, "already_exists": exists}
        if dry_run:
            return {**result, "definition": definition}
        if not exists:
            executor.result(
                self.client._connection.post(
                    path=f"/schema/{collection}/properties",
                    weaviate_object=definition,
                    status_codes=_ExpectedStatusCodes(
                        ok_in=200, error="Add collection property"
                    ),
                )
            )
        return {**result, "added": not exists}

    def _get_write_target(self, collection: str) -> dict[str, Any]:
        # GET also resolves aliases; do not read through one and write to another target.
        current = self.get_collection(collection)
        if current["class"] != collection:
            raise CLIError(
                "COLLECTION_IS_ALIAS",
                f"'{collection}' is not the literal collection name.",
                exit_code=ExitCode.USAGE,
            )
        return current

    def add_vector(
        self,
        collection: str,
        vectors: dict[str, Any],
        *,
        dry_run: bool = False,
        if_not_exists: bool = False,
    ) -> dict[str, Any]:
        """Add previously absent named entries to the target's raw definition."""
        definition = self._get_write_target(collection)
        if definition.get("vectorConfig") is None:
            definition["vectorConfig"] = {}
        current = definition["vectorConfig"]
        skipped = [name for name in vectors if name in current]
        if skipped and not if_not_exists:
            raise CLIError(
                "VECTOR_EXISTS",
                f"Named vector '{skipped[0]}' already exists in '{collection}'.",
                exit_code=ExitCode.NOT_FOUND,
            )
        additions = {
            name: config for name, config in vectors.items() if name not in current
        }
        current.update(additions)
        if dry_run:
            return {
                "collection": collection,
                "would_add": list(additions),
                "would_skip": skipped,
                "definition": definition,
            }
        if additions:
            self._put_definition(collection, definition)
        return {"collection": collection, "added": list(additions), "skipped": skipped}

    def _put_definition(self, collection: str, definition: dict[str, Any]) -> None:
        executor.result(
            self.client._connection.put(
                path=f"/schema/{collection}",
                weaviate_object=definition,
                status_codes=_ExpectedStatusCodes(
                    ok_in=200, error="Update collection definition"
                ),
            )
        )

    def replace_definition(
        self, collection: str, definition: dict[str, Any], *, dry_run: bool = False
    ) -> None:
        """Check the literal target, then submit the complete definition unless previewing."""
        self._get_write_target(collection)
        if not dry_run:
            self._put_definition(collection, definition)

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

    def require_deletion_target(self, collection: str) -> None:
        """Require a literal collection without listing collections or reading aliases."""
        # The schema endpoint resolves aliases; its class field names the actual target.
        if self.get_collection(collection)["class"] != collection:
            raise CLIError(
                "COLLECTION_IS_ALIAS",
                f"'{collection}' is an alias, not a collection.",
                exit_code=ExitCode.USAGE,
                hint="Use 'alias delete <alias> --yes' to remove the mapping without deleting its collection.",
            )

    def delete_collection(self, collection: str) -> dict[str, Any]:
        """Delete only a literal collection; reject aliases and missing targets."""
        self.require_deletion_target(collection)

        self.client.collections.delete(collection)
        return {"deleted": [collection], "count": 1}
