import json
from datetime import UTC, datetime
from operator import attrgetter
from types import SimpleNamespace
from unittest.mock import call, patch

import httpx
import pytest
from weaviate.exceptions import UnexpectedStatusCodeError
from weaviate.users.users import OwnUser

from test.unittests.conftest import parse_envelope
from test.unittests.fakes import make_db_user, make_role
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.group_manager import GroupManager
from weaviate_cli.managers.role_manager import RoleManager
from weaviate_cli.managers.user_manager import (
    UserManager,
    db_user_to_dict,
    own_user_to_dict,
)

# Roles


@pytest.fixture
def role_manager(mock_client):
    return RoleManager(mock_client)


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


def test_get_roles_uses_untyped_endpoint_before_130(role_manager, mock_client):
    mock_client.get_meta.return_value = {"version": "1.29.9"}
    roles = role_manager.get_roles_from_user("reader")
    assert roles is mock_client.users.get_assigned_roles.return_value
    mock_client.users.get_assigned_roles.assert_called_once_with(user_id="reader")
    mock_client.users.db.get_assigned_roles.assert_not_called()


def test_role_permission_projection():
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
    )

    role = make_role(
        name="mcp-ops",
        data_permissions=[
            DataPermissionOutput(
                collection="Articles",
                tenant="tenant-a",
                actions={DataAction.READ},
            )
        ],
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


def test_role_export_can_be_submitted_as_a_definition(
    tmp_path, mock_target, invoke_cli, invoke_json
):
    definition = {
        "name": "reader",
        "permissions": [
            {
                "action": "read_data",
                "data": {"collection": "Articles", "tenant": "acme"},
            },
            {"action": "read_mcp"},
        ],
    }
    connection = mock_target.client._connection
    connection.get.return_value = httpx.Response(200, json=definition)
    result = invoke_cli("role get reader --raw")
    assert result.exit_code == 0 and not result.stderr
    assert json.loads(result.stdout) == definition

    role_file = tmp_path / "role.json"
    role_file.write_text(result.stdout)
    invoke_json(["role", "create", "--definition-file", str(role_file)])
    connection.post.assert_called_once()
    assert connection.post.call_args.kwargs["path"] == "/authz/roles"
    assert connection.post.call_args.kwargs["weaviate_object"] == definition


def test_role_get_and_list_text(mock_target, invoke_cli):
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
    mock_target.client._connection.get.return_value.json.side_effect = [raw, [raw], []]
    out = invoke_cli("role get mcp-ops --no-json").stdout
    assert invoke_cli("role list --no-json").stdout == out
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
    assert invoke_cli("role list --no-json").stdout == "No roles found.\n"


@pytest.mark.parametrize(
    "args",
    [
        ["role", "list", "--user", ""],
        ["role", "list", "--mine", "--user", ""],
        ["group", "list", "--role", ""],
        ["user", "list", "--role", ""],
        ["role", "list", "--user", "  "],
    ],
)
def test_blank_list_selector_is_rejected_before_target_resolution(
    mock_target, invoke_cli, args
):
    result = invoke_cli(["--json", *args])
    assert result.exit_code == 2, result.stdout
    assert "filter must name a resource" in parse_envelope(result)["error"]["message"]
    mock_target.factory.assert_not_called()


def _permission_args(action, permissions):
    if action == "create":
        return [
            "role",
            "create",
            "--definition-json",
            json.dumps({"name": "viewer", "permissions": permissions}),
        ]
    return ["role", action, "viewer", "--permissions-json", json.dumps(permissions)]


@pytest.mark.parametrize(
    "action,endpoint",
    [
        ("create", "/authz/roles"),
        ("add-permission", "/authz/roles/viewer/add-permissions"),
        ("revoke-permission", "/authz/roles/viewer/remove-permissions"),
    ],
)
def test_role_permission_mutation_submits_one_native_batch(
    mock_target, invoke_json, action, endpoint
):
    permissions = [
        {"action": "read_data", "data": {"collection": "Books", "tenant": "acme"}},
        {
            "action": "assign_and_revoke_groups",
            "groups": {"group": "eng", "groupType": "oidc"},
        },
    ]
    _, envelope = invoke_json(_permission_args(action, permissions))
    post = mock_target.client._connection.post
    post.assert_called_once()
    assert post.call_args.kwargs["path"] == endpoint
    expected = (
        {"name": "viewer", "permissions": permissions}
        if action == "create"
        else {"permissions": permissions}
    )
    assert post.call_args.kwargs["weaviate_object"] == expected
    assert envelope["data"]["status"] == "success"


@pytest.mark.parametrize("allowed", [True, False])
def test_role_check_permission_posts_each_native_object_until_a_miss(
    mock_target, invoke_json, allowed
):
    permissions = [
        {"action": "read_mcp"},
        {"action": "read_data", "data": {"collection": "Books", "tenant": "acme"}},
    ]
    post = mock_target.client._connection.post
    post.return_value = httpx.Response(200, json=allowed)
    _, envelope = invoke_json(_permission_args("check-permission", permissions))
    assert [request.kwargs["path"] for request in post.call_args_list] == [
        "/authz/roles/viewer/has-permission"
    ] * (2 if allowed else 1)
    assert [request.kwargs["weaviate_object"] for request in post.call_args_list] == (
        permissions if allowed else permissions[:1]
    )
    assert envelope["data"] == {
        "role": "viewer",
        "permissions": permissions,
        "has_permissions": allowed,
    }


def test_unknown_action_is_sent_and_server_rejection_is_preserved(
    mock_target, invoke_json
):
    client = mock_target.client
    permissions = [
        {"action": "invented_data", "data": {"collection": "Books", "tenant": "acme"}}
    ]
    client._connection.post.side_effect = UnexpectedStatusCodeError(
        "Create role",
        httpx.Response(
            422, json={"error": [{"message": "invalid action: invented_data"}]}
        ),
    )
    _, envelope = invoke_json(_permission_args("create", permissions), expect_exit=2)
    assert (
        client._connection.post.call_args.kwargs["weaviate_object"]["permissions"]
        == permissions
    )
    assert envelope["error"]["code"] == "SERVER_VALIDATION_ERROR"
    assert "invalid action: invented_data" in envelope["error"]["message"]
    client.close.assert_called_once_with()


def test_role_list_rejects_mine_with_user_before_connecting(mock_target, invoke_cli):
    result = invoke_cli(["--json", "role", "list", "--mine", "--user", "alex"])
    assert result.exit_code == 2
    assert parse_envelope(result)["error"]["code"] == "CONFLICTING_OPTIONS"
    mock_target.config.get_client.assert_not_called()


@pytest.mark.parametrize("kind", ["db", "oidc"])
def test_role_list_uses_assignment_permissions(mock_target, invoke_cli, kind):
    client = mock_target.client
    client.get_meta.return_value = {"version": "1.40.7"}
    client._connection.get.return_value.json.return_value = [
        {"name": "reader", "permissions": []}
    ]
    result = invoke_cli(["role", "list", "--user", "alex", "--user-type", kind])
    assert result.exit_code == 0, result.stdout
    assert parse_envelope(result)["data"]["roles"][0]["name"] == "reader"
    assert (
        client._connection.get.call_args.kwargs["path"]
        == f"/authz/users/alex/roles/{kind}"
    )
    assert client._connection.get.call_args.kwargs["params"] == {
        "includeFullRoles": True
    }
    client.roles.get.assert_not_called()


@pytest.mark.parametrize(
    "action", ["create", "add-permission", "revoke-permission", "check-permission"]
)
@pytest.mark.parametrize("mode", [[], ["--validate"]])
def test_unknown_scope_field_rejects_entire_batch_before_target_resolution(
    mock_target, invoke_json, action, mode
):
    permissions = [
        {"action": "read_mcp"},
        {"action": "read_data", "data": {"collection": "Books", "tenat": "acme"}},
    ]
    _, envelope = invoke_json(
        [*_permission_args(action, permissions), *mode], expect_exit=2
    )
    assert envelope["error"]["code"] == "UNKNOWN_ROLE_FIELDS"
    assert "permissions[1].data.tenat" in envelope["error"]["message"]
    mock_target.factory.assert_not_called()


@pytest.mark.parametrize("mode", [[], ["--validate"]])
def test_allow_unknown_fields_warns_and_preserves_input(mock_target, invoke_json, mode):
    permissions = [
        {
            "action": "read_data",
            "data": {
                "collection": "Books",
                "tenant": "acme",
                "labels": {"Team": "platform", "team": "search"},
            },
        }
    ]
    result, envelope = invoke_json(
        [
            *_permission_args("add-permission", permissions),
            "--allow-unknown-fields",
            *mode,
        ],
        allow_stderr=True,
    )
    [warning] = envelope["metadata"]["warnings"]
    assert "permissions[0].data.labels" in warning and "broader scope" in warning
    assert result.stderr == f"Warning: {warning}\n"
    if mode:
        assert envelope["data"]["valid"] and not envelope["data"]["cluster_checked"]
        mock_target.factory.assert_not_called()
    else:
        assert mock_target.client._connection.post.call_args.kwargs[
            "weaviate_object"
        ] == {"permissions": permissions}


@pytest.mark.parametrize(
    "permission,field",
    [
        ({"action": "read_data", "tenants": {"tenant": "acme"}}, "tenants"),
        ({"action": "read_data", "data": {"object": "1234"}}, "data.object"),
        (
            {"action": "read_data", "data": {"tenant": "acme", "Tenant": "*"}},
            "data.Tenant",
        ),
        (
            {"action": "read_nodes", "nodes": {"collection": "Books"}},
            "nodes.collection",
        ),
    ],
)
def test_allow_unknown_fields_does_not_bypass_restrictions_on_known_scopes(
    mock_target, invoke_json, permission, field
):
    _, envelope = invoke_json(
        [*_permission_args("add-permission", [permission]), "--allow-unknown-fields"],
        expect_exit=2,
    )
    assert envelope["error"]["code"] == "INVALID_ROLE_INPUT"
    assert f"permissions[0].{field}" in envelope["error"]["message"]
    mock_target.factory.assert_not_called()


def test_empty_user_selector_is_not_an_implicit_wildcard(mock_target, invoke_json):
    permission = {"action": "read_users", "users": {"users": ""}}
    _, envelope = invoke_json(_permission_args("create", [permission]), expect_exit=2)
    assert envelope["error"]["code"] == "INVALID_ROLE_INPUT"
    assert "permissions[0].users.users" in envelope["error"]["message"]
    assert "'*'" in envelope["error"]["message"]
    mock_target.factory.assert_not_called()

    permission["users"]["users"] = "*"
    invoke_json(_permission_args("create", [permission]))
    posted = mock_target.client._connection.post.call_args.kwargs["weaviate_object"]
    assert posted["permissions"] == [permission]


def test_check_permission_requires_role_when_scope_is_explicit(
    mock_target, invoke_json
):
    permission = {"action": "read_roles", "roles": {"scope": "all"}}
    _, envelope = invoke_json(
        _permission_args("check-permission", [permission]), expect_exit=2
    )
    assert envelope["error"]["code"] == "INVALID_ROLE_INPUT"
    assert "permissions[0].roles.role" in envelope["error"]["message"]
    mock_target.factory.assert_not_called()

    permission["roles"]["role"] = "*"
    post = mock_target.client._connection.post
    post.return_value = httpx.Response(200, json=False)
    _, envelope = invoke_json(_permission_args("check-permission", [permission]))
    assert post.call_args.kwargs["weaviate_object"] == permission
    assert envelope["data"]["has_permissions"] is False


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_role_delete_success_output(mock_target, invoke_cli, mode):
    client = mock_target.client
    client.roles.exists.side_effect = [True, False]
    result = invoke_cli([mode, "role", "delete", "viewer", "--yes"])

    assert result.exit_code == 0, result.stdout
    assert result.stderr == ""
    client.roles.delete.assert_called_once_with(role_name="viewer")
    client.close.assert_called_once_with()
    message = "Role 'viewer' deleted successfully."
    if mode == "--json":
        assert parse_envelope(result) == {
            "data": {"status": "success", "message": message},
            "error": None,
            "metadata": {
                "command": "role delete",
                "exit_code": 0,
            },
        }
    else:
        assert result.stdout == message + "\n"


@pytest.mark.parametrize(
    "mode,action,kind",
    [
        ("--json", action, kind)
        for action in ("assign", "revoke")
        for kind in ("db", "oidc", "group")
    ]
    + [("--no-json", "assign", "group")],
)
def test_role_mutation_output(mock_target, invoke_cli, mode, action, kind):
    target, subject, api, identity = {
        "db": (
            ["--user", "alex"],
            "db user 'alex'",
            mock_target.client.users.db,
            {"user_id": "alex"},
        ),
        "oidc": (
            ["--user", "alex", "--user-type", "oidc"],
            "oidc user 'alex'",
            mock_target.client.users.oidc,
            {"user_id": "alex"},
        ),
        "group": (
            ["--group", "eng"],
            "OIDC group 'eng'",
            mock_target.client.groups.oidc,
            {"group_id": "eng"},
        ),
    }[kind]
    verb = "assigned to" if action == "assign" else "revoked from"
    mock_target.client.get_meta.return_value = {"version": "1.30.0"}
    with patch("weaviate_cli.managers.user_manager.version", return_value="4.25.0"):
        result = invoke_cli(
            [mode, "role", action, *target, "--role", "viewer", "--role", "writer"]
        )
    getattr(api, f"{action}_roles").assert_called_once_with(
        **identity, role_names=["viewer", "writer"]
    )
    assert result.exit_code == 0, result.stdout
    assert result.stderr == ""
    message = f"Role(s) ['viewer', 'writer'] {verb} {subject} successfully."
    if mode == "--json":
        data: dict[str, object] = {"status": "success", "message": message}
        if target[0] == "--group":
            data.update(group_id="eng", group_type="oidc", roles=["viewer", "writer"])
        assert parse_envelope(result) == {
            "data": data,
            "error": None,
            "metadata": {"command": f"role {action}", "exit_code": 0},
        }
    else:
        assert result.stdout == message + "\n"


def test_role_revoke_unsupported_server_output(mock_target, invoke_json):
    mock_target.client.get_meta.return_value = {"version": "1.29.0"}
    with patch("weaviate_cli.managers.user_manager.version", return_value="4.25.0"):
        _, envelope = invoke_json(
            "role revoke --user alex --role viewer", expect_exit=2
        )
    assert (
        envelope["data"] is None and envelope["error"]["code"] == "UNSUPPORTED_SERVER"
    )
    assert not mock_target.client.users.method_calls


def test_missing_role(mock_target, invoke_json):
    mock_target.client._connection.get.return_value.status_code = 404
    _, envelope = invoke_json("role get nonexistent", expect_exit=4)
    assert envelope["error"]["code"] == "ROLE_NOT_FOUND"


# Users


@pytest.fixture
def user_manager(mock_client, monkeypatch):
    monkeypatch.setattr(
        "weaviate_cli.managers.user_manager.version", lambda _: "4.25.0"
    )
    return UserManager(mock_client)


def test_create_user_success(user_manager):
    user_name = "test_user"
    expected_api_key = "test_api_key"
    user_manager.client.users.db.create.return_value = expected_api_key

    result = user_manager.create_user(user_name)

    assert result == expected_api_key
    user_manager.client.users.db.create.assert_called_once_with(
        user_id=user_name, user_expires_at=None
    )


def test_revoke_role_rejects_affected_sdk(user_manager, monkeypatch):
    monkeypatch.setattr(
        "weaviate_cli.managers.user_manager.version", lambda _: "4.24.1"
    )
    with pytest.raises(Exception, match=r"4\.25\.0"):
        user_manager.revoke_role(("reader",), "alex")
    assert not user_manager.client.method_calls


def test_revoke_role_rejects_pre_130(user_manager):
    role_name = ("test_role",)
    user_name = "test_user"
    user_manager.client.get_meta.return_value = {"version": "1.29.0"}

    with pytest.raises(Exception, match=r"1\.30\.0"):
        user_manager.revoke_role(role_name, user_name, "db")
    user_manager.client.users.revoke_roles.assert_not_called()


def test_get_user_assignments_from_role(user_manager):
    user_manager.client.roles.get_user_assignments.return_value = [
        SimpleNamespace(user_id="alice", user_type=SimpleNamespace(value="db_user")),
        SimpleNamespace(user_id="bob", user_type=SimpleNamespace(value="oidc")),
    ]
    res = user_manager.get_user_assignments_from_role("viewer")
    assert res == [
        {"user_id": "alice", "user_type": "db_user"},
        {"user_id": "bob", "user_type": "oidc"},
    ]


@pytest.mark.parametrize(
    "flags",
    [["--activate"], ["--deactivate"], ["--deactivate", "--revoke-key", "--yes"]],
)
def test_unchanged_user_has_no_success_receipt(mock_target, invoke_cli, flags):
    db = mock_target.client.users.db
    db.activate.return_value = db.deactivate.return_value = False
    result = invoke_cli(["user", "update", "reader", *flags])
    assert result.exit_code == 4
    payload = parse_envelope(result)
    assert payload["data"] is None
    assert payload["error"]["code"] == "CONFLICT"


@pytest.mark.parametrize("deleted", [True, False])
def test_user_delete_reports_sdk_outcome(invoke_cli, mock_target, deleted):
    delete = mock_target.client.users.db.delete
    delete.return_value = deleted
    result = invoke_cli(["user", "delete", "reader", "--yes"])
    delete.assert_called_once_with(user_id="reader")
    envelope = parse_envelope(result)
    if deleted:
        assert result.exit_code == 0 and envelope["data"]["status"] == "success"
    else:
        assert result.exit_code == 4 and envelope["error"]["code"] == "USER_NOT_FOUND"
        assert envelope["data"] is None


@pytest.mark.parametrize(
    "method,args,kwargs,code",
    [
        *(
            (method, (None,), {}, "MISSING_USER_NAME")
            for method in ("create_user", "update_user", "delete_user")
        ),
        ("get_user_assignments_from_role", (None,), {}, "MISSING_ROLE_NAME"),
        (
            "update_user",
            ("alice",),
            {"rotate_api_key": True, "activate": True},
            "CONFLICTING_OPTIONS",
        ),
        (
            "update_user",
            ("alice",),
            {"activate": True, "deactivate": True},
            "CONFLICTING_OPTIONS",
        ),
        (
            "update_user",
            ("alice",),
            {"activate": True, "revoke_key": True},
            "INVALID_OPTIONS",
        ),
        *(
            (method, (("reader",), "alice", "unknown"), {}, "INVALID_USER_TYPE")
            for method in ("add_role", "revoke_role")
        ),
    ],
)
def test_invalid_user_operation(user_manager, method, args, kwargs, code):
    with pytest.raises(CLIError) as exc:
        getattr(user_manager, method)(*args, **kwargs)
    assert (exc.value.code, exc.value.exit_code) == (code, 2)
    assert not user_manager.client.method_calls


@pytest.mark.parametrize(
    "method,user_type,server_version,sdk_path",
    [
        ("add_role", "db", "1.29.0", "assign_roles"),
        ("add_role", "db", "1.30.0", "db.assign_roles"),
        ("add_role", "oidc", "1.30.0", "oidc.assign_roles"),
        ("revoke_role", "db", "1.30.0", "db.revoke_roles"),
        ("revoke_role", "oidc", "1.30.0", "oidc.revoke_roles"),
    ],
)
def test_user_role_dispatch(user_manager, method, user_type, server_version, sdk_path):
    user_manager.client.get_meta.return_value = {"version": server_version}
    getattr(user_manager, method)(("reader",), "alice", user_type)
    assert user_manager.client.users.method_calls == [
        attrgetter(sdk_path)(call)(user_id="alice", role_names=["reader"])
    ]


@pytest.mark.parametrize(
    "options,sdk_method,kwargs,outcome",
    [
        (dict(rotate_api_key=True), "rotate_key", {}, "issued-key"),
        (dict(activate=True), "activate", {}, True),
        (dict(deactivate=True), "deactivate", {}, True),
        (
            dict(deactivate=True, revoke_key=True),
            "deactivate",
            {"revoke_key": True},
            True,
        ),
    ],
)
def test_user_update_dispatch(user_manager, options, sdk_method, kwargs, outcome):
    db = user_manager.client.users.db
    getattr(db, sdk_method).return_value = outcome
    assert user_manager.update_user("alice", **options) == outcome
    assert db.method_calls == [getattr(call, sdk_method)(user_id="alice", **kwargs)]


def test_user_audit_metadata(mock_target, invoke_cli):
    user = make_db_user(
        "svc-bot",
        role_names=["reader"],
        created_at=datetime(2026, 11, 1, 12, tzinfo=UTC),
        last_used_time=datetime(2026, 11, 27, 8, 30, tzinfo=UTC),
        api_key_first_letters="wv_abc",
    )
    data = db_user_to_dict(user)
    assert (
        data["created_at"] == "2026-11-01T12:00:00+00:00"
        and data["last_used_time"] == "2026-11-27T08:30:00+00:00"
    )
    assert data["api_key_first_letters"] == "wv_abc"
    mock_target.client.users.db.get.return_value = user
    out = invoke_cli("user get svc-bot --no-json")
    assert out.exit_code == 0
    assert all(
        token in out.stdout
        for token in (
            "API Key Prefix: wv_abc",
            "Created At: 2026-11-01T12:00:00+00:00",
            "Last Used: 2026-11-27T08:30:00+00:00",
        )
    )


def test_own_user_groups_and_roles(mock_target, invoke_json, invoke_cli):
    own = OwnUser(
        user_id="agent1", roles={"admin": make_role("admin")}, groups=["eng", "ml"]
    )
    mock_target.client.users.get_my_user.return_value = own
    _, envelope = invoke_json("user get")
    assert (
        envelope["data"]
        == own_user_to_dict(own)
        == {"user_id": "agent1", "roles": ["admin"], "groups": ["eng", "ml"]}
    )
    assert envelope["metadata"]["command"] == "user get"
    out = invoke_cli("user get --no-json")
    assert (
        out.exit_code == 0
        and " - Group: eng" in out.stdout
        and " - Group: ml" in out.stdout
    )


# Groups


def test_group_inventory(mock_client):
    client = mock_client
    client.groups.oidc.get_known_group_names.return_value = ["ml", "eng"]
    client.roles.get_group_assignments.return_value = [
        SimpleNamespace(group_id="eng", group_type=SimpleNamespace(value="oidc"))
    ]
    client.groups.oidc.get_assigned_roles.return_value = {
        "viewer": SimpleNamespace(name="viewer")
    }

    gm = GroupManager(client)
    assert gm.list_known_groups() == ["eng", "ml"]
    assert gm.get_groups_for_role("viewer") == [
        {"group_id": "eng", "group_type": "oidc"}
    ]
    assert gm.get_group_roles("eng") == {
        "group_id": "eng",
        "group_type": "oidc",
        "roles": ["viewer"],
    }


def test_group_inventory_preserves_unrecognized_permission_and_scope(mock_client):
    client = mock_client
    client._connection.get.return_value.json.return_value = [
        {
            "name": "reader",
            "permissions": [
                {"action": "read_future", "future": {"selector": "team-a"}}
            ],
        }
    ]
    data = GroupManager(client).get_group_roles("org/eng", include_permissions=True)
    assert data["roles"] == [
        {
            "name": "reader",
            "permissions": {
                "future": [{"actions": ["read_future"], "selector": "team-a"}]
            },
        }
    ]
    assert (
        client._connection.get.call_args.kwargs["path"]
        == "/authz/groups/org%2Feng/roles/oidc"
    )
    assert client._connection.get.call_args.kwargs["params"] == {
        "includeFullRoles": True
    }
    client.roles.get.assert_not_called()


@pytest.mark.parametrize("action", ["assign", "revoke"])
def test_group_role_dispatch(mock_client, action):
    result = getattr(GroupManager(mock_client), action + "_roles")("eng", ("viewer",))
    assert result["status"] == "success"
    assert mock_client.groups.oidc.method_calls == [
        getattr(call, action + "_roles")(group_id="eng", role_names=["viewer"])
    ]


@pytest.mark.parametrize(
    "args,key,expected",
    [
        ("list", "groups", ["eng"]),
        ("list --role viewer", "groups", [{"group_id": "eng", "group_type": "oidc"}]),
        ("get eng", "roles", ["viewer"]),
        ("assign-role eng --role viewer", "status", "success"),
    ],
)
def test_group_commands(mock_target, invoke_json, args, key, expected):
    client = mock_target.client
    client.groups.oidc.get_known_group_names.return_value = ["eng"]
    client.roles.get_group_assignments.return_value = [
        SimpleNamespace(group_id="eng", group_type=SimpleNamespace(value="oidc"))
    ]
    client.groups.oidc.get_assigned_roles.return_value = {"viewer": make_role("viewer")}
    _, result = invoke_json(f"group {args}")
    assert result["data"][key] == expected
