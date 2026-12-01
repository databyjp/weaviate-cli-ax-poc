from unittest.mock import call

import pytest

from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.role_manager import RoleManager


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

    with pytest.raises(CLIError) as exc_info:
        role_manager.delete_role(role_name="nonexistent-role")

    assert exc_info.value.code == "ROLE_NOT_FOUND"
    assert exc_info.value.exit_code == ExitCode.NOT_FOUND
    assert "does not exist" in str(exc_info.value)
    mock_client.roles.delete.assert_not_called()


def test_delete_role_still_exists(role_manager, mock_client):
    mock_client.roles.exists.return_value = True
    with pytest.raises(CLIError) as exc:
        role_manager.delete_role("reader")
    mock_client.roles.delete.assert_called_once_with(role_name="reader")
    assert exc.value.code == "ROLE_DELETE_UNVERIFIED"
    assert exc.value.exit_code == ExitCode.RUNTIME


def test_get_roles_rejects_unsupported_user_type(role_manager, mock_client):
    mock_client.get_meta.return_value = {"version": "1.30.0"}
    with pytest.raises(CLIError) as exc:
        role_manager.get_roles_from_user("reader", "unknown")
    assert exc.value.code == "INVALID_USER_TYPE"
    assert exc.value.exit_code == ExitCode.USAGE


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

    raw = {
        "name": "mcp-ops",
        "permissions": [
            {
                "action": "read_data",
                "data": {"collection": "Articles", "tenant": "tenant-a"},
            },
            {
                "action": "read_replicate",
                "replicate": {"collection": "Articles", "shard": "shard-1"},
            },
            *({"action": a} for a in ("create_mcp", "read_mcp", "update_mcp")),
            *(
                {"action": a, "groups": {"group": "engineering", "groupType": "oidc"}}
                for a in ("assign_and_revoke_groups", "read_groups")
            ),
            {"action": "manage_namespaces", "namespaces": {"namespace": "sales"}},
        ],
    }
    mock_client._connection.get.return_value.json.side_effect = [raw, [raw], []]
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
    assert "Namespace: sales, Action: manage_namespaces" in out
    assert cli_stdout(mock_client, "role list --no-json") == "No roles found.\n"


def test_get_roles_uses_untyped_endpoint_before_130(role_manager, mock_client):
    mock_client.get_meta.return_value = {"version": "1.29.9"}
    roles = role_manager.get_roles_from_user("reader")
    assert roles is mock_client.users.get_assigned_roles.return_value
    mock_client.users.get_assigned_roles.assert_called_once_with(user_id="reader")
    mock_client.users.db.get_assigned_roles.assert_not_called()
