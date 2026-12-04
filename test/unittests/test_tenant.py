from collections.abc import Collection, Sequence
from unittest.mock import MagicMock, Mock, call

import httpx
import pytest
from grpc import StatusCode
from grpc.aio import AioRpcError, Metadata
from weaviate.collections.classes.tenants import Tenant
from weaviate.collections.classes.tenants import TenantActivityStatus as State
from weaviate.exceptions import InsufficientPermissionsError, WeaviateTenantGetError

from test.unittests.fakes import fake_collection_config
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.tenant_manager import TenantManager


class TenantStore:
    def __init__(
        self,
        initial: dict[str, State] | None = None,
        *,
        lost: Collection[str] = (),
        undeletable: Collection[str] = (),
        observed: dict[str, State] | None = None,
        denied: Collection[str] = (),
    ):
        self.rows: dict[str, Tenant] = {
            name: Tenant(name=name, activity_status=state)
            for name, state in (initial or {}).items()
        }
        self.lost = lost
        self.undeletable = undeletable
        self.observed = observed or {}
        self.denied = denied

    def get_by_name(self, name: str) -> Tenant | None:
        if name in self.denied:
            raise InsufficientPermissionsError(
                httpx.Response(403, json={"error": [{"message": "denied"}]})
            )
        return self.rows.get(name)

    def get(self) -> dict[str, Tenant]:
        return self.rows.copy()

    def get_by_names(self, names: Sequence[str]) -> dict[str, Tenant]:
        return {name: self.rows[name] for name in names if name in self.rows}

    def _save(self, tenant: Tenant) -> None:
        name = tenant.name
        if name in self.lost:
            self.rows.pop(name, None)
        elif name in self.observed:
            self.rows[name] = Tenant(name=name, activity_status=self.observed[name])
        else:
            self.rows[name] = tenant

    def create(self, tenants: Sequence[Tenant]) -> None:
        for tenant in tenants:
            assert tenant.name not in self.rows
            self._save(tenant)

    def update(self, tenants: Sequence[Tenant]) -> None:
        for tenant in tenants:
            assert tenant.name in self.rows
            self._save(tenant)

    def remove(self, names: Sequence[str]) -> None:
        for name in names:
            if name not in self.undeletable:
                del self.rows[name]


def _make_manager_and_collection(
    mock_client: MagicMock,
    store: TenantStore | None = None,
    *,
    collection_exists: bool = True,
    mt_enabled: bool = True,
) -> tuple[TenantManager, MagicMock]:
    mock_client.collections.exists.return_value = collection_exists

    mock_collection = mock_client.collections.get.return_value
    mock_collection.name = "TestCollection"
    mock_collection.tenants = Mock(spec_set=TenantStore, wraps=store or TenantStore())
    mock_collection.config.get.return_value = fake_collection_config(
        mt_enabled=mt_enabled
    )

    return TenantManager(mock_client), mock_collection


@pytest.mark.parametrize("operation", ["create", "update", "delete"])
@pytest.mark.parametrize("tenants", [[], None])
def test_empty_tenants_never_mutates(mock_client, operation, tenants):
    manager, col = _make_manager_and_collection(mock_client)
    with pytest.raises(CLIError) as exc:
        getattr(manager, f"{operation}_tenants")("Books", tenants)
    assert (exc.value.code, exc.value.exit_code) == ("MISSING_TENANTS", 2)
    assert not col.tenants.method_calls


@pytest.mark.parametrize("operation", ["create", "update", "delete"])
@pytest.mark.parametrize(
    "collection,exists,enabled,code,exit_code",
    [
        (None, True, True, "MISSING_COLLECTION", 2),
        ("Books", False, True, "COLLECTION_NOT_FOUND", 4),
        ("Books", True, False, "MULTI_TENANCY_DISABLED", 2),
    ],
)
def test_mutation_requires_mt_collection(
    mock_client, operation, collection, exists, enabled, code, exit_code
):
    manager, col = _make_manager_and_collection(
        mock_client, collection_exists=exists, mt_enabled=enabled
    )
    with pytest.raises(CLIError) as exc:
        getattr(manager, f"{operation}_tenants")(collection, ["t1"])
    assert (exc.value.code, exc.value.exit_code) == (code, exit_code)
    if not enabled:
        assert exc.value.hint and "multiTenancyConfig" in exc.value.hint
    assert not col.tenants.method_calls


@pytest.mark.parametrize("observation", ["verified", "missing", "wrong-state"])
def test_create_verifies_only_new_names(mock_client, observation):
    names = ["t1", "t2"]
    expected = [Tenant(name=name, activity_status=State.ACTIVE) for name in names]
    store = TenantStore(
        {"unrelated": State.INACTIVE},
        lost={"t2"} if observation == "missing" else (),
        observed={"t2": State.INACTIVE} if observation == "wrong-state" else None,
    )
    manager, col = _make_manager_and_collection(mock_client, store)

    if observation == "verified":
        result = manager.create_tenants("Books", ["t1", "t2", "t1"], state="active")
        assert result["tenants_created"] == 2
    else:
        with pytest.raises(CLIError) as exc:
            manager.create_tenants("Books", ["t1", "t2", "t1"], state="active")
        assert (exc.value.code, exc.value.exit_code) == ("TENANT_CREATE_UNVERIFIED", 1)
    col.tenants.create.assert_called_once_with(expected)
    assert col.tenants.get_by_name.call_args_list == [call("t1"), call("t2")]
    col.tenants.get.assert_not_called()
    col.tenants.get_by_names.assert_called_once_with(names)


@pytest.mark.parametrize("observation", ["verified", "missing", "wrong-state"])
def test_update_verifies_only_requested_names(mock_client, observation):
    expected = [Tenant(name=n, activity_status=State.ACTIVE) for n in ("t1", "t2")]
    store = TenantStore(
        dict.fromkeys(("t1", "t2", "unrelated"), State.INACTIVE),
        lost={"t2"} if observation == "missing" else (),
        observed={"t2": State.INACTIVE} if observation == "wrong-state" else None,
    )
    manager, col = _make_manager_and_collection(mock_client, store)

    if observation == "verified":
        result = manager.update_tenants("Books", ["t1", "t2", "t1"], state="active")
        assert result["tenants_updated"] == 2
    else:
        with pytest.raises(CLIError) as exc:
            manager.update_tenants("Books", ["t1", "t2", "t1"], state="active")
        assert (exc.value.code, exc.value.exit_code) == ("TENANT_UPDATE_UNVERIFIED", 1)
    col.tenants.update.assert_called_once_with(expected)
    _assert_named_checks(col)


@pytest.mark.parametrize("verified", [True, False])
def test_delete_verifies_only_requested_names(mock_client, verified):
    store = TenantStore(
        dict.fromkeys(("t1", "t2", "unrelated"), State.ACTIVE),
        undeletable=() if verified else {"t2"},
    )
    manager, col = _make_manager_and_collection(mock_client, store)

    if verified:
        result = manager.delete_tenants("Books", ["t1", "t2", "t1"])
        assert result["tenants_deleted"] == 2
    else:
        with pytest.raises(CLIError, match="still present: t2") as exc:
            manager.delete_tenants("Books", ["t1", "t2", "t1"])
        assert (exc.value.code, exc.value.exit_code) == ("TENANT_DELETE_UNVERIFIED", 1)
    col.tenants.remove.assert_called_once_with(["t1", "t2"])
    _assert_named_checks(col)


def _assert_named_checks(col):
    assert col.tenants.get_by_name.call_args_list == [call("t1"), call("t2")] * 2
    col.tenants.get.assert_not_called()
    col.tenants.get_by_names.assert_not_called()


def test_create_batches_only_missing_names(mock_client):
    manager, col = _make_manager_and_collection(mock_client)
    names = ["a", "b", "c"]
    expected = [Tenant(name=n, activity_status=State.ACTIVE) for n in names]
    manager.create_tenants("Books", names, tenant_batch_size=2, state="active")
    assert [c.args[0] for c in col.tenants.create.call_args_list] == [
        expected[:2],
        expected[2:],
    ]


def test_happy_path_all_tenants_result(mock_client: MagicMock) -> None:
    """get_tenants returns tenant rows and summary counts."""
    states = {"Tenant-0": State.ACTIVE, "Tenant-1": State.INACTIVE}
    manager, _ = _make_manager_and_collection(mock_client, TenantStore(states))

    result = manager.get_tenants(
        collection="TestCollection",
        tenant_id=None,
    )

    assert result["tenants"] == [
        {"name": name, "activity_status": state.value} for name, state in states.items()
    ]

    assert result["summary"]["total"] == 2
    assert result["summary"]["active"] == 1
    assert result["summary"]["inactive"] == 1
    assert len(result["tenants"]) == 2


def test_happy_path_all_tenants_verbose_text_output(
    mock_client: MagicMock, mock_target, invoke_cli
) -> None:
    """get_tenants with verbose=True prints per-tenant rows."""
    _make_manager_and_collection(mock_client, TenantStore({"Tenant-0": State.ACTIVE}))

    result = invoke_cli("--no-json tenant list --collection TestCollection --verbose")

    assert result.exit_code == 0 and result.stderr == ""
    out = result.stdout
    assert "Tenant-0" in out
    assert "ACTIVE" in out


def test_happy_path_all_tenants_summary_text_output(
    mock_client: MagicMock, mock_target, invoke_cli
) -> None:
    """get_tenants with verbose=False prints the summary row."""
    store = TenantStore(
        {
            "Tenant-0": State.ACTIVE,
            "Tenant-1": State.INACTIVE,
            "Tenant-2": State.OFFLOADED,
        }
    )
    _make_manager_and_collection(mock_client, store)

    result = invoke_cli("--no-json tenant list --collection TestCollection")

    # Summary header, data row, and compact tenant preview should be present
    assert result.exit_code == 0 and result.stderr == ""
    out = result.stdout
    assert "Number Tenants" in out
    assert "3" in out
    assert "Tenants:" in out
    assert "Tenant-0 (ACTIVE)" in out
    assert "Tenant-1 (INACTIVE)" in out
    assert "Tenant-2 (OFFLOADED)" in out


def test_with_tenant_id_found(mock_client: MagicMock) -> None:
    """get_tenants returns the single tenant when tenant_id is given and found."""
    manager, mock_collection = _make_manager_and_collection(
        mock_client, TenantStore({"Tenant-5": State.ACTIVE})
    )

    result = manager.get_tenants(
        collection="TestCollection",
        tenant_id="Tenant-5",
    )

    mock_collection.tenants.get_by_name.assert_called_once_with("Tenant-5")
    assert result["tenants"][0]["name"] == "Tenant-5"


@pytest.mark.parametrize("operation", ["update", "delete"])
def test_missing_name_refuses_entire_mutation(mock_client, operation):
    manager, collection = _make_manager_and_collection(
        mock_client, TenantStore({"visible": State.ACTIVE})
    )
    with pytest.raises(CLIError, match="missing") as exc:
        if operation == "update":
            manager.update_tenants(
                collection="Books", tenants=["visible", "missing"], state="inactive"
            )
        else:
            manager.delete_tenants(collection="Books", tenants=["visible", "missing"])
    assert exc.value.code == "TENANT_NOT_FOUND"
    collection.tenants.update.assert_not_called()
    collection.tenants.remove.assert_not_called()


def test_duplicate_names_and_pending_offload(mock_client):
    store = TenantStore({"a": State.ACTIVE}, observed={"a": State.OFFLOADING})
    manager, collection = _make_manager_and_collection(mock_client, store)
    result = manager.update_tenants(
        collection="Books", tenants=["a", "a"], state="offloaded"
    )
    assert result["status"] == "pending"
    assert result["pending"] == {"a": "OFFLOADING"}
    assert result["tenants_updated"] == 0
    collection.tenants.update.assert_called_once_with(
        [Tenant(name="a", activity_status=State.OFFLOADED)]
    )


def test_create_tenants_checks_unique_names_without_full_scan(
    mock_client: MagicMock,
) -> None:
    manager, mock_collection = _make_manager_and_collection(
        mock_client, TenantStore({"t-existing": State.ACTIVE})
    )

    result = manager.create_tenants(
        collection="TestCollection",
        tenants=["t-existing", "t-new", "t-new"],
        state="active",
    )

    mock_collection.tenants.get.assert_not_called()
    assert [c.args[0] for c in mock_collection.tenants.get_by_name.call_args_list] == [
        "t-existing",
        "t-new",
    ]
    mock_collection.tenants.get_by_names.assert_called_once_with(["t-new"])
    assert result["tenants_created"] == 1


def test_get_tenants_filters_state_prefix_limit_and_transitional_counts(
    mock_client: MagicMock,
) -> None:
    store = TenantStore(
        {
            "acme-1": State.ACTIVE,
            "acme-2": State.OFFLOADING,
            "acme-3": State.OFFLOADING,
            "beta-1": State.ONLOADING,
        }
    )
    manager, _ = _make_manager_and_collection(mock_client, store)

    result = manager.get_tenants(
        collection="TestCollection",
        prefix="acme-",
        state="offloading",
        limit=1,
    )

    assert result["tenants"] == [{"name": "acme-2", "activity_status": "OFFLOADING"}]
    assert result["summary"]["total"] == 2
    assert result["summary"]["offloading"] == 2
    assert result["summary"]["onloading"] == 0
    assert result["summary"]["returned"] == 1
    assert result["summary"]["truncated"] is True
    assert result["summary"]["total_unfiltered"] == 4


def test_get_tenants_multiple_ids_reports_missing_and_not_found(
    mock_client: MagicMock,
) -> None:
    store = TenantStore({"t1": State.ACTIVE, "t2": State.ONLOADING})
    manager, _ = _make_manager_and_collection(mock_client, store)

    result = manager.get_tenants(
        collection="TestCollection",
        tenant_ids=["t1", "t2", "t3"],
    )
    assert [t["name"] for t in result["tenants"]] == ["t1", "t2"]
    assert result["summary"]["onloading"] == 1
    assert result["missing"] == ["t3"]

    with pytest.raises(CLIError) as exc_info:
        manager.get_tenants(
            collection="TestCollection",
            tenant_ids=["missing-1", "missing-2"],
        )
    assert exc_info.value.code == "TENANT_NOT_FOUND"
    assert exc_info.value.exit_code == ExitCode.NOT_FOUND


@pytest.mark.parametrize(
    "action,options", [("create", []), ("update", ["--state", "cold"]), ("delete", [])]
)
def test_tenant_commands_require_explicit_names(
    action, options, invoke_json, mock_target
):
    invoke_json(["tenant", action, "--collection", "Docs", *options], expect_exit=2)
    mock_target.config.get_client.assert_not_called()


@pytest.mark.parametrize(
    "status,message,code,exit_code",
    [
        pytest.param(
            StatusCode.UNKNOWN,
            'get tenants: failed to execute query: could not get tenants: could not get tenants: multi-tenancy is not enabled for class "Docs"',
            "MULTI_TENANCY_DISABLED",
            2,
            id="leader",
        ),
        pytest.param(
            StatusCode.FAILED_PRECONDITION,
            "get tenants: failed to execute query: rpc error: code = FailedPrecondition desc = "
            'could not get tenants: could not get tenants: multi-tenancy is not enabled for class "Docs"\n'
            "multi-tenancy is not enabled",
            "MULTI_TENANCY_DISABLED",
            2,
            id="follower",
        ),
        pytest.param(
            StatusCode.FAILED_PRECONDITION,
            "get tenants: failed to execute query: rpc error: code = FailedPrecondition desc = collection is suspended",
            "RUNTIME_ERROR",
            1,
            id="other-precondition",
        ),
    ],
)
def test_tenant_list_classifies_non_mt_without_preflight(
    mock_target, invoke_json, status, message, code, exit_code
):
    error = WeaviateTenantGetError(message)
    error.__cause__ = AioRpcError(status, Metadata(), Metadata(), message)
    client = mock_target.client
    col = client.collections.get.return_value
    col.tenants.get.side_effect = error
    _, envelope = invoke_json("tenant list --collection Docs", expect_exit=exit_code)
    assert envelope["error"]["code"] == code
    assert message in envelope["error"]["message"]
    client.collections.get.assert_called_once_with("Docs")
    col.tenants.get.assert_called_once_with()
    client.collections.exists.assert_not_called()
    col.config.get.assert_not_called()
    client._connection.get.assert_not_called()


def test_tenant_list_filters_multi_get_and_delete_yes_cli(invoke_json, mock_target):
    store = TenantStore(
        {"acme-1": State.ACTIVE, "acme-2": State.OFFLOADING, "beta-1": State.ONLOADING}
    )
    _make_manager_and_collection(mock_target.client, store)
    _, listed = invoke_json(
        "tenant list --collection Docs --prefix acme- --state offloading --limit 1"
    )
    assert listed["metadata"]["command"] == "tenant list"
    assert listed["data"]["tenants"] == [
        {"name": "acme-2", "activity_status": "OFFLOADING"}
    ]
    assert (
        listed["data"]["summary"]["offloading"] == 1
        and listed["data"]["summary"]["total_unfiltered"] == 3
    )
    _, found = invoke_json("tenant get acme-1 missing --collection Docs")
    assert [t["name"] for t in found["data"]["tenants"]] == ["acme-1"] and found[
        "data"
    ]["missing"] == ["missing"]
    _, deleted = invoke_json("tenant delete acme-1 --collection Docs --yes")
    assert deleted["data"]["tenants_deleted"] == 1
    _, absent = invoke_json("tenant get acme-1 --collection Docs", expect_exit=4)
    assert absent["error"]["code"] == "TENANT_NOT_FOUND"


@pytest.mark.parametrize(
    "action,flags",
    [
        ("get", []),
        ("create", []),
        ("update", ["--state", "inactive"]),
        ("delete", ["--yes"]),
    ],
)
def test_named_tenant_denial_preserved_before_mutation(
    mock_target, invoke_json, action, flags
):
    store = TenantStore({"allowed": State.ACTIVE}, denied={"denied"})
    _, col = _make_manager_and_collection(mock_target.client, store)
    _, error = invoke_json(
        ["tenant", action, "allowed", "denied", "--collection", "Docs", *flags],
        expect_exit=3,
    )
    assert error["error"]["code"] == "FORBIDDEN"
    col.tenants.create.assert_not_called()
    col.tenants.update.assert_not_called()
    col.tenants.remove.assert_not_called()


def test_tenant_create_defaults_to_active(mock_target, invoke_json):
    client = mock_target.client
    _, collection = _make_manager_and_collection(client)
    expected = [Tenant(name=name, activity_status=State.ACTIVE) for name in ("a", "b")]

    invoke_json("tenant create a b --collection Books")

    client.collections.get.assert_called_once_with("Books")
    collection.tenants.create.assert_called_once_with(expected)


def test_tenant_update_uses_requested_state(mock_target, invoke_json):
    client = mock_target.client
    _, collection = _make_manager_and_collection(
        client, TenantStore({"a": State.ACTIVE})
    )
    inactive = Tenant(name="a", activity_status=State.INACTIVE)

    invoke_json("tenant update a --collection Books --state cold")

    client.collections.get.assert_called_once_with("Books")
    collection.tenants.update.assert_called_once_with([inactive])
