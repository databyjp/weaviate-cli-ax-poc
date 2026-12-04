import json
import uuid

import pytest
import weaviate
from semver import Version

from weaviate_cli.managers.user_manager import UserManager


@pytest.fixture
def user_manager(client: weaviate.WeaviateClient) -> UserManager:
    return UserManager(client)


def test_namespace_permission_inventory_and_mutations(client, invoke_cli, invoke_json):
    def role(*args, expect_exit=0):
        _, payload = invoke_json(["--json", "role", *args], expect_exit=expect_exit)
        return payload

    assert role("get", "root")["data"]["permissions"]["namespaces"] == [
        {"namespace": "*", "actions": ["manage_namespaces"]}
    ]
    name = f"compat-{uuid.uuid4().hex}"
    definition = {
        "name": name,
        "permissions": [
            {"action": "read_cluster"},
            {
                "action": "read_data",
                "data": {"collection": "Articles", "tenant": "acme"},
            },
        ],
    }
    created = invoke_cli(
        ["--json", "role", "create", "--definition-json", json.dumps(definition)]
    )
    try:
        assert created.exit_code == 0, (created.stdout, created.stderr)
        assert created.stderr == ""
        export = invoke_cli(["role", "get", name, "--raw"])
        assert export.exit_code == 0, (export.stdout, export.stderr)
        exported = json.loads(export.stdout)
        assert exported["name"] == name
        [data_permission] = [
            p for p in exported["permissions"] if p["action"] == "read_data"
        ]
        assert data_permission["data"]["collection"] == "Articles"
        assert data_permission["data"]["tenant"] == "acme"
        ga = Version.parse(client.get_meta()["version"]) >= Version(1, 40, 0)
        permissions_json = json.dumps(
            [{"action": "manage_namespaces", "namespaces": {"namespace": "sales"}}]
        )
        for action in ("add-permission", "revoke-permission"):
            result = role(
                action,
                name,
                "--permissions-json",
                permissions_json,
                expect_exit=0 if ga else 2,
            )
            if not ga:
                assert result["error"]["code"] == "UNSUPPORTED_SERVER_VERSION"
            scopes = role("get", name)["data"]["permissions"]
            assert scopes["cluster"] == [{"actions": ["read_cluster"]}]
            expected_scopes = (
                [{"namespace": "sales", "actions": ["manage_namespaces"]}]
                if ga and action == "add-permission"
                else []
            )
            assert scopes.get("namespaces", []) == expected_scopes
    finally:
        if created.exit_code == 0:
            client.roles.delete(role_name=name)


def test_user_lifecycle(user_manager: UserManager):
    user_name = f"tmp_weaviate_cli_user_{uuid.uuid4().hex}"
    created = False
    try:
        api_key = user_manager.create_user(user_name=user_name)
        created = True
        assert user_name in [user.user_id for user in user_manager.get_all_users()]
        assert api_key is not None

        new_api_key = user_manager.update_user(user_name=user_name, rotate_api_key=True)
        assert new_api_key is not None
        assert new_api_key != api_key

        user_manager.update_user(user_name=user_name, deactivate=True)
        user = user_manager.get_user(user_name=user_name)
        assert getattr(user, "active", None) is False

        user_manager.update_user(user_name=user_name, activate=True)
        user = user_manager.get_user(user_name=user_name)
        assert getattr(user, "active", None) is True
    finally:
        if created:
            user_manager.delete_user(user_name=user_name)
            assert user_name not in [
                user.user_id for user in user_manager.get_all_users()
            ]
