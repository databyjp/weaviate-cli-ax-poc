from types import SimpleNamespace
from unittest.mock import MagicMock, call

import httpx
import pytest
from weaviate.collections.classes.tenants import Tenant, TenantActivityStatus
from weaviate.exceptions import InsufficientPermissionsError

from test.unittests.fakes import fake_collection_config
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.tenant_manager import TenantManager


def _make_tenant(activity_status: TenantActivityStatus) -> SimpleNamespace:
    return SimpleNamespace(activity_status=activity_status)


def _make_manager_and_collection(
    mock_client: MagicMock,
    *,
    collection_exists: bool = True,
    mt_enabled: bool = True,
    version: str = "1.26.0",
    collection_name: str = "TestCollection",
) -> tuple[TenantManager, MagicMock]:
    """
    Wire up mock_client and return (TenantManager, mock_collection).

    The caller can further configure mock_collection.tenants.* to suit each
    test scenario.
    """
    mock_client.collections.exists.return_value = collection_exists
    mock_client.get_meta.return_value = {"version": version}

    mock_collection = MagicMock()
    mock_collection.name = collection_name
    mock_collection.config.get.return_value = fake_collection_config(
        mt_enabled=mt_enabled
    )
    mock_client.collections.get.return_value = mock_collection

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


@pytest.mark.parametrize("version", ["1.24.9", "1.25.0"])
@pytest.mark.parametrize("observation", ["verified", "missing", "wrong-state"])
def test_create_verifies_only_new_names(mock_client, version, observation):
    manager, col = _make_manager_and_collection(mock_client, version=version)
    names = ["t1", "t2"]
    expected = [
        Tenant(name=name, activity_status=TenantActivityStatus.ACTIVE) for name in names
    ]
    col.tenants.get_by_name.return_value = None
    observed = dict(zip(names, expected, strict=True))
    if observation == "missing":
        del observed["t2"]
    elif observation == "wrong-state":
        observed["t2"] = Tenant(
            name="t2", activity_status=TenantActivityStatus.INACTIVE
        )
    if version == "1.24.9":
        col.tenants.get.return_value = {
            **observed,
            "unrelated": _make_tenant(TenantActivityStatus.INACTIVE),
        }
    else:
        col.tenants.get_by_names.return_value = observed

    if observation == "verified":
        result = manager.create_tenants("Books", ["t1", "t2", "t1"], state="active")
        assert result["tenants_created"] == 2
    else:
        with pytest.raises(CLIError) as exc:
            manager.create_tenants("Books", ["t1", "t2", "t1"], state="active")
        assert (exc.value.code, exc.value.exit_code) == ("TENANT_CREATE_UNVERIFIED", 1)
    col.tenants.create.assert_called_once_with(expected)
    assert col.tenants.get_by_name.call_args_list == [call("t1"), call("t2")]
    if version == "1.24.9":
        col.tenants.get.assert_called_once_with()
        col.tenants.get_by_names.assert_not_called()
    else:
        col.tenants.get.assert_not_called()
        col.tenants.get_by_names.assert_called_once_with(names)


@pytest.mark.parametrize("version", ["1.24.9", "1.25.0"])
@pytest.mark.parametrize("observation", ["verified", "missing", "wrong-state"])
def test_update_verifies_only_requested_names(mock_client, version, observation):
    manager, col = _make_manager_and_collection(mock_client, version=version)
    names = ["t1", "t2"]
    before = [
        Tenant(name=n, activity_status=TenantActivityStatus.INACTIVE) for n in names
    ]
    expected = [
        Tenant(name=n, activity_status=TenantActivityStatus.ACTIVE) for n in names
    ]
    after = [
        expected[0],
        {"verified": expected[1], "missing": None, "wrong-state": before[1]}[
            observation
        ],
    ]
    if version == "1.24.9":
        col.tenants.get_by_name.side_effect = {t.name: t for t in before}.get
        col.tenants.get.return_value = {
            "unrelated": before[0],
            **{t.name: t for t in after if t},
        }
    else:
        col.tenants.get_by_name.side_effect = lambda name: (
            {t.name: t for t in after if t}
            if col.tenants.update.called
            else {t.name: t for t in before}
        ).get(name)

    if observation == "verified":
        result = manager.update_tenants("Books", ["t1", "t2", "t1"], state="active")
        assert result["tenants_updated"] == 2
    else:
        with pytest.raises(CLIError) as exc:
            manager.update_tenants("Books", ["t1", "t2", "t1"], state="active")
        assert (exc.value.code, exc.value.exit_code) == ("TENANT_UPDATE_UNVERIFIED", 1)
    col.tenants.update.assert_called_once_with(expected)
    _assert_named_checks(col, version)


@pytest.mark.parametrize("version", ["1.24.9", "1.25.0"])
@pytest.mark.parametrize("verified", [True, False])
def test_delete_verifies_only_requested_names(mock_client, version, verified):
    manager, col = _make_manager_and_collection(mock_client, version=version)
    before = [
        Tenant(name=n, activity_status=TenantActivityStatus.ACTIVE)
        for n in ["t1", "t2"]
    ]
    if version == "1.24.9":
        col.tenants.get_by_name.side_effect = {t.name: t for t in before}.get
        col.tenants.get.return_value = {"unrelated": before[0]}
        if not verified:
            col.tenants.get.return_value["t2"] = before[1]
    else:
        col.tenants.get_by_name.side_effect = lambda name: (
            {t.name: t for t in before}
            if not col.tenants.remove.called
            else {}
            if verified
            else {"t2": before[1]}
        ).get(name)

    if verified:
        result = manager.delete_tenants("Books", ["t1", "t2", "t1"])
        assert result["tenants_deleted"] == 2
    else:
        with pytest.raises(CLIError, match="still present: t2") as exc:
            manager.delete_tenants("Books", ["t1", "t2", "t1"])
        assert (exc.value.code, exc.value.exit_code) == ("TENANT_DELETE_UNVERIFIED", 1)
    col.tenants.remove.assert_called_once_with(["t1", "t2"])
    _assert_named_checks(col, version)


def _assert_named_checks(col, version):
    names = [call("t1"), call("t2")]
    if version == "1.24.9":
        assert col.tenants.get_by_name.call_args_list == names
        col.tenants.get.assert_called_once_with()
    else:
        assert col.tenants.get_by_name.call_args_list == names + names
        col.tenants.get.assert_not_called()
    col.tenants.get_by_names.assert_not_called()


def test_create_batches_only_missing_names(mock_client):
    manager, col = _make_manager_and_collection(mock_client)
    names = ["a", "b", "c"]
    expected = [
        Tenant(name=n, activity_status=TenantActivityStatus.ACTIVE) for n in names
    ]
    col.tenants.get_by_name.return_value = None
    col.tenants.get_by_names.return_value = dict(zip(names, expected, strict=True))
    manager.create_tenants("Books", names, tenant_batch_size=2, state="active")
    assert [c.args[0] for c in col.tenants.create.call_args_list] == [
        expected[:2],
        expected[2:],
    ]


def test_happy_path_all_tenants_result(mock_client: MagicMock) -> None:
    """get_tenants returns tenant rows and summary counts."""
    manager, mock_collection = _make_manager_and_collection(mock_client)

    active_tenant = _make_tenant(TenantActivityStatus.ACTIVE)
    inactive_tenant = _make_tenant(TenantActivityStatus.INACTIVE)

    tenants = {
        "Tenant-0": active_tenant,
        "Tenant-1": inactive_tenant,
    }
    mock_collection.tenants.get.return_value = tenants

    result = manager.get_tenants(
        collection="TestCollection",
        tenant_id=None,
    )

    assert result["tenants"] == [
        {"name": name, "activity_status": tenant.activity_status.value}
        for name, tenant in tenants.items()
    ]

    assert result["summary"]["total"] == 2
    assert result["summary"]["active"] == 1
    assert result["summary"]["inactive"] == 1
    assert len(result["tenants"]) == 2


def test_happy_path_all_tenants_verbose_text_output(
    mock_client: MagicMock, mock_target, invoke_cli
) -> None:
    """get_tenants with verbose=True prints per-tenant rows."""
    _, mock_collection = _make_manager_and_collection(mock_client)

    t = _make_tenant(TenantActivityStatus.ACTIVE)
    mock_collection.tenants.get.return_value = {"Tenant-0": t}

    result = invoke_cli("--no-json tenant list --collection TestCollection --verbose")

    assert result.exit_code == 0 and result.stderr == ""
    out = result.stdout
    assert "Tenant-0" in out
    assert "ACTIVE" in out


def test_happy_path_all_tenants_summary_text_output(
    mock_client: MagicMock, mock_target, invoke_cli
) -> None:
    """get_tenants with verbose=False prints the summary row."""
    _, mock_collection = _make_manager_and_collection(mock_client)

    active_tenant = _make_tenant(TenantActivityStatus.ACTIVE)
    inactive_tenant = _make_tenant(TenantActivityStatus.INACTIVE)
    offloaded_tenant = _make_tenant(TenantActivityStatus.OFFLOADED)
    mock_collection.tenants.get.return_value = {
        "Tenant-0": active_tenant,
        "Tenant-1": inactive_tenant,
        "Tenant-2": offloaded_tenant,
    }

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
    manager, mock_collection = _make_manager_and_collection(mock_client)

    t = _make_tenant(TenantActivityStatus.ACTIVE)
    mock_collection.tenants.get_by_name.return_value = t

    result = manager.get_tenants(
        collection="TestCollection",
        tenant_id="Tenant-5",
    )

    mock_collection.tenants.get_by_name.assert_called_once_with("Tenant-5")
    assert result["tenants"][0]["name"] == "Tenant-5"


@pytest.mark.parametrize("operation", ["update", "delete"])
def test_missing_name_refuses_entire_mutation(mock_client, operation):
    manager, collection = _make_manager_and_collection(mock_client)
    collection.tenants.get_by_name.side_effect = {
        "visible": _make_tenant(TenantActivityStatus.ACTIVE)
    }.get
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
    manager, collection = _make_manager_and_collection(mock_client)
    collection.tenants.get_by_name.side_effect = lambda name: _make_tenant(
        TenantActivityStatus.OFFLOADING
        if collection.tenants.update.called
        else TenantActivityStatus.ACTIVE
    )
    result = manager.update_tenants(
        collection="Books", tenants=["a", "a"], state="offloaded"
    )
    assert result["status"] == "pending"
    assert result["pending"] == {"a": "OFFLOADING"}
    assert result["tenants_updated"] == 0
    collection.tenants.update.assert_called_once_with(
        [Tenant(name="a", activity_status=TenantActivityStatus.OFFLOADED)]
    )


def test_create_tenants_checks_unique_names_without_full_scan(
    mock_client: MagicMock,
) -> None:
    manager, mock_collection = _make_manager_and_collection(mock_client)
    existing_t = _make_tenant(TenantActivityStatus.ACTIVE)
    new_t = _make_tenant(TenantActivityStatus.ACTIVE)
    mock_collection.tenants.get_by_name.side_effect = {"t-existing": existing_t}.get
    mock_collection.tenants.get_by_names.return_value = {"t-new": new_t}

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
    manager, mock_collection = _make_manager_and_collection(mock_client)
    mock_collection.tenants.get.return_value = {
        "acme-1": _make_tenant(TenantActivityStatus.ACTIVE),
        "acme-2": _make_tenant(TenantActivityStatus.OFFLOADING),
        "acme-3": _make_tenant(TenantActivityStatus.OFFLOADING),
        "beta-1": _make_tenant(TenantActivityStatus.ONLOADING),
    }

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
    manager, mock_collection = _make_manager_and_collection(mock_client)
    mock_collection.tenants.get_by_name.side_effect = {
        "t1": _make_tenant(TenantActivityStatus.ACTIVE),
        "t2": _make_tenant(TenantActivityStatus.ONLOADING),
    }.get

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


def test_tenant_list_filters_multi_get_and_delete_yes_cli(invoke_json, mock_target):
    _, col = _make_manager_and_collection(mock_target.client)
    tenants = {
        "acme-1": _make_tenant(TenantActivityStatus.ACTIVE),
        "acme-2": _make_tenant(TenantActivityStatus.OFFLOADING),
        "beta-1": _make_tenant(TenantActivityStatus.ONLOADING),
    }
    col.tenants.get.return_value = tenants
    col.tenants.get_by_name.side_effect = tenants.get
    col.tenants.remove.side_effect = lambda names: [tenants.pop(n) for n in names]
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
    _, col = _make_manager_and_collection(mock_target.client)

    def lookup(name):
        if name == "denied":
            raise InsufficientPermissionsError(
                httpx.Response(403, json={"error": [{"message": "denied"}]})
            )
        return _make_tenant(TenantActivityStatus.ACTIVE)

    col.tenants.get_by_name.side_effect = lookup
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
    client.get_meta.return_value = {"version": "1.26.0"}
    tenants = client.collections.get.return_value.tenants
    expected = [
        Tenant(name=name, activity_status=TenantActivityStatus.ACTIVE)
        for name in ("a", "b")
    ]
    tenants.get_by_name.return_value = None
    tenants.get_by_names.return_value = {t.name: t for t in expected}

    invoke_json("tenant create a b --collection Books")

    client.collections.get.assert_called_once_with("Books")
    tenants.create.assert_called_once_with(expected)


def test_tenant_update_uses_requested_state(mock_target, invoke_json):
    client = mock_target.client
    client.get_meta.return_value = {"version": "1.26.0"}
    tenants = client.collections.get.return_value.tenants
    active = Tenant(name="a", activity_status=TenantActivityStatus.ACTIVE)
    inactive = Tenant(name="a", activity_status=TenantActivityStatus.INACTIVE)
    tenants.get_by_name.side_effect = (
        lambda name: inactive if tenants.update.called else active
    )

    invoke_json("tenant update a --collection Books --state cold")

    client.collections.get.assert_called_once_with("Books")
    tenants.update.assert_called_once_with([inactive])
