import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import call

import httpx
import pytest
from weaviate.exceptions import UnexpectedStatusCodeError
from weaviate.users.users import OwnUser

from test.unittests.fakes import make_db_user, make_role
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.group_manager import GroupManager
from weaviate_cli.managers.role_manager import RoleManager
from weaviate_cli.managers.user_manager import UserManager


@pytest.fixture
def sdk_version(monkeypatch):
    def set_version(ver: str) -> None:
        monkeypatch.setattr("weaviate_cli.managers.user_manager.version", lambda _: ver)

    set_version("4.25.0")
    return set_version


# Roles


@pytest.fixture
def role_manager(mock_client):
    return RoleManager(mock_client)


@pytest.mark.parametrize(
    "exists_seq,expected_calls,error",
    [
        (
            [True, False],
            [
                call.exists(role_name="reader"),
                call.delete(role_name="reader"),
                call.exists(role_name="reader"),
            ],
            None,
        ),
        (
            [False],
            [call.exists(role_name="reader")],
            ("ROLE_NOT_FOUND", ExitCode.NOT_FOUND),
        ),
        (
            [True, True],
            [
                call.exists(role_name="reader"),
                call.delete(role_name="reader"),
                call.exists(role_name="reader"),
            ],
            ("ROLE_DELETE_UNVERIFIED", ExitCode.RUNTIME),
        ),
    ],
)
def test_delete_role_verification(
    role_manager, mock_client, exists_seq, expected_calls, error
):
    mock_client.roles.exists.side_effect = exists_seq
    if error is None:
        role_manager.delete_role(role_name="reader")
    else:
        with pytest.raises(CLIError) as exc:
            role_manager.delete_role(role_name="reader")
        assert (exc.value.code, exc.value.exit_code) == error
    assert mock_client.roles.method_calls == expected_calls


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


def test_role_get_and_list_projection(mock_target, invoke_json, invoke_cli):
    raw = {
        "name": "mcp-ops",
        "permissions": [
            {
                "action": "read_data",
                "data": {"collection": "Articles", "tenant": "tenant-a"},
            },
            {
                "data": {"tenant": "tenant-a", "collection": "Articles"},
                "action": "read_data",
            },
            {
                "action": "read_data",
                "data": {"collection": "Articles", "tenant": "tenant-b"},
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
    expected = {
        "name": "mcp-ops",
        "permissions": {
            "data": [
                {
                    "collection": "Articles",
                    "tenant": "tenant-a",
                    "actions": ["read_data"],
                },
                {
                    "collection": "Articles",
                    "tenant": "tenant-b",
                    "actions": ["read_data"],
                },
            ],
            "replicate": [
                {
                    "collection": "Articles",
                    "shard": "shard-1",
                    "actions": ["read_replicate"],
                }
            ],
            "mcp": [{"actions": ["create_mcp", "read_mcp", "update_mcp"]}],
            "groups": [
                {
                    "group": "engineering",
                    "group_type": "oidc",
                    "actions": ["assign_and_revoke_groups", "read_groups"],
                }
            ],
            "namespaces": [{"namespace": "sales", "actions": ["manage_namespaces"]}],
        },
    }
    get = mock_target.client._connection.get
    get.return_value = httpx.Response(200, json=raw)
    _, got = invoke_json("role get mcp-ops")
    assert got["data"] == expected

    text = invoke_cli("role get mcp-ops --no-json")
    assert text.exit_code == 0 and not text.stderr
    for token in ("mcp-ops", "tenant-a", "tenant-b", "shard-1", "engineering", "sales"):
        assert token in text.stdout

    get.return_value = httpx.Response(200, json=[raw])
    _, listed = invoke_json("role list")
    assert listed["data"] == {"roles": [expected]}


@pytest.mark.parametrize(
    "args",
    [
        ["role", "list", "--user", "  "],
        ["role", "list", "--mine", "--user", ""],
        ["group", "list", "--role", ""],
        ["user", "list", "--role", ""],
    ],
)
def test_blank_list_selector_is_rejected_before_target_resolution(
    mock_target, invoke_json, args
):
    _, envelope = invoke_json(args, expect_exit=2)
    assert envelope["error"]["code"] == "USAGE_ERROR"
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
    "args,code",
    [
        (
            [
                "role",
                "create",
                "--definition-json",
                '{"name":"reader","permissions":[null]}',
            ],
            "INVALID_ROLE_INPUT",
        ),
        (
            [
                "role",
                "create",
                "--definition-json",
                '{"name":"reader","Name":"writer","permissions":[]}',
            ],
            "INVALID_ROLE_INPUT",
        ),
        (
            [
                "role",
                "create",
                "--definition-file",
                "role.json",
                "--definition-json",
                "{}",
            ],
            "INVALID_OPTIONS",
        ),
    ],
)
def test_role_definition_input_errors_precede_target_resolution(
    mock_target, invoke_json, args, code
):
    _, envelope = invoke_json(args, expect_exit=2)
    assert envelope["error"]["code"] == code
    mock_target.factory.assert_not_called()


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


def test_role_list_rejects_mine_with_user_before_connecting(mock_target, invoke_json):
    _, envelope = invoke_json(
        ["role", "list", "--mine", "--user", "alex"], expect_exit=2
    )
    assert envelope["error"]["code"] == "CONFLICTING_OPTIONS"
    mock_target.config.get_client.assert_not_called()


@pytest.mark.parametrize("kind", ["db", "oidc"])
def test_role_list_uses_assignment_permissions(mock_target, invoke_json, kind):
    client = mock_target.client
    client._connection.get.return_value.json.return_value = [
        {"name": "reader", "permissions": []}
    ]
    _, envelope = invoke_json(["role", "list", "--user", "alex", "--user-type", kind])
    assert envelope["data"]["roles"][0]["name"] == "reader"
    assert (
        client._connection.get.call_args.kwargs["path"]
        == f"/authz/users/alex/roles/{kind}"
    )
    assert client._connection.get.call_args.kwargs["params"] == {
        "includeFullRoles": True
    }
    client.roles.get.assert_not_called()


@pytest.mark.parametrize(
    "mode,action",
    [
        ([], "create"),
        ([], "add-permission"),
        ([], "revoke-permission"),
        ([], "check-permission"),
        (["--validate"], "create"),
        (["--validate"], "add-permission"),
    ],
)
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


@pytest.mark.parametrize(
    "action,invalid_perm,field,valid_perm",
    [
        (
            "create",
            {"action": "read_users", "users": {"users": ""}},
            "users.users",
            {"action": "read_users", "users": {"users": "*"}},
        ),
        (
            "check-permission",
            {"action": "read_roles", "roles": {"scope": "all"}},
            "roles.role",
            {"action": "read_roles", "roles": {"scope": "all", "role": "*"}},
        ),
    ],
)
def test_implicit_wildcard_scope_requires_explicit_star(
    mock_target, invoke_json, action, invalid_perm, field, valid_perm
):
    _, envelope = invoke_json(_permission_args(action, [invalid_perm]), expect_exit=2)
    assert envelope["error"]["code"] == "INVALID_ROLE_INPUT"
    assert f"permissions[0].{field}" in envelope["error"]["message"]
    assert "'*'" in envelope["error"]["message"]
    mock_target.factory.assert_not_called()

    post = mock_target.client._connection.post
    post.return_value = httpx.Response(200, json=False)
    _, envelope = invoke_json(_permission_args(action, [valid_perm]))
    posted = post.call_args.kwargs["weaviate_object"]
    if action == "create":
        assert posted["permissions"] == [valid_perm]
    else:
        assert posted == valid_perm
        assert envelope["data"]["has_permissions"] is False


@pytest.mark.parametrize("scope", [{}, {"namespaces": {"namespace": ""}}])
def test_namespace_selector_must_be_explicit(mock_target, invoke_json, scope):
    args = [
        *_permission_args("add-permission", [{"action": "manage_namespaces", **scope}]),
        "--validate",
    ]
    _, envelope = invoke_json(args, expect_exit=2)
    assert envelope["error"]["code"] == "INVALID_ROLE_INPUT"
    assert "namespaces.namespace" in envelope["error"]["message"]
    mock_target.factory.assert_not_called()


@pytest.mark.parametrize(
    "action", ["create", "add-permission", "revoke-permission", "check-permission"]
)
def test_namespace_guard_precedes_entire_batch(mock_target, invoke_json, action):
    client = mock_target.client
    client.get_meta.return_value = {"version": "1.39.17"}
    permissions = [
        {"action": "read_mcp"},
        {"Action": "manage_namespaces", "namespaces": {"namespace": "sales"}},
    ]
    _, envelope = invoke_json(_permission_args(action, permissions), expect_exit=2)
    assert envelope["error"]["code"] == "UNSUPPORTED_SERVER_VERSION"
    client._connection.post.assert_not_called()


def test_role_delete_success_output(mock_target, invoke_json):
    client = mock_target.client
    client.roles.exists.side_effect = [True, False]
    _, envelope = invoke_json(["role", "delete", "viewer", "--yes"])

    client.roles.delete.assert_called_once_with(role_name="viewer")
    assert envelope["data"]["status"] == "success"
    assert envelope["metadata"]["command"] == "role delete"


@pytest.mark.parametrize("action", ["assign", "revoke"])
@pytest.mark.parametrize("kind", ["db", "oidc", "group"])
def test_role_mutation_output(mock_target, invoke_json, sdk_version, action, kind):
    target, api, identity = {
        "db": (["--user", "alex"], mock_target.client.users.db, {"user_id": "alex"}),
        "oidc": (
            ["--user", "alex", "--user-type", "oidc"],
            mock_target.client.users.oidc,
            {"user_id": "alex"},
        ),
        "group": (
            ["--group", "eng"],
            mock_target.client.groups.oidc,
            {"group_id": "eng"},
        ),
    }[kind]
    _, envelope = invoke_json(
        ["role", action, *target, "--role", "viewer", "--role", "writer"]
    )
    getattr(api, f"{action}_roles").assert_called_once_with(
        **identity, role_names=["viewer", "writer"]
    )
    assert envelope["data"]["status"] == "success"
    assert envelope["metadata"]["command"] == f"role {action}"
    if kind == "group":
        assert envelope["data"]["group_id"] == "eng"
        assert envelope["data"]["group_type"] == "oidc"
        assert envelope["data"]["roles"] == ["viewer", "writer"]


def test_missing_role(mock_target, invoke_json):
    mock_target.client._connection.get.return_value.status_code = 404
    _, envelope = invoke_json("role get nonexistent", expect_exit=4)
    assert envelope["error"]["code"] == "ROLE_NOT_FOUND"


# Users


@pytest.fixture
def user_manager(mock_client, sdk_version):
    return UserManager(mock_client)


def test_revoke_role_rejects_affected_sdk(user_manager, sdk_version):
    sdk_version("4.24.1")
    with pytest.raises(CLIError, match=r"4\.25\.0") as exc:
        user_manager.revoke_role(("reader",), "alex")
    assert (exc.value.code, exc.value.exit_code) == (
        "UNSUPPORTED_CLIENT",
        ExitCode.CONNECTIVITY,
    )
    assert not user_manager.client.method_calls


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
def test_unchanged_user_has_no_success_receipt(mock_target, invoke_json, flags):
    db = mock_target.client.users.db
    db.activate.return_value = db.deactivate.return_value = False
    _, payload = invoke_json(["user", "update", "reader", *flags], expect_exit=4)
    assert payload["data"] is None
    assert payload["error"]["code"] == "CONFLICT"


@pytest.mark.parametrize("deleted", [True, False])
def test_user_delete_reports_sdk_outcome(invoke_json, mock_target, deleted):
    delete = mock_target.client.users.db.delete
    delete.return_value = deleted
    _, envelope = invoke_json(
        ["user", "delete", "reader", "--yes"], expect_exit=0 if deleted else 4
    )
    delete.assert_called_once_with(user_id="reader")
    if deleted:
        assert envelope["data"]["status"] == "success"
    else:
        assert envelope["error"]["code"] == "USER_NOT_FOUND"
        assert envelope["data"] is None


@pytest.mark.parametrize(
    "kwargs,code",
    [
        ({"rotate_api_key": True, "activate": True}, "CONFLICTING_OPTIONS"),
        ({"activate": True, "deactivate": True}, "CONFLICTING_OPTIONS"),
        ({"activate": True, "revoke_key": True}, "INVALID_OPTIONS"),
    ],
)
def test_invalid_user_operation(user_manager, kwargs, code):
    with pytest.raises(CLIError) as exc:
        user_manager.update_user("alice", **kwargs)
    assert (exc.value.code, exc.value.exit_code) == (code, ExitCode.USAGE)
    assert not user_manager.client.method_calls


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


def test_create_requests_expiry_in_the_key_issuing_call(mock_target, invoke_json):
    db = mock_target.client.users.db
    db.create.return_value = "issued-key"
    _, payload = invoke_json(
        "user create agent --expires-at 2030-01-31T12:00:00Z --include-key"
    )
    assert db.method_calls == [
        call.create(
            user_id="agent", user_expires_at=datetime(2030, 1, 31, 12, tzinfo=UTC)
        )
    ]
    assert payload["data"]["api_key"] == "issued-key"


@pytest.mark.parametrize(
    "flags,expected",
    [
        ("--expires-at 2000-01-01T12:34:56", datetime(2000, 1, 1, 12, 34, 56)),
        (
            "--expires-at 2030-01-31T12:00:00.123+02:00",
            datetime.fromisoformat("2030-01-31T12:00:00.123+02:00"),
        ),
        ("--clear-expiry", None),
    ],
)
def test_expiry_update_only_calls_expiration_endpoint(
    mock_target, invoke_json, flags, expected
):
    _, payload = invoke_json(f"user update agent {flags}")
    assert mock_target.client.users.db.method_calls == [
        call.update_user_expiration(user_id="agent", user_expires_at=expected)
    ]
    assert payload["data"]["user_name"] == "agent"


@pytest.mark.parametrize(
    "command,code",
    [
        (
            "user update agent --clear-expiry --expires-at 2030-01-31T12:00:00Z",
            "CONFLICTING_OPTIONS",
        ),
        (
            "user update agent --clear-expiry --rotate-api-key --include-key",
            "CONFLICTING_OPTIONS",
        ),
        ("user update agent --clear-expiry --deactivate", "CONFLICTING_OPTIONS"),
        ("user update agent --clear-expiry --revoke-key", "INVALID_OPTIONS"),
        (
            "user create agent --expires-at not-a-date --include-key",
            "USAGE_ERROR",
        ),
    ],
)
def test_invalid_expiry_invocations_do_not_connect(
    mock_target, invoke_json, command, code
):
    _, payload = invoke_json(command, expect_exit=2)
    assert payload["error"]["code"] == code and payload["data"] is None
    mock_target.config.get_client.assert_not_called()


@pytest.mark.parametrize("expires_at", [None, datetime(2000, 1, 1, tzinfo=UTC)])
def test_user_audit_metadata(mock_target, invoke_json, invoke_cli, expires_at):
    user = make_db_user(
        "svc-bot",
        active=True,
        role_names=["reader"],
        created_at=datetime(2026, 11, 1, 12, tzinfo=UTC),
        last_used_time=datetime(2026, 11, 27, 8, 30, tzinfo=UTC),
        api_key_first_letters="wv_abc",
        user_expires_at=expires_at,
    )
    db = mock_target.client.users.db
    db.get.return_value = user
    db.list_all.return_value = [user]

    _, got = invoke_json("user get svc-bot")
    _, listed = invoke_json("user list")
    expected_expiry = expires_at.isoformat() if expires_at is not None else None
    for data in (got["data"], listed["data"]["users"][0]):
        assert data["active"] is True
        assert data["created_at"] == "2026-11-01T12:00:00+00:00"
        assert data["last_used_time"] == "2026-11-27T08:30:00+00:00"
        assert data["api_key_first_letters"] == "wv_abc"
        if expected_expiry is None:
            assert "user_expires_at" not in data
        else:
            assert data["user_expires_at"] == expected_expiry

    text = invoke_cli("user get svc-bot --no-json")
    assert text.exit_code == 0 and not text.stderr
    for token in ("wv_abc", "2026-11-01T12:00:00+00:00", "2026-11-27T08:30:00+00:00"):
        assert token in text.stdout
    if expected_expiry is None:
        assert "Expires" not in text.stdout
    else:
        assert expected_expiry in text.stdout


@pytest.mark.parametrize("expires_at", [None, datetime(2000, 1, 1, tzinfo=UTC)])
def test_own_user_groups_and_roles(mock_target, invoke_json, invoke_cli, expires_at):
    own = OwnUser(
        user_id="agent1",
        roles={"admin": make_role("admin")},
        groups=["eng", "ml"],
        user_expires_at=expires_at,
    )
    mock_target.client.users.get_my_user.return_value = own
    _, envelope = invoke_json("user get")
    expected: dict[str, object] = {
        "user_id": "agent1",
        "roles": ["admin"],
        "groups": ["eng", "ml"],
    }
    if expires_at is not None:
        expected["user_expires_at"] = expires_at.isoformat()
    assert envelope["data"] == expected
    assert envelope["metadata"]["command"] == "user get"

    text = invoke_cli("user get --no-json")
    assert text.exit_code == 0 and not text.stderr
    for token in ("agent1", "admin", "eng", "ml"):
        assert token in text.stdout
    if expires_at is None:
        assert "Expires" not in text.stdout
    else:
        assert expires_at.isoformat() in text.stdout


# Groups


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


@pytest.mark.parametrize(
    "argv",
    [
        ["group", "assign-role", "group:engineering"],
        ["role", "assign", "--group", "group:engineering"],
    ],
)
def test_grant_rejects_internal_group_subject(invoke_json, mock_target, argv):
    _, envelope = invoke_json([*argv, "--role", "reader"], expect_exit=2)
    error = envelope["error"]
    assert error["code"] == "CONFLICTING_OPTIONS" and "group:" in error["message"]
    mock_target.config.get_client.assert_not_called()


@pytest.mark.parametrize(
    "args,key,expected",
    [
        ("list", "groups", ["eng", "ml"]),
        ("list --role viewer", "groups", [{"group_id": "eng", "group_type": "oidc"}]),
        ("get eng", "roles", ["viewer"]),
        ("assign-role eng --role viewer", "status", "success"),
        ("revoke-role eng --role viewer", "status", "success"),
    ],
)
def test_group_commands(mock_target, invoke_json, args, key, expected):
    client = mock_target.client
    client.groups.oidc.get_known_group_names.return_value = ["ml", "eng"]
    client.roles.get_group_assignments.return_value = [
        SimpleNamespace(group_id="eng", group_type=SimpleNamespace(value="oidc"))
    ]
    client.groups.oidc.get_assigned_roles.return_value = {"viewer": make_role("viewer")}
    _, result = invoke_json(f"group {args}")
    assert result["data"][key] == expected
    if args.startswith(("assign-role", "revoke-role")):
        sdk_method = "assign_roles" if args.startswith("assign") else "revoke_roles"
        getattr(client.groups.oidc, sdk_method).assert_called_once_with(
            group_id="eng", role_names=["viewer"]
        )
