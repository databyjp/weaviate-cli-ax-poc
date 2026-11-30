from unittest.mock import MagicMock, call

import pytest

from weaviate_cli.managers.role_manager import RoleManager


@pytest.fixture
def mock_client():
    client = MagicMock()
    return client


@pytest.fixture
def role_manager(mock_client):
    return RoleManager(mock_client)


# ---------------------------------------------------------------------------
# delete_role
# ---------------------------------------------------------------------------


def test_delete_role_checks_existence_before_and_after(role_manager, mock_client):
    mock_client.roles.exists.side_effect = [True, False]

    role_manager.delete_role(role_name="test-role")

    assert mock_client.roles.method_calls == [
        call.exists(role_name="test-role"),
        call.delete(role_name="test-role"),
        call.exists(role_name="test-role"),
    ]


def test_delete_role_not_found(role_manager, mock_client):
    mock_client.roles.exists.return_value = False

    with pytest.raises(Exception) as exc_info:
        role_manager.delete_role(role_name="nonexistent-role")

    assert "does not exist" in str(exc_info.value)
    mock_client.roles.delete.assert_not_called()


# ---------------------------------------------------------------------------
# Role projection and CLI rendering
# ---------------------------------------------------------------------------


def test_role_projection_and_cli_include_mcp_groups_replicate_tenant_data(
    mock_client, cli_stdout
):
    from weaviate.rbac.models import (
        BackupsAction,
        BackupsPermissionOutput,
        DataAction,
        DataPermissionOutput,
        GroupAction,
        GroupsPermissionOutput,
        MCPAction,
        MCPPermissionOutput,
        ReplicateAction,
        ReplicatePermissionOutput,
        Role,
    )

    role = Role(
        name="mcp-ops",
        alias_permissions=[],
        cluster_permissions=[],
        collections_permissions=[],
        data_permissions=[
            DataPermissionOutput(
                collection="Articles",
                tenant="tenant-a",
                actions={DataAction.READ},
            )
        ],
        roles_permissions=[],
        users_permissions=[],
        backups_permissions=[
            BackupsPermissionOutput(
                collection="Articles",
                actions={BackupsAction.READ},
            )
        ],
        mcp_permissions=[
            MCPPermissionOutput(
                actions={MCPAction.READ, MCPAction.CREATE, MCPAction.UPDATE}
            )
        ],
        nodes_permissions=[],
        tenants_permissions=[],
        replicate_permissions=[
            ReplicatePermissionOutput(
                collection="Articles",
                shard="shard-1",
                actions={ReplicateAction.READ},
            )
        ],
        groups_permissions=[
            GroupsPermissionOutput(
                group="engineering",
                group_type="oidc",
                actions={GroupAction.READ, GroupAction.ASSIGN_AND_REVOKE},
            )
        ],
    )

    as_dict = RoleManager.role_to_dict(role)
    assert as_dict["name"] == "mcp-ops"
    assert as_dict["permissions"]["data"] == [
        {"collection": "Articles", "tenant": "tenant-a", "actions": ["read_data"]}
    ]
    assert as_dict["permissions"]["backups"] == [
        {"collection": "Articles", "actions": ["read_backups"]}
    ]
    assert as_dict["permissions"]["replicate"] == [
        {
            "collection": "Articles",
            "shard": "shard-1",
            "actions": ["read_replicate"],
        }
    ]
    assert as_dict["permissions"]["mcp"] == [
        {"actions": ["create_mcp", "read_mcp", "update_mcp"]}
    ]
    assert as_dict["permissions"]["groups"] == [
        {
            "group": "engineering",
            "group_type": "oidc",
            "actions": ["assign_and_revoke_groups", "read_groups"],
        }
    ]

    mock_client.roles.get.return_value = role
    mock_client.roles.list_all.return_value = {role.name: role}
    out = cli_stdout(mock_client, "role get mcp-ops --no-json")
    assert cli_stdout(mock_client, "role list --no-json") == out
    assert "Role: mcp-ops" in out
    assert "Tenant: tenant-a" in out
    assert "Shard: shard-1" in out
    assert "MCP Permissions:" in out
    assert "create_mcp, read_mcp, update_mcp" in out
    assert "Groups Permissions:" in out
    assert (
        "Group: engineering (oidc), Action: assign_and_revoke_groups, read_groups"
        in out
    )
    mock_client.roles.list_all.return_value = {}
    assert cli_stdout(mock_client, "role list --no-json") == "No roles found.\n"
