"""Version warnings are advisory; feature guards reject a whole unsupported request."""

import json

import pytest


@pytest.mark.parametrize(
    "status,version,advice",
    [
        (200, "1.38.17", "upgrading Weaviate"),
        (200, "1.39.0", None),
        (200, "1.41.99", None),
        (200, "1.42.0", "newer weaviatectl"),
        (200, None, None),
        (404, "1.38.17", "upgrading Weaviate"),
    ],
)
def test_role_get_version_warning_preserves_exit_code(
    mock_target, invoke_json, version, advice, status
):
    client = mock_target.client
    client._connection.server_version = version
    response = client._connection.get.return_value
    response.status_code = status
    response.json.return_value = {"name": "role1", "permissions": []}
    result, envelope = invoke_json(
        "role get role1", expect_exit=0 if status == 200 else 4, allow_stderr=True
    )
    assert result.exit_code == (0 if status == 200 else 4)
    metadata = envelope["metadata"]
    if advice:
        [warning] = metadata["warnings"]
        assert advice in warning and version in warning
        assert result.stderr == f"Warning: {warning}\n"
    else:
        assert "warnings" not in metadata and not result.stderr
    client.get_meta.assert_not_called()


@pytest.mark.parametrize(
    "scope",
    [{}, {"namespaces": {"namespace": ""}}],
)
def test_namespace_selector_must_be_explicit(mock_target, invoke_json, scope):
    args = [
        "role",
        "add-permission",
        "reader",
        "--permissions-json",
        json.dumps([{"action": "manage_namespaces", **scope}]),
        "--validate",
    ]
    _, envelope = invoke_json(args, expect_exit=2)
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
    args = (
        [
            "--definition-json",
            json.dumps({"name": "reader", "permissions": permissions}),
        ]
        if action == "create"
        else ["reader", "--permissions-json", json.dumps(permissions)]
    )
    _, envelope = invoke_json(["role", action, *args], expect_exit=2)
    assert envelope["error"]["code"] == "UNSUPPORTED_SERVER_VERSION"
    client._connection.post.assert_not_called()
