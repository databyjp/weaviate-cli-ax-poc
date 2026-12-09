import re
from collections.abc import Sequence
from typing import Literal, NotRequired, TypedDict

from grpc import StatusCode
from weaviate import WeaviateClient
from weaviate.collections import Collection
from weaviate.collections.classes.tenants import Tenant, TenantActivityStatus
from weaviate.exceptions import WeaviateTenantGetError

from weaviate_cli.errors import CLIError, ExitCode, grpc_failure_details

TENANT_MUTABLE_STATE_MAP: dict[str, TenantActivityStatus] = {
    "hot": TenantActivityStatus.ACTIVE,
    "active": TenantActivityStatus.ACTIVE,
    "cold": TenantActivityStatus.INACTIVE,
    "inactive": TenantActivityStatus.INACTIVE,
    "frozen": TenantActivityStatus.OFFLOADED,
    "offloaded": TenantActivityStatus.OFFLOADED,
}

TENANT_FILTER_STATE_MAP: dict[str, TenantActivityStatus] = {
    **TENANT_MUTABLE_STATE_MAP,
    "offloading": TenantActivityStatus.OFFLOADING,
    "onloading": TenantActivityStatus.ONLOADING,
}

_NORMALIZE_STATUS_MAP: dict[TenantActivityStatus, TenantActivityStatus] = {
    TenantActivityStatus.ACTIVE: TenantActivityStatus.ACTIVE,
    TenantActivityStatus.HOT: TenantActivityStatus.ACTIVE,
    TenantActivityStatus.INACTIVE: TenantActivityStatus.INACTIVE,
    TenantActivityStatus.COLD: TenantActivityStatus.INACTIVE,
    TenantActivityStatus.OFFLOADED: TenantActivityStatus.OFFLOADED,
    TenantActivityStatus.FROZEN: TenantActivityStatus.OFFLOADED,
    TenantActivityStatus.OFFLOADING: TenantActivityStatus.OFFLOADING,
    TenantActivityStatus.ONLOADING: TenantActivityStatus.ONLOADING,
}


class TenantRow(TypedDict):
    name: str
    activity_status: str


class TenantSummary(TypedDict):
    total: int
    active: int
    inactive: int
    offloaded: int
    offloading: int
    onloading: int
    returned: int
    truncated: bool
    total_unfiltered: NotRequired[int]


class TenantListData(TypedDict):
    tenants: list[TenantRow]
    summary: TenantSummary
    missing: NotRequired[list[str]]


class _TenantUpdateSuccess(TypedDict):
    status: Literal["success"]
    tenants_updated: int
    message: str


class _TenantUpdatePending(TypedDict):
    status: Literal["pending"]
    pending: dict[str, str]
    target_state: str
    tenants_updated: int
    message: str


def _normalize_activity_status(status: TenantActivityStatus) -> TenantActivityStatus:
    return _NORMALIZE_STATUS_MAP.get(status, status)


def _named_tenants(
    collection: Collection, names: list[str], *, require_all: bool = False
) -> dict[str, Tenant]:
    # The SDK batch lookup hides RBAC-denied tenants; REST get_by_name preserves a denial.
    found: dict[str, Tenant] = {}
    for name in dict.fromkeys(names):
        tenant = collection.tenants.get_by_name(name)
        if tenant is not None:
            found[name] = tenant
        elif require_all:
            raise CLIError(
                "TENANT_NOT_FOUND",
                f"Tenant '{name}' not found in collection '{collection.name}'.",
                exit_code=ExitCode.NOT_FOUND,
            )
    return found


def _list_tenants(collection: Collection) -> dict[str, Tenant]:
    try:
        return collection.tenants.get()
    except WeaviateTenantGetError as exc:
        # Forwarded reads wrap the leader's reason and append the Raft sentinel.
        reason = (
            r"could not get tenants: could not get tenants: "
            r'multi-tenancy is not enabled for class "[^"\r\n]+"'
        )
        prefix = "get tenants: failed to execute query: "
        for status, pattern in (
            (StatusCode.UNKNOWN, prefix + reason),
            (
                StatusCode.FAILED_PRECONDITION,
                prefix
                + "rpc error: code = FailedPrecondition desc = "
                + reason
                + "\nmulti-tenancy is not enabled",
            ),
        ):
            message = grpc_failure_details(exc, status)
            if message and re.fullmatch(pattern, message):
                raise CLIError(
                    "MULTI_TENANCY_DISABLED", message, exit_code=ExitCode.USAGE
                ) from exc
        raise


def _mutation_names(tenants: Sequence[str]) -> list[str]:
    if not tenants:
        raise CLIError(
            "MISSING_TENANTS",
            "At least one tenant name is required.",
            exit_code=ExitCode.USAGE,
        )
    return list(dict.fromkeys(tenants))


def _tenant_filter_state(state: str | None) -> TenantActivityStatus | None:
    target_state: TenantActivityStatus | None = None
    if state is not None:
        normalized_key = state.lower()
        if normalized_key not in TENANT_FILTER_STATE_MAP:
            valid = ", ".join(sorted(TENANT_FILTER_STATE_MAP.keys()))
            raise CLIError(
                code="INVALID_TENANT_STATE",
                message=f"Invalid tenant state filter '{state}'.",
                exit_code=ExitCode.USAGE,
                hint=f"Valid states: {valid}.",
            )
        target_state = TENANT_FILTER_STATE_MAP[normalized_key]

    return target_state


class TenantManager:
    def __init__(self, client: WeaviateClient):
        self.client = client

    def _require_mt_collection(self, collection: str | None) -> Collection:
        if not collection:
            raise CLIError(
                code="MISSING_COLLECTION",
                message="Collection name is required.",
                exit_code=ExitCode.USAGE,
            )

        if not self.client.collections.exists(collection):
            raise CLIError(
                code="COLLECTION_NOT_FOUND",
                message=f"Collection '{collection}' does not exist in Weaviate.",
                exit_code=ExitCode.NOT_FOUND,
                hint="Run 'weaviatectl collection list' to see existing collections.",
            )

        col = self.client.collections.get(collection)

        if not col.config.get().multi_tenancy_config.enabled:
            raise CLIError(
                code="MULTI_TENANCY_DISABLED",
                message=f"Collection '{col.name}' does not have multi-tenancy enabled.",
                exit_code=ExitCode.USAGE,
                hint='Enable "multiTenancyConfig": {"enabled": true} when creating the collection.',
            )

        return col

    def create_tenants(
        self,
        collection: str | None,
        tenants: Sequence[str],
        *,
        tenant_batch_size: int | None = None,
        state: str = "active",
    ) -> dict[str, str | int]:
        """Create missing named tenants in request order and verify their activity status."""
        names = _mutation_names(tenants)
        col = self._require_mt_collection(collection)
        target_status = TENANT_MUTABLE_STATE_MAP[state]
        existing = _named_tenants(col, names)
        new_tenant_names = [name for name in names if name not in existing]
        if not new_tenant_names:
            return {
                "status": "success",
                "tenants_created": 0,
                "message": f"No new tenants to create for collection '{col.name}'",
            }
        new_tenants = [
            Tenant(name=name, activity_status=target_status)
            for name in new_tenant_names
        ]

        if tenant_batch_size:
            for i in range(0, len(new_tenants), tenant_batch_size):
                batch = new_tenants[i : i + tenant_batch_size]
                col.tenants.create(batch)
        else:
            col.tenants.create(new_tenants)

        self._verify_tenant_creation(
            collection=col,
            new_tenant_names=new_tenant_names,
            expected_status=target_status,
        )

        status_label = target_status.value
        return {
            "status": "success",
            "tenants_created": len(new_tenant_names),
            "message": f"{len(new_tenant_names)} tenants added with status '{status_label}' for collection '{col.name}'",
        }

    def _verify_tenant_creation(
        self,
        collection: Collection,
        new_tenant_names: list[str],
        expected_status: TenantActivityStatus,
    ) -> None:
        """Verify all requested tenants were created with correct status."""
        # A denied row omitted by the batch lookup still fails verification.
        created_tenants = collection.tenants.get_by_names(new_tenant_names)
        missing = [name for name in new_tenant_names if name not in created_tenants]
        if missing:
            raise CLIError(
                "TENANT_CREATE_UNVERIFIED",
                f"Not all requested tenants were created. Missing: {', '.join(missing)}",
                exit_code=ExitCode.RUNTIME,
            )

        for tenant_name, tenant in created_tenants.items():
            if tenant.activity_status != expected_status:
                raise CLIError(
                    "TENANT_CREATE_UNVERIFIED",
                    f"Tenant '{tenant_name}' has status '{tenant.activity_status.value}', expected '{expected_status.value}'",
                    exit_code=ExitCode.RUNTIME,
                )

    def delete_tenants(
        self, collection: str | None, tenants: Sequence[str]
    ) -> dict[str, str | int]:
        """Delete only the requested tenants, after confirming every name exists."""
        names = _mutation_names(tenants)
        col = self._require_mt_collection(collection)
        _ = _named_tenants(col, names, require_all=True)
        col.tenants.remove(names)
        remaining = _named_tenants(col, names)
        if remaining:
            raise CLIError(
                "TENANT_DELETE_UNVERIFIED",
                f"Deletion submitted; tenants still present: {', '.join(remaining)}.",
            )

        return {
            "status": "success",
            "tenants_deleted": len(names),
            "message": f"{len(names)} tenants deleted",
        }

    def get_tenants(
        self,
        collection: str | None = None,
        tenant_id: str | None = None,
        tenant_ids: list[str] | None = None,
        state: str | None = None,
        prefix: str | None = None,
        limit: int | None = None,
    ) -> TenantListData:
        """Return displayed tenant rows, counts before limiting, and any missing requested names."""
        if not collection:
            raise CLIError(
                code="MISSING_COLLECTION",
                message="Collection name is required.",
                exit_code=ExitCode.USAGE,
            )

        if limit is not None and limit < 1:
            raise CLIError(
                code="INVALID_LIMIT",
                message="--limit must be a positive integer (>= 1).",
                exit_code=ExitCode.USAGE,
            )

        target_state = _tenant_filter_state(state)

        requested_names: list[str] = []
        if tenant_id:
            requested_names.append(tenant_id)
        if tenant_ids:
            requested_names.extend(tenant_ids)
        requested_names = list(dict.fromkeys(requested_names))

        missing_names: list[str] = []
        if requested_names:
            all_tenants = _named_tenants(
                self.client.collections.get(collection), requested_names
            )
            if not all_tenants:
                if len(requested_names) == 1:
                    msg = (
                        f"Tenant '{requested_names[0]}' not found in class {collection}"
                    )
                else:
                    msg = f"None of the requested tenants ({', '.join(requested_names)}) were found in class {collection}"
                raise CLIError(
                    code="TENANT_NOT_FOUND",
                    message=msg,
                    exit_code=ExitCode.NOT_FOUND,
                )
            missing_names = [n for n in requested_names if n not in all_tenants]
        else:
            all_tenants = _list_tenants(self.client.collections.get(collection))

        has_filter = prefix is not None or target_state is not None
        if has_filter:
            filtered = {
                name: tenant
                for name, tenant in sorted(all_tenants.items())
                if (prefix is None or name.startswith(prefix))
                and (
                    target_state is None
                    or _normalize_activity_status(tenant.activity_status)
                    == target_state
                )
            }
        elif limit is not None:
            filtered = dict(sorted(all_tenants.items()))
        else:
            filtered = all_tenants

        if limit is not None and len(filtered) > limit:
            displayed = dict(list(filtered.items())[:limit])
        else:
            displayed = filtered

        counts = {
            TenantActivityStatus.ACTIVE: 0,
            TenantActivityStatus.INACTIVE: 0,
            TenantActivityStatus.OFFLOADED: 0,
            TenantActivityStatus.OFFLOADING: 0,
            TenantActivityStatus.ONLOADING: 0,
        }
        for tenant in filtered.values():
            norm = _normalize_activity_status(tenant.activity_status)
            if norm in counts:
                counts[norm] += 1

        truncated = len(displayed) < len(filtered)

        tenants_data: list[TenantRow] = [
            {"name": name, "activity_status": tenant.activity_status.value}
            for name, tenant in displayed.items()
        ]
        summary: TenantSummary = {
            "total": len(filtered),
            "active": counts[TenantActivityStatus.ACTIVE],
            "inactive": counts[TenantActivityStatus.INACTIVE],
            "offloaded": counts[TenantActivityStatus.OFFLOADED],
            "offloading": counts[TenantActivityStatus.OFFLOADING],
            "onloading": counts[TenantActivityStatus.ONLOADING],
            "returned": len(displayed),
            "truncated": truncated,
        }
        if has_filter:
            summary["total_unfiltered"] = len(all_tenants)
        payload: TenantListData = {
            "tenants": tenants_data,
            "summary": summary,
        }
        if missing_names:
            payload["missing"] = missing_names
        return payload

    def update_tenants(
        self,
        collection: str | None,
        tenants: Sequence[str],
        *,
        state: str = "active",
    ) -> _TenantUpdateSuccess | _TenantUpdatePending:
        """Update the named tenants, reporting offload/onload transitions as pending."""
        names = _mutation_names(tenants)
        col = self._require_mt_collection(collection)
        target_status = TENANT_MUTABLE_STATE_MAP[state]
        existing_tenants = _named_tenants(col, names, require_all=True)

        tenants_to_update = [
            (
                Tenant(name=name, activity_status=target_status)
                if tenant.activity_status != target_status
                else tenant
            )
            for name, tenant in existing_tenants.items()
        ]
        col.tenants.update(tenants_to_update)
        observed_tenants = _named_tenants(col, names)
        if existing_tenants.keys() != observed_tenants.keys():
            raise CLIError(
                "TENANT_UPDATE_UNVERIFIED",
                "Update submitted; not all requested tenants could be verified.",
            )
        pending = {}
        for name, tenant in observed_tenants.items():
            observed = _normalize_activity_status(tenant.activity_status)
            if (
                observed == TenantActivityStatus.OFFLOADING
                and target_status == TenantActivityStatus.OFFLOADED
            ) or (
                observed == TenantActivityStatus.ONLOADING
                and target_status
                in {TenantActivityStatus.ACTIVE, TenantActivityStatus.INACTIVE}
            ):
                pending[name] = observed.value
            elif observed != target_status:
                raise CLIError(
                    "TENANT_UPDATE_UNVERIFIED",
                    f"Tenant '{tenant.name}' has activity status '{tenant.activity_status.value}', but expected '{target_status.value}'",
                    exit_code=ExitCode.RUNTIME,
                )
        if pending:
            return {
                "status": "pending",
                "pending": pending,
                "target_state": target_status.value,
                "tenants_updated": len(observed_tenants) - len(pending),
                "message": f"Update submitted; {len(pending)} tenant(s) transitioning to {target_status.value}.",
            }
        status_label = target_status.value
        return {
            "status": "success",
            "tenants_updated": len(observed_tenants),
            "message": f"{len(observed_tenants)} tenants updated with tenant status '{status_label}' for class '{col.name}'.",
        }
