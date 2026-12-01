from unittest.mock import MagicMock, call

import pytest
from weaviate.collections.classes.tenants import Tenant, TenantActivityStatus

from weaviate_cli.errors import CLIError
from weaviate_cli.managers.tenant_manager import TenantManager

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

WEAVIATE_VERSION_GTE_1_25 = "1.26.0"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_client() -> MagicMock:
    """
    Return a plain MagicMock for the Weaviate client.

    We intentionally do NOT use spec=weaviate.WeaviateClient here because
    the spec only exposes a handful of top-level methods and does not expose
    `collections` (which is a property on the real object). Using a plain
    MagicMock lets us configure .collections.* freely, matching how
    TenantManager actually uses the client.
    """
    return MagicMock()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_tenant(activity_status: TenantActivityStatus) -> MagicMock:
    """Return a mock tenant object with the given activity_status."""
    t = MagicMock()
    t.activity_status = activity_status
    return t


def _make_manager_and_collection(
    mock_client: MagicMock,
    *,
    collection_exists: bool = True,
    mt_enabled: bool = True,
    version: str = WEAVIATE_VERSION_GTE_1_25,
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
    mock_collection.config.get.return_value = MagicMock(
        multi_tenancy_config=MagicMock(enabled=mt_enabled)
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


@pytest.mark.parametrize("version", ["1.24.9", "1.25.0", "1.30.0"])
@pytest.mark.parametrize("verified", [True, False])
def test_create_verifies_only_new_names(mock_client, version, verified):
    manager, col = _make_manager_and_collection(mock_client, version=version)
    names = ["t1", "t2"]
    expected = [
        Tenant(name=name, activity_status=TenantActivityStatus.ACTIVE) for name in names
    ]
    col.tenants.get_by_name.return_value = None
    observed = (
        dict(zip(names, expected, strict=True)) if verified else {"t1": expected[0]}
    )
    if version == "1.24.9":
        col.tenants.get.return_value = {
            **observed,
            "unrelated": _make_tenant(TenantActivityStatus.INACTIVE),
        }
    else:
        col.tenants.get_by_names.return_value = observed

    if verified:
        result = manager.create_tenants("Books", ["t1", "t2", "t1"], state="active")
        assert result["tenants_created"] == 2
    else:
        with pytest.raises(CLIError, match="Missing: t2") as exc:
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


@pytest.mark.parametrize("version", ["1.24.9", "1.25.0", "1.30.0"])
@pytest.mark.parametrize("verified", [True, False])
def test_update_verifies_only_requested_names(mock_client, version, verified):
    manager, col = _make_manager_and_collection(mock_client, version=version)
    names = ["t1", "t2"]
    before = [
        Tenant(name=n, activity_status=TenantActivityStatus.INACTIVE) for n in names
    ]
    expected = [
        Tenant(name=n, activity_status=TenantActivityStatus.ACTIVE) for n in names
    ]
    after = [expected[0], expected[1] if verified else None]
    if version == "1.24.9":
        col.tenants.get_by_name.side_effect = before
        col.tenants.get.return_value = {
            "unrelated": before[0],
            **{t.name: t for t in after if t},
        }
    else:
        col.tenants.get_by_name.side_effect = before + after

    if verified:
        result = manager.update_tenants("Books", ["t1", "t2", "t1"], state="active")
        assert result["tenants_updated"] == 2
    else:
        with pytest.raises(CLIError) as exc:
            manager.update_tenants("Books", ["t1", "t2", "t1"], state="active")
        assert (exc.value.code, exc.value.exit_code) == ("TENANT_UPDATE_UNVERIFIED", 1)
    col.tenants.update.assert_called_once_with(expected)
    _assert_named_checks(col, version)


@pytest.mark.parametrize("version", ["1.24.9", "1.25.0", "1.30.0"])
@pytest.mark.parametrize("verified", [True, False])
def test_delete_verifies_only_requested_names(mock_client, version, verified):
    manager, col = _make_manager_and_collection(mock_client, version=version)
    before = [
        Tenant(name=n, activity_status=TenantActivityStatus.ACTIVE)
        for n in ["t1", "t2"]
    ]
    if version == "1.24.9":
        col.tenants.get_by_name.side_effect = before
        col.tenants.get.return_value = {"unrelated": before[0]}
        if not verified:
            col.tenants.get.return_value["t2"] = before[1]
    else:
        col.tenants.get_by_name.side_effect = [
            *before,
            None,
            None if verified else before[1],
        ]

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


class TestGetTenants:
    def test_happy_path_all_tenants_result(self, mock_client: MagicMock) -> None:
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

        assert [row["name"] for row in result["tenants"]] == list(tenants)

        assert result["summary"]["total"] == 2
        assert result["summary"]["active"] == 1
        assert result["summary"]["inactive"] == 1
        assert len(result["tenants"]) == 2

    def test_happy_path_all_tenants_verbose_text_output(
        self, mock_client: MagicMock, cli_stdout
    ) -> None:
        """get_tenants with verbose=True prints per-tenant rows."""
        _, mock_collection = _make_manager_and_collection(mock_client)

        t = _make_tenant(TenantActivityStatus.ACTIVE)
        mock_collection.tenants.get.return_value = {"Tenant-0": t}

        out = cli_stdout(
            mock_client, "--no-json tenant list --collection TestCollection --verbose"
        )

        assert "Tenant-0" in out
        assert "ACTIVE" in out

    def test_happy_path_all_tenants_summary_text_output(
        self, mock_client: MagicMock, cli_stdout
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

        out = cli_stdout(
            mock_client, "--no-json tenant list --collection TestCollection"
        )

        # Summary header, data row, and compact tenant preview should be present
        assert "Number Tenants" in out
        assert "3" in out
        assert "Tenants:" in out
        assert "Tenant-0 (ACTIVE)" in out
        assert "Tenant-1 (INACTIVE)" in out
        assert "Tenant-2 (OFFLOADED)" in out

    def test_with_tenant_id_found(self, mock_client: MagicMock) -> None:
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

    def test_with_tenant_id_not_found_raises(self, mock_client: MagicMock) -> None:
        """get_tenants raises when tenant_id is given but not found."""
        manager, mock_collection = _make_manager_and_collection(mock_client)

        mock_collection.tenants.get_by_name.return_value = None

        with pytest.raises(Exception, match="not found"):
            manager.get_tenants(
                collection="TestCollection",
                tenant_id="NonExistentTenant",
            )

    def test_returns_tenant_rows(self, mock_client: MagicMock) -> None:
        """Return the tenant name and activity status."""
        manager, mock_collection = _make_manager_and_collection(mock_client)

        tenants = {"Tenant-0": _make_tenant(TenantActivityStatus.ACTIVE)}
        mock_collection.tenants.get.return_value = tenants

        result = manager.get_tenants(
            collection="TestCollection",
        )

        assert result["tenants"] == [{"name": "Tenant-0", "activity_status": "ACTIVE"}]


@pytest.mark.parametrize("operation", ["update", "delete"])
def test_missing_name_refuses_entire_mutation(mock_client, operation):
    manager, collection = _make_manager_and_collection(mock_client)
    collection.tenants.get_by_name.side_effect = [
        _make_tenant(TenantActivityStatus.ACTIVE),
        None,
    ]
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
    collection.tenants.get_by_name.side_effect = [
        _make_tenant(TenantActivityStatus.ACTIVE),
        _make_tenant(TenantActivityStatus.OFFLOADING),
    ]
    result = manager.update_tenants(
        collection="Books", tenants=["a", "a"], state="offloaded"
    )
    assert result["status"] == "pending"
    assert result["pending"] == {"a": "OFFLOADING"}
    assert result["tenants_updated"] == 0
    collection.tenants.update.assert_called_once_with(
        [Tenant(name="a", activity_status=TenantActivityStatus.OFFLOADED)]
    )


class TestTenantScalingAndFiltering:
    def test_create_tenants_checks_unique_names_without_full_scan(
        self, mock_client: MagicMock
    ) -> None:
        manager, mock_collection = _make_manager_and_collection(mock_client)
        existing_t = _make_tenant(TenantActivityStatus.ACTIVE)
        new_t = _make_tenant(TenantActivityStatus.ACTIVE)
        mock_collection.tenants.get_by_name.side_effect = [existing_t, None]
        mock_collection.tenants.get_by_names.return_value = {"t-new": new_t}

        result = manager.create_tenants(
            collection="TestCollection",
            tenants=["t-existing", "t-new", "t-new"],
            state="active",
        )

        mock_collection.tenants.get.assert_not_called()
        assert [
            c.args[0] for c in mock_collection.tenants.get_by_name.call_args_list
        ] == ["t-existing", "t-new"]
        mock_collection.tenants.get_by_names.assert_called_once_with(["t-new"])
        assert result["tenants_created"] == 1

    def test_get_tenants_filters_state_prefix_limit_and_transitional_counts(
        self, mock_client: MagicMock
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

        assert result["tenants"] == [
            {"name": "acme-2", "activity_status": "OFFLOADING"}
        ]
        assert result["summary"]["total"] == 2
        assert result["summary"]["offloading"] == 2
        assert result["summary"]["onloading"] == 0
        assert result["summary"]["returned"] == 1
        assert result["summary"]["truncated"] is True
        assert result["summary"]["total_unfiltered"] == 4

    def test_get_tenants_multiple_ids_reports_missing_and_not_found(
        self, mock_client: MagicMock
    ) -> None:
        from weaviate_cli.errors import CLIError, ExitCode

        manager, mock_collection = _make_manager_and_collection(mock_client)
        mock_collection.tenants.get_by_name.side_effect = [
            _make_tenant(TenantActivityStatus.ACTIVE),
            _make_tenant(TenantActivityStatus.ONLOADING),
            None,
            None,
            None,
        ]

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

    def test_delete_tenants_preserves_cli_error_not_found(
        self, mock_client: MagicMock
    ) -> None:
        from weaviate_cli.errors import CLIError, ExitCode

        manager, mock_collection = _make_manager_and_collection(mock_client)
        mock_collection.tenants.get_by_name.return_value = None

        with pytest.raises(CLIError) as exc_info:
            manager.delete_tenants(
                collection="TestCollection",
                tenants=["does-not-exist"],
            )
        assert exc_info.value.code == "TENANT_NOT_FOUND"
        assert exc_info.value.exit_code == ExitCode.NOT_FOUND


@pytest.mark.parametrize(
    "operation,observed,code",
    [
        ("create", None, "TENANT_CREATE_UNVERIFIED"),
        ("create", TenantActivityStatus.INACTIVE, "TENANT_CREATE_UNVERIFIED"),
        ("update", TenantActivityStatus.INACTIVE, "TENANT_UPDATE_UNVERIFIED"),
    ],
)
def test_mutation_verification_error(mock_client, operation, observed, code):
    manager, col = _make_manager_and_collection(mock_client)
    tenant = Tenant(name="a", activity_status=TenantActivityStatus.INACTIVE)
    with pytest.raises(CLIError) as exc:
        if operation == "create":
            col.tenants.get_by_name.return_value = None
            col.tenants.get_by_names.return_value = {"a": tenant} if observed else {}
            manager.create_tenants(collection="Books", tenants=["a"], state="active")
        else:
            col.tenants.get_by_name.return_value = tenant
            manager.update_tenants(collection="Books", tenants=["a"], state="active")
    assert (exc.value.code, exc.value.exit_code) == (code, 1)
