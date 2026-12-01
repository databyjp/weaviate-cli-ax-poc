"""Version warnings are advisory; feature guards reject a whole unsupported request."""

import json
from unittest.mock import patch

import pytest

from weaviate_cli.main import main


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
    cli_runner, version, advice, status
):
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        client._connection.server_version = version
        response = client._connection.get.return_value
        response.status_code = status
        response.json.return_value = {"name": "role1", "permissions": []}
        result = cli_runner.invoke(main, ["--json", "role", "get", "role1"])
    assert result.exit_code == (0 if status == 200 else 4)
    metadata = json.loads(result.stdout)["metadata"]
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
def test_namespace_selector_must_be_explicit(cli_runner, selector):
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = cli_runner.invoke(
            main, ["role", "add-permission", "reader", "-p", selector, "--validate"]
        )
    assert result.exit_code == 2
    config.assert_not_called()


@pytest.mark.parametrize(
    "action", ["create", "add-permission", "revoke-permission", "check-permission"]
)
def test_namespace_guard_precedes_entire_batch(cli_runner, action):
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        client.get_meta.return_value = {"version": "1.39.17"}
        result = cli_runner.invoke(
            main,
            [
                "role",
                action,
                "reader",
                "-p",
                "read_mcp",
                "-p",
                "manage_namespaces:sales",
            ],
        )
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["code"] == "UNSUPPORTED_SERVER_VERSION"
    assert not client.roles.method_calls
