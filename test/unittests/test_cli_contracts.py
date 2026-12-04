from __future__ import annotations

import re
from unittest.mock import patch

import click
import pytest

from weaviate_cli.main import main
from weaviate_cli.runtime import AXGroup, ConfiguredCommand

_KEBAB = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_LEGACY_VERBS = {
    "create",
    "delete",
    "get",
    "update",
    "query",
    "restore",
    "cancel",
    "assign",
    "revoke",
    "benchmark",
}


@pytest.mark.parametrize(
    ("command", "manager", "method"),
    [
        (["local", "status"], "weaviate_cli.commands.local.LocalManager", "status"),
        (
            ["cloud", "list"],
            "weaviate_cli.commands.cloud.CloudManager",
            "list_clusters",
        ),
    ],
)
def test_lifecycle_command_skips_target_setup(
    mock_target, invoke_json, tmp_path, command, manager, method
):
    with (
        patch("weaviate_cli.runtime.prepare_sdk") as sdk,
        patch(manager) as manager_cls,
    ):
        getattr(manager_cls.return_value, method).return_value = {"tested": True}
        _, payload = invoke_json(
            ["--env-file", str(tmp_path / "missing.env"), *command, "--json"]
        )
    assert payload["data"] == {"tested": True}
    mock_target.factory.assert_not_called()
    sdk.assert_not_called()


def test_config_failure_honors_leaf_json_and_command(invoke_json, tmp_path):
    result, payload = invoke_json(
        [
            "--no-json",
            "--env-file",
            str(tmp_path / "missing.env"),
            "collection",
            "list",
            "--json",
        ],
        expect_exit=2,
    )
    assert payload["error"]["code"] == "ENV_FILE_NOT_FOUND"
    assert payload["metadata"] == {"command": "collection list", "exit_code": 2}
    assert result.stderr == ""


@pytest.mark.parametrize(
    "args,token",
    [
        (["invalid-command"], "invalid-command"),
        (["--config-file", "missing-profile", "shard", "list"], "--config-file"),
    ],
)
def test_usage_error_precedes_target_resolution(mock_target, invoke_json, args, token):
    _, payload = invoke_json(args, expect_exit=2)
    assert payload["data"] is None and payload["error"]["code"] == "USAGE_ERROR"
    assert token in payload["error"]["message"]
    mock_target.factory.assert_not_called()


def test_command_tree_structural_invariants():
    assert _LEGACY_VERBS.isdisjoint(main.commands)

    def _walk(cmd: click.Command, path: str) -> None:
        assert "-h" in (cmd.context_settings.get("help_option_names") or []), path
        for param in cmd.params:
            if isinstance(param, click.Option):
                for opt in param.opts + param.secondary_opts:
                    if opt.startswith("--"):
                        assert _KEBAB.fullmatch(opt[2:]), f"{path}: {opt}"
        if isinstance(cmd, click.Group):
            assert isinstance(cmd, AXGroup), path
            for sub_name, sub_cmd in cmd.commands.items():
                assert _KEBAB.fullmatch(sub_name), f"{path} {sub_name}"
                _walk(sub_cmd, f"{path} {sub_name}")
        else:
            assert isinstance(cmd, ConfiguredCommand), path
            options = [
                p
                for p in cmd.params
                if isinstance(p, click.Option) and "--json" in p.opts
            ]
            assert len(options) == 1, path
            option = options[0]
            assert option.name == "json_output" and option.default is None, path
            assert option.secondary_opts == ["--no-json"], path

    _walk(main, "weaviatectl")


def test_root_flags_forwarded_to_config_manager(tmp_path, invoke_json, mock_target):
    profile, env_file = tmp_path / "profile.json", tmp_path / ".env"
    profile.write_text("{}")
    env_file.touch()
    mock_target.client.collections.list_all.return_value = {}
    options = {
        "config_file": str(profile),
        "user": "reader",
        "env_file": str(env_file),
        "url": "https://demo.test",
        "api_key": "sentinel",
        "grpc_url": "grpcs://grpc.test",
    }
    argv = [
        arg
        for key, value in options.items()
        for arg in ("--" + key.replace("_", "-"), value)
    ]
    invoke_json([*argv, "collection", "list"])
    mock_target.factory.assert_called_once_with(**options)


@pytest.mark.parametrize(
    "argv",
    [
        ["alias", "delete", "live"],
        ["collection", "delete", "Articles"],
        ["collection", "delete-vector", "Articles", "title_vec"],
        [
            "collection",
            "delete-property-index",
            "Articles",
            "body",
            "--index-type",
            "searchable",
        ],
        ["tenant", "delete", "tenant-a", "--collection", "Articles"],
        ["role", "delete", "viewer"],
        ["user", "delete", "temp-user"],
        ["user", "update", "temp-user", "--deactivate", "--revoke-key"],
        ["user", "update", "temp-user", "--rotate-api-key", "--include-key"],
        ["backup", "restore", "bk-1", "--backend", "s3", "--include", "Articles"],
        ["replication", "delete", "--all"],
        ["shard", "update", "--all", "--status", "READONLY"],
    ],
)
def test_destructive_operations_require_yes(mock_target, invoke_json, argv: list[str]):
    result, payload = invoke_json(
        ["--url", "https://stage.test", "--api-key", "sentinel", *argv], expect_exit=2
    )
    assert payload["data"] is None
    assert payload["error"]["code"] == "CONFIRMATION_REQUIRED"
    mock_target.config.get_client.assert_not_called()
    hint = payload["error"]["hint"]
    assert "same invocation with --yes" in hint
    assert "sentinel" not in result.stdout + result.stderr
    assert "stage.test" not in hint and "--api-key" not in hint
    # A copyable replacement command without the root flags could mutate a different cluster.
    assert "weaviatectl " not in hint and "weaviate-cli " not in hint, hint


@pytest.mark.parametrize(
    ("argv", "expected_hints"),
    [
        (
            ["status", "--env-file", ".env"],
            (
                "Global option '--env-file' must be passed before the subcommand",
                "weaviatectl --env-file ... status",
            ),
        ),
        (
            ["collection", "list", "--url", "http://localhost:8080"],
            (
                "Global option '--url' must be passed before the subcommand",
                "weaviatectl --url ... collection list",
            ),
        ),
        (["status", "--not-a-real-flag"], ("status --help",)),
    ],
)
def test_unknown_option_hints_global_placement_or_help(
    invoke_json, argv, expected_hints
):
    _, payload = invoke_json(argv, expect_exit=2)
    assert payload["error"]["code"] == "USAGE_ERROR"
    hint = payload["error"]["hint"]
    for token in expected_hints:
        assert token in hint


@pytest.mark.parametrize(
    "command",
    [
        ["collection", "create", "--from-json", '{"class":"Books"}'],
        [
            "collection",
            "update",
            "Books",
            "--definition-json",
            '{"class":"Books","description":"new"}',
        ],
        [
            "collection",
            "add-property",
            "Books",
            "--name",
            "title",
            "--data-type",
            "text",
        ],
        ["collection", "add-vector", "Books", "title", "--vectorizer", "none"],
        [
            "role",
            "create",
            "--definition-json",
            '{"name":"reader","permissions":[{"action":"read_mcp"}]}',
        ],
        *(
            ["role", action, "reader", "--permissions-json", '[{"action":"read_mcp"}]']
            for action in ("add-permission", "revoke-permission", "check-permission")
        ),
    ],
)
def test_validate_never_loads_target(mock_target, invoke_json, command):
    mock_target.factory.side_effect = AssertionError("offline")
    _, payload = invoke_json([*command, "--validate"])
    data = payload["data"]
    assert data["valid"] and not data["cluster_checked"]
    mock_target.factory.assert_not_called()


@pytest.mark.parametrize(
    "command",
    [
        ["collection", "update", "Books", "--validate", "--dry-run"],
        ["collection", "create", "--template", "--dry-run"],
        ["collection", "create", "--dry-run", "--from-json", '{"name":"Books"}'],
        ["role", "get", "reader", "--raw", "--json"],
        ["role", "check-permission", "reader", "--permissions-json", "[]"],
        [
            "role",
            "add-permission",
            "../reader",
            "--permissions-json",
            '[{"action":"read_mcp"}]',
        ],
    ],
)
def test_mode_and_input_errors_precede_target_resolution(
    mock_target, invoke_json, command
):
    mock_target.factory.side_effect = AssertionError("unexpected config load")
    result, payload = invoke_json(command, expect_exit=2)
    assert result.stderr == ""
    assert payload["error"]
    mock_target.factory.assert_not_called()


def test_validate_text_without_target(mock_target, invoke_cli):
    result = invoke_cli(
        [
            "role",
            "create",
            "--definition-json",
            '{"name":"reader","permissions":[]}',
            "--validate",
            "--no-json",
        ]
    )
    assert result.exit_code == 0 and not result.stderr
    assert "valid" in result.stdout.lower()
    assert not result.stdout.lstrip().startswith("{")
    mock_target.factory.assert_not_called()


@pytest.mark.parametrize(
    "argv",
    [
        ["collection", "delete", "two names", "--yes"],
        ["collection", "delete-vector", "Books", "", "--yes"],
        [
            "collection",
            "delete-property-index",
            "Books",
            "two names",
            "--index-type",
            "searchable",
            "--yes",
        ],
        ["alias", "delete", "two names"],
        ["backup", "cancel", "two names"],
        ["backup", "create", "bk", "--include-users", " , "],
        ["backup", "create", "bk", "--include", ""],
        ["backup", "restore", "bk", "--yes", "--exclude", "ns1:Articles"],
        ["export", "create", "job", "--include", "ns1:Articles"],
        ["export", "create", "job", "--exclude", "Books,ns1:Articles"],
        ["replication", "delete", "not-a-uuid"],
        ["role", "delete", "two names", "--yes"],
        ["tenant", "get", "valid", "not a name", "--collection", "Books"],
        ["user", "delete", "two names", "--yes"],
    ],
)
def test_invalid_literal_target_rejected_before_connection(
    invoke_json, mock_target, argv
):
    _, payload = invoke_json(argv, expect_exit=2)
    assert payload["error"]["code"] == "USAGE_ERROR"
    mock_target.config.get_client.assert_not_called()
    mock_target.config.get_async_client.assert_not_called()
