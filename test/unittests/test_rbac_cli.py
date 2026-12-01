from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner
from weaviate.exceptions import WeaviateConnectionError
from weaviate.users.users import OwnUser

from test.unittests.conftest import _mock_config_with_client
from weaviate_cli.main import main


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
def test_blank_list_selector_is_rejected_before_target_resolution(cli_runner, args):
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = cli_runner.invoke(main, ["--json", *args])
    assert result.exit_code == 2, result.stdout
    assert (
        "filter must name a resource" in json.loads(result.stdout)["error"]["message"]
    )
    config.assert_not_called()


@pytest.mark.parametrize(
    "action", ["create", "add-permission", "revoke-permission", "check-permission"]
)
@pytest.mark.parametrize(
    "invalid",
    [
        "read_data:Books,",
        "read_collections_typo:Books",
        "_collections",
        "read_nodes:minimal:Books",
    ],
)
def test_invalid_permission_rejects_entire_batch(cli_runner, action, invalid):
    with patch("weaviate_cli.main.ConfigManager") as config:
        config.return_value.get_client.side_effect = WeaviateConnectionError("offline")
        result = cli_runner.invoke(
            main, ["role", action, "viewer", "-p", "read_mcp", "-p", invalid]
        )
    assert result.exit_code == 2, result.stdout
    envelope = json.loads(result.stdout)
    assert envelope["data"] is None
    assert envelope["error"]["code"] == "INVALID_INPUT"
    config.return_value.get_client.assert_not_called()


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize(
    "action,sdk_method,message",
    [
        ("create", "create", "Role 'viewer' created successfully in Weaviate."),
        (
            "add-permission",
            "add_permissions",
            "Permission(s) added to role 'viewer' successfully.",
        ),
        (
            "revoke-permission",
            "remove_permissions",
            "Permission(s) revoked from role 'viewer' successfully.",
        ),
    ],
)
def test_role_permission_mutation_output(cli_runner, mode, action, sdk_method, message):
    from weaviate.classes.rbac import Permissions

    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        result = cli_runner.invoke(
            main,
            [
                mode,
                "role",
                action,
                "viewer",
                "-p",
                "read_data:Books,Films",
                "-p",
                "read_mcp",
            ],
        )

    assert result.exit_code == 0, result.stdout
    assert result.stderr == ""
    getattr(client.roles, sdk_method).assert_called_once_with(
        role_name="viewer",
        permissions=[
            *Permissions.data(collection=["Books", "Films"], read=True),
            *Permissions.mcp(read=True),
        ],
    )
    if mode == "--json":
        assert json.loads(result.stdout) == {
            "data": {"status": "success", "message": message},
            "error": None,
            "metadata": {"command": f"role {action}", "exit_code": 0},
        }
    else:
        assert result.stdout == message + "\n"


@pytest.mark.parametrize("allowed", [True, False])
def test_role_check_permission_preserves_requested_expressions(cli_runner, allowed):
    from weaviate.classes.rbac import Permissions

    with patch("weaviate_cli.main.ConfigManager") as config:
        check = config.return_value.get_client.return_value.roles.has_permissions
        check.return_value = allowed
        result = cli_runner.invoke(
            main,
            [
                "role",
                "check-permission",
                "viewer",
                "-p",
                "read_mcp",
                "-p",
                "read_data:Books,Films",
            ],
        )
    assert result.exit_code == 0, result.stdout
    check.assert_called_once_with(
        role="viewer",
        permissions=[
            *Permissions.mcp(read=True),
            *Permissions.data(collection=["Books", "Films"], read=True),
        ],
    )
    assert json.loads(result.stdout)["data"] == {
        "role": "viewer",
        "permissions": ["read_mcp", "read_data:Books,Films"],
        "has_permissions": allowed,
    }


@pytest.mark.parametrize(
    "action,sdk_method,context",
    [
        ("create", "create", "Error creating role 'viewer'"),
        ("add-permission", "add_permissions", "Error adding permission"),
        ("revoke-permission", "remove_permissions", "Error revoking permission"),
        ("check-permission", "has_permissions", "Error checking permission"),
    ],
)
def test_role_permission_sdk_failure_preserves_context(
    cli_runner, action, sdk_method, context
):
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        getattr(client.roles, sdk_method).side_effect = WeaviateConnectionError(
            "offline"
        )
        result = cli_runner.invoke(main, ["role", action, "viewer", "-p", "read_mcp"])
    assert result.exit_code == 5
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "CONNECTION_FAILED"
    assert error["message"].startswith(context)
    client.close.assert_called_once_with()


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize("close_fails", [False, True])
def test_role_delete_success_output(cli_runner, mode, close_fails):
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        client.roles.exists.side_effect = [True, False]
        if close_fails:
            client.close.side_effect = RuntimeError("private connection details")
        result = cli_runner.invoke(main, [mode, "role", "delete", "viewer", "--yes"])

    assert result.exit_code == 0, result.stdout
    warning = "Could not close the Weaviate client."
    assert result.stderr == (f"Warning: {warning}\n" if close_fails else "")
    client.roles.delete.assert_called_once_with(role_name="viewer")
    client.close.assert_called_once_with()
    message = "Role 'viewer' deleted successfully."
    if mode == "--json":
        assert json.loads(result.stdout) == {
            "data": {"status": "success", "message": message},
            "error": None,
            "metadata": {
                "command": "role delete",
                "exit_code": 0,
                **({"warnings": [warning]} if close_fails else {}),
            },
        }
    else:
        assert result.stdout == message + "\n"


@pytest.mark.parametrize("operation_fails", [False, True])
def test_role_list_close_failure_preserves_operation_outcome(
    cli_runner, operation_fails
):
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        client.close.side_effect = RuntimeError("private connection details")
        if operation_fails:
            client._connection.get.side_effect = WeaviateConnectionError(
                "connection lost while listing"
            )
        else:
            client._connection.get.return_value.json.return_value = []
        result = cli_runner.invoke(main, ["--json", "role", "list"])

    warning = "Could not close the Weaviate client."
    assert result.stderr == f"Warning: {warning}\n"
    envelope = json.loads(result.stdout)
    assert envelope["metadata"] == {
        "command": "role list",
        "exit_code": result.exit_code,
        "warnings": [warning],
    }
    if operation_fails:
        assert result.exit_code == 5
        assert envelope["error"]["code"] == "CONNECTION_FAILED"
        assert envelope["data"] is None
    else:
        assert result.exit_code == 0
        assert envelope["data"] == {"roles": []}
        assert envelope["error"] is None
    client.close.assert_called_once_with()


def test_role_list_acquisition_failure_has_no_cleanup_warning(cli_runner):
    with patch("weaviate_cli.main.ConfigManager") as config:
        acquire = config.return_value.get_client
        acquire.side_effect = WeaviateConnectionError("unavailable")
        result = cli_runner.invoke(main, ["--json", "role", "list"])
    assert result.exit_code == 5
    envelope = json.loads(result.stdout)
    assert envelope["error"]["code"] == "CONNECTION_FAILED"
    assert "warnings" not in envelope["metadata"]
    assert result.stderr == ""
    acquire.return_value.close.assert_not_called()


def test_role_list_rejects_mine_with_user_before_connecting(cli_runner):
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = cli_runner.invoke(
            main, ["--json", "role", "list", "--mine", "--user", "alex"]
        )
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["code"] == "CONFLICTING_OPTIONS"
    config.return_value.get_client.assert_not_called()


@pytest.mark.parametrize(
    "flags",
    [["--activate"], ["--deactivate"], ["--deactivate", "--revoke-key", "--yes"]],
)
def test_unchanged_user_has_no_success_receipt(cli_runner, flags):
    with patch("weaviate_cli.main.ConfigManager") as config:
        db = config.return_value.get_client.return_value.users.db
        db.activate.return_value = db.deactivate.return_value = False
        result = cli_runner.invoke(main, ["user", "update", "reader", *flags])
    assert result.exit_code == 4
    payload = json.loads(result.stdout)
    assert payload["data"] is None
    assert payload["error"]["code"] == "CONFLICT"


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize(
    "action,verb", [("assign", "assigned to"), ("revoke", "revoked from")]
)
@pytest.mark.parametrize(
    "target,subject",
    [
        (["--user", "alex"], "db user 'alex'"),
        (["--user", "alex", "--user-type", "oidc"], "oidc user 'alex'"),
        (["--group", "eng"], "OIDC group 'eng'"),
    ],
)
def test_role_mutation_output(cli_runner, mode, action, verb, target, subject):
    with (
        patch("weaviate_cli.main.ConfigManager") as config,
        patch("weaviate_cli.managers.user_manager.version", return_value="4.25.0"),
    ):
        client = config.return_value.get_client.return_value
        client.get_meta.return_value = {"version": "1.30.0"}
        result = cli_runner.invoke(
            main,
            [mode, "role", action, *target, "--role", "viewer", "--role", "writer"],
        )

    assert result.exit_code == 0, result.stdout
    assert result.stderr == ""
    message = f"Role(s) ['viewer', 'writer'] {verb} {subject} successfully."
    if mode == "--json":
        data: dict[str, object] = {"status": "success", "message": message}
        if target[0] == "--group":
            data.update(group_id="eng", group_type="oidc", roles=["viewer", "writer"])
        assert json.loads(result.stdout) == {
            "data": data,
            "error": None,
            "metadata": {"command": f"role {action}", "exit_code": 0},
        }
    else:
        assert result.stdout == message + "\n"
    client.close.assert_called_once_with()


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_role_revoke_unsupported_server_output(cli_runner, mode):
    with (
        patch("weaviate_cli.main.ConfigManager") as config,
        patch("weaviate_cli.managers.user_manager.version", return_value="4.25.0"),
    ):
        client = config.return_value.get_client.return_value
        client.get_meta.return_value = {"version": "1.29.0"}
        result = cli_runner.invoke(
            main, [mode, "role", "revoke", "--user", "alex", "--role", "viewer"]
        )

    assert result.exit_code == 2
    if mode == "--json":
        envelope = json.loads(result.stdout)
        assert envelope["data"] is None
        assert envelope["error"]["code"] == "UNSUPPORTED_SERVER"
    else:
        assert result.stdout == ""
        assert "UNSUPPORTED_SERVER" in result.stderr
    assert not client.users.method_calls
    client.close.assert_called_once_with()


@pytest.mark.parametrize("kind", ["db", "oidc"])
def test_role_list_uses_assignment_permissions(cli_runner, kind):
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        client.get_meta.return_value = {"version": "1.40.7"}
        client._connection.get.return_value.json.return_value = [
            {"name": "reader", "permissions": []}
        ]
        result = cli_runner.invoke(
            main, ["role", "list", "--user", "alex", "--user-type", kind]
        )
    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout)["data"]["roles"][0]["name"] == "reader"
    assert (
        client._connection.get.call_args.kwargs["path"]
        == f"/authz/users/alex/roles/{kind}"
    )
    assert client._connection.get.call_args.kwargs["params"] == {
        "includeFullRoles": True
    }
    client.roles.get.assert_not_called()


def test_user_get_and_role_get_contracts(cli_runner: CliRunner):
    client = MagicMock()
    own = OwnUser(user_id="agent1", roles={"admin": MagicMock()}, groups=[])
    client.users.get_my_user.return_value = own
    client._connection.get.return_value.status_code = 404

    with patch(
        "weaviate_cli.main.ConfigManager", return_value=_mock_config_with_client(client)
    ):
        res_user = cli_runner.invoke(main, ["user", "get"])
        res_role = cli_runner.invoke(main, ["role", "get", "nonexistent"])

    assert res_user.exit_code == 0
    user_payload = json.loads(res_user.stdout)
    assert user_payload["data"] == {
        "user_id": "agent1",
        "roles": ["admin"],
        "groups": [],
    }
    assert user_payload["metadata"]["command"] == "user get"

    assert res_role.exit_code == 4
    role_payload = json.loads(res_role.stdout)
    assert role_payload["error"]["code"] == "ROLE_NOT_FOUND"


@pytest.mark.parametrize("deleted", [True, False])
def test_user_delete_reports_sdk_outcome(deleted):
    with patch("weaviate_cli.main.ConfigManager") as config:
        delete = config.return_value.get_client.return_value.users.db.delete
        delete.return_value = deleted
        result = CliRunner(mix_stderr=False).invoke(
            main, ["user", "delete", "reader", "--yes"]
        )
    delete.assert_called_once_with(user_id="reader")
    envelope = json.loads(result.stdout)
    if deleted:
        assert result.exit_code == 0 and envelope["data"]["status"] == "success"
    else:
        assert result.exit_code == 4 and envelope["error"]["code"] == "USER_NOT_FOUND"
        assert envelope["data"] is None
