from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
from click.testing import CliRunner
from weaviate.exceptions import InsufficientPermissionsError

from test.unittests.conftest import _mock_config_with_client
from weaviate_cli.main import main


def test_tenant_commands_require_explicit_names(cli_runner):
    mock_config = MagicMock()
    with patch("weaviate_cli.main.ConfigManager", return_value=mock_config):
        assert (
            cli_runner.invoke(
                main, ["tenant", "create", "--collection", "Docs"]
            ).exit_code
            == 2
        )
        assert (
            cli_runner.invoke(
                main, ["tenant", "update", "--collection", "Docs", "--state", "cold"]
            ).exit_code
            == 2
        )
        assert (
            cli_runner.invoke(
                main, ["tenant", "delete", "--collection", "Docs"]
            ).exit_code
            == 2
        )


def test_tenant_list_filters_multi_get_and_delete_yes_cli(cli_runner):
    from weaviate.collections.classes.tenants import Tenant, TenantActivityStatus

    mock_client = MagicMock()
    mock_client.collections.exists.return_value = True
    mock_col = MagicMock()
    mock_col.name = "Docs"
    mock_col.config.get.return_value = MagicMock(
        multi_tenancy_config=MagicMock(enabled=True)
    )
    mock_col.tenants.get.return_value = {
        "acme-1": Tenant(name="acme-1", activity_status=TenantActivityStatus.ACTIVE),
        "acme-2": Tenant(
            name="acme-2", activity_status=TenantActivityStatus.OFFLOADING
        ),
        "beta-1": Tenant(name="beta-1", activity_status=TenantActivityStatus.ONLOADING),
    }
    active = mock_col.tenants.get.return_value["acme-1"]
    mock_client.get_meta.return_value = {"version": "1.30.0"}
    mock_col.tenants.get_by_name.side_effect = [active, None, active, None]
    mock_client.collections.get.return_value = mock_col
    mock_config = MagicMock()
    mock_config.get_client.return_value = mock_client

    with patch("weaviate_cli.main.ConfigManager", return_value=mock_config):
        res_list = cli_runner.invoke(
            main,
            [
                "tenant",
                "list",
                "--collection",
                "Docs",
                "--prefix",
                "acme-",
                "--state",
                "offloading",
                "--limit",
                "1",
            ],
        )
        assert res_list.exit_code == 0, res_list.stdout + res_list.stderr
        list_payload = json.loads(res_list.stdout)
        assert list_payload["data"]["tenants"] == [
            {"name": "acme-2", "activity_status": "OFFLOADING"}
        ]
        assert list_payload["data"]["summary"]["offloading"] == 1
        assert list_payload["data"]["summary"]["total_unfiltered"] == 3

        res_get = cli_runner.invoke(
            main,
            ["tenant", "get", "acme-1", "missing-1", "--collection", "Docs"],
        )
        assert res_get.exit_code == 0, res_get.stdout + res_get.stderr
        get_payload = json.loads(res_get.stdout)
        assert [t["name"] for t in get_payload["data"]["tenants"]] == ["acme-1"]
        assert get_payload["data"]["missing"] == ["missing-1"]

        res_del = cli_runner.invoke(
            main,
            ["tenant", "delete", "acme-1", "--collection", "Docs", "--yes"],
        )
        assert res_del.exit_code == 0, res_del.stdout + res_del.stderr
        assert json.loads(res_del.stdout)["data"]["tenants_deleted"] == 1


@pytest.mark.parametrize(
    "action, flags",
    [
        ("get", []),
        ("create", []),
        ("update", ["--state", "inactive"]),
        ("delete", ["--yes"]),
    ],
)
def test_named_tenant_denial_preserved_before_mutation(cli_runner, action, flags):
    client = MagicMock()
    client.get_meta.return_value = {"version": "1.41.0"}
    tenants = client.collections.get.return_value.tenants
    tenants.get_by_name.side_effect = [
        MagicMock(),
        InsufficientPermissionsError(
            httpx.Response(403, json={"error": [{"message": "denied"}]})
        ),
    ]
    with patch(
        "weaviate_cli.main.ConfigManager", return_value=_mock_config_with_client(client)
    ):
        res = cli_runner.invoke(
            main,
            [
                "--json",
                "tenant",
                action,
                "allowed",
                "denied",
                "--collection",
                "Docs",
                *flags,
            ],
        )
    assert res.exit_code == 3, res.output
    assert json.loads(res.stdout)["error"]["code"] == "FORBIDDEN"
    tenants.create.assert_not_called()
    tenants.update.assert_not_called()
    tenants.remove.assert_not_called()


def test_tenant_list_and_not_found_contracts(cli_runner: CliRunner):
    from weaviate.collections.classes.tenants import Tenant, TenantActivityStatus

    client = MagicMock()
    col = MagicMock()
    col.tenants.get.return_value = {
        "t1": Tenant(name="t1", activity_status=TenantActivityStatus.ACTIVE)
    }
    col.tenants.get_by_name.return_value = None
    client.collections.get.return_value = col

    with patch(
        "weaviate_cli.main.ConfigManager", return_value=_mock_config_with_client(client)
    ):
        res_list = cli_runner.invoke(main, ["tenant", "list", "--collection", "Docs"])
        res_get = cli_runner.invoke(
            main, ["tenant", "get", "missing", "--collection", "Docs"]
        )

    assert res_list.exit_code == 0
    payload = json.loads(res_list.stdout)
    assert payload["data"]["summary"]["total"] == 1
    assert payload["metadata"]["command"] == "tenant list"

    assert res_get.exit_code == 4
    missing_payload = json.loads(res_get.stdout)
    assert missing_payload["error"]["code"] == "TENANT_NOT_FOUND"
