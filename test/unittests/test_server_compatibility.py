"""Version warnings are advisory; feature guards reject a whole unsupported request."""

import pytest


@pytest.mark.parametrize(
    ("version", "advice"),
    [
        ("1.38.17", "upgrading Weaviate"),
        ("1.39.0", None),
        ("1.41.99", None),
        ("1.42.0", "newer weaviatectl"),
        (None, None),
    ],
)
@pytest.mark.parametrize("status", [200, 404])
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
    "selector",
    [
        "manage_namespaces",
        "manage_namespaces:",
        "manage_namespaces:sales,",
        "manage_namespaces:sales:extra",
    ],
)
def test_namespace_selector_must_be_explicit(mock_target, invoke_json, selector):
    result, _ = invoke_json(
        ["role", "add-permission", "reader", "-p", selector, "--validate"],
        expect_exit=2,
    )
    assert result.exit_code == 2
    mock_target.factory.assert_not_called()


@pytest.mark.parametrize(
    "action", ["create", "add-permission", "revoke-permission", "check-permission"]
)
def test_namespace_guard_precedes_entire_batch(mock_target, invoke_json, action):
    client = mock_target.client
    client.get_meta.return_value = {"version": "1.39.17"}
    result, envelope = invoke_json(
        [
            "role",
            action,
            "reader",
            "-p",
            "read_mcp",
            "-p",
            "manage_namespaces:sales",
        ],
        expect_exit=2,
    )
    assert result.exit_code == 2
    assert envelope["error"]["code"] == "UNSUPPORTED_SERVER_VERSION"
    assert not client.roles.method_calls
