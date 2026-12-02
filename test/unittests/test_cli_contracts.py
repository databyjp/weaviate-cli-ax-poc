from __future__ import annotations

import json
from unittest.mock import patch

import click
import pytest

from weaviate_cli.commands.collection import collection_group
from weaviate_cli.main import main
from weaviate_cli.runtime import AXGroup
from weaviate_cli.specs.collection import (
    VALID_DISTANCE_METRICS,
    VALID_FILTER_STRATEGIES,
    VALID_TOKENIZATIONS,
    VALID_VECTOR_INDEX_TYPES,
)


@pytest.mark.parametrize(
    ("command", "flag", "sdk_values"),
    [
        ("add-property", "--tokenization", VALID_TOKENIZATIONS),
        ("add-vector", "--vector-index", VALID_VECTOR_INDEX_TYPES),
        ("add-vector", "--distance", VALID_DISTANCE_METRICS),
        ("add-vector", "--filter-strategy", VALID_FILTER_STRATEGIES),
        ("update", "--filter-strategy", VALID_FILTER_STRATEGIES),
    ],
)
def test_collection_flag_choices_match_sdk(command, flag, sdk_values):
    opt = next(p for p in collection_group.commands[command].params if flag in p.opts)
    assert isinstance(opt.type, click.Choice)
    assert list(opt.type.choices) == sorted(sdk_values)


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
    invoke_cli, tmp_path, command, manager, method
):
    with (
        patch("weaviate_cli.main.ConfigManager") as config,
        patch("weaviate_cli.runtime.prepare_sdk") as sdk,
        patch(manager) as manager_cls,
    ):
        getattr(manager_cls.return_value, method).return_value = {"tested": True}
        result = invoke_cli(
            ["--env-file", str(tmp_path / "missing.env"), *command, "--json"]
        )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"] == {"tested": True}
    config.assert_not_called()
    sdk.assert_not_called()


def test_config_failure_honors_leaf_json_and_command(invoke_cli, tmp_path):
    result = invoke_cli(
        [
            "--no-json",
            "--env-file",
            str(tmp_path / "missing.env"),
            "collection",
            "list",
            "--json",
        ],
    )
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "ENV_FILE_NOT_FOUND"
    assert payload["metadata"] == {
        "command": "collection list",
        "exit_code": result.exit_code,
    }
    assert result.exit_code != 0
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


def test_main_help_and_short_h(invoke_cli):
    for flag in ("--help", "-h"):
        result = invoke_cli([flag])
        assert result.exit_code == 0
        assert (
            "weaviatectl guide [topic]" in result.stdout
            and "guide main" not in result.stdout
        )
        assert "WEAVIATE_URL" in result.stdout
        assert "WEAVIATE_API_KEY" in result.stdout
        assert "--url" in result.stdout
        assert "--env-file" in result.stdout
        assert "--json" in result.stdout
        assert "/v1/mcp" in result.stdout


def test_main_noun_verb_commands_registered():
    expected_groups = {
        "config": {"show"},
        "mcp": {"config"},
        "local": {"start", "template", "stop", "status", "logs", "destroy"},
        "cloud": {
            "install-wcloud",
            "login",
            "whoami",
            "logout",
            "regions",
            "create",
            "list",
            "get",
            "status",
        },
        "collection": {
            "create",
            "list",
            "count",
            "get",
            "add-property",
            "add-vector",
            "delete-vector",
            "delete-property-index",
            "update",
            "delete",
        },
        "tenant": {"create", "list", "get", "update", "delete"},
        "alias": {"create", "list", "get", "update", "delete"},
        "node": {"list", "stats"},
        "shard": {"list", "update", "state"},
        "replication": {"create", "list", "get", "cancel", "delete"},
        "backup": {"list", "create", "get", "restore", "cancel"},
        "export": {"create", "get", "cancel"},
        "role": {
            "create",
            "list",
            "get",
            "delete",
            "assign",
            "revoke",
            "add-permission",
            "revoke-permission",
            "check-permission",
        },
        "user": {"create", "list", "get", "update", "delete"},
        "group": {"list", "get", "assign-role", "revoke-role"},
    }
    expected_top_commands = {"status", "guide"}
    assert (
        set(main.commands.keys()) == set(expected_groups.keys()) | expected_top_commands
    )

    for legacy in (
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
    ):
        assert legacy not in main.commands

    for group_name, expected_subs in expected_groups.items():
        group = main.commands[group_name]
        assert isinstance(group, AXGroup)
        assert set(group.commands.keys()) == expected_subs

    for top_name in expected_top_commands:
        cmd = main.commands[top_name]
        assert isinstance(cmd, click.Command)
        assert not isinstance(cmd, click.Group)


def test_all_cli_options_are_kebab_case():
    """Every long option across the entire CLI command tree must be kebab-case."""
    offenders: list[str] = []

    def _walk(cmd: click.Command, path: str) -> None:
        for param in cmd.params:
            if isinstance(param, click.Option):
                for opt in param.opts + param.secondary_opts:
                    if opt.startswith("--") and "_" in opt:
                        offenders.append(f"{path}: {opt}")
        if isinstance(cmd, click.Group):
            for sub_name, sub_cmd in cmd.commands.items():
                _walk(sub_cmd, f"{path} {sub_name}")

    _walk(main, "weaviatectl")
    assert offenders == [], f"Found non-kebab-case options: {offenders}"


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


def test_every_command_supports_short_help_and_json_flag():
    """Every command in the CLI tree must support -h and (for leaf commands) --json/--no-json."""

    def _walk(cmd: click.Command, path: str) -> None:
        assert "-h" in (cmd.context_settings.get("help_option_names") or []), (
            f"Missing -h help_option_names on {path}"
        )
        if isinstance(cmd, click.Group):
            for name, sub in cmd.commands.items():
                _walk(sub, f"{path} {name}")
        else:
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


@pytest.mark.parametrize(
    "argv",
    [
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
def test_destructive_operations_require_yes(invoke_cli, argv: list[str]):
    with patch("weaviate_cli.main.ConfigManager") as mock_cfg:
        result = invoke_cli(
            ["--url", "https://stage.test", "--api-key", "sentinel", *argv]
        )

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["data"] is None
    assert payload["error"]["code"] == "CONFIRMATION_REQUIRED"
    mock_cfg.return_value.get_client.assert_not_called()
    hint = payload["error"]["hint"]
    assert "same invocation with --yes" in hint
    assert "sentinel" not in result.stdout + result.stderr
    assert "stage.test" not in hint and "--api-key" not in hint
    # A copyable replacement command without the root flags could mutate a different cluster.
    assert "weaviatectl " not in hint and "weaviate-cli " not in hint, hint


@pytest.mark.parametrize(
    ("argv", "option", "subcommand"),
    [
        (["status", "--env-file", ".env"], "--env-file", "status"),
        (
            ["collection", "list", "--url", "http://localhost:8080"],
            "--url",
            "collection list",
        ),
    ],
)
def test_root_option_after_subcommand_hints_placement(
    invoke_cli, argv, option, subcommand
):
    result = invoke_cli(argv)
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "USAGE_ERROR"
    hint = payload["error"]["hint"]
    assert f"Global option '{option}' must be passed before the subcommand" in hint
    assert f"weaviatectl {option} ... {subcommand}" in hint


def test_unknown_subcommand_option_keeps_standard_help_hint(invoke_cli):
    result = invoke_cli(["status", "--not-a-real-flag"])
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "USAGE_ERROR"
    assert "status --help" in payload["error"]["hint"]


def test_local_destroy_accepts_short_y_confirmation(invoke_cli):
    with patch("weaviate_cli.commands.local.LocalManager") as manager_cls:
        manager_cls.return_value.destroy.return_value = {
            "project": "weaviate-cli-local",
            "destroyed": True,
            "already_absent": False,
            "removed_containers": ["c1"],
            "removed_networks": [],
            "removed_volumes": [],
            "warnings": [],
        }
        result = invoke_cli(["local", "destroy", "-y"])
    assert result.exit_code == 0, result.output
    manager_cls.return_value.destroy.assert_called_once_with()


@pytest.mark.parametrize(
    "command, code",
    [
        ("collection delete", "USAGE_ERROR"),
        ("collection update", "USAGE_ERROR"),
        ("backup create", "USAGE_ERROR"),
        ("backup get", "USAGE_ERROR"),
        ("backup restore", "USAGE_ERROR"),
        ("tenant list", "USAGE_ERROR"),
        ("tenant update tenant-a --collection Books", "USAGE_ERROR"),
        ("shard update", "MISSING_TARGET"),
    ],
)
def test_missing_required_input_never_connects(invoke_cli, command, code):
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = invoke_cli(command)
    assert result.stderr == ""
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["code"] == code
    config.return_value.get_client.assert_not_called()


@pytest.mark.parametrize(
    "command",
    [
        ["collection", "create", "Books", "--from-json", "{}"],
        ["collection", "update", "Books", "--from-json", '{"description":"new"}'],
        ["collection", "update", "Books", "--auto-tenant-creation", "true"],
        [
            "collection",
            "update",
            "Books",
            "--vector-index",
            "hnsw",
            "--vector-name",
            "unknown",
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
        *(
            ["role", action, "reader", "-p", "read_mcp"]
            for action in ("create", "add-permission", "revoke-permission")
        ),
    ],
)
def test_validate_never_loads_target(mock_target, invoke_cli, command):
    mock_target.factory.side_effect = AssertionError("offline")
    result = invoke_cli([*command, "--validate"])

    assert result.exit_code == 0, result.stdout
    assert result.stderr == ""
    data = json.loads(result.stdout)["data"]
    assert data["valid"] and not data["cluster_checked"]

    mock_target.factory.assert_not_called()


@pytest.mark.parametrize(
    "command",
    [
        ["collection", action, "Books", "--validate", "--dry-run"]
        for action in ("create", "update", "add-property", "add-vector")
    ]
    + [
        ["collection", "create", "--template", "--dry-run"],
        ["collection", "create", "--check-cluster"],
        ["collection", "get", "Books", "--dry-run"],
        ["collection", "delete", "Books", "--validate"],
        ["collection", "create", "--dry-run", "--from-json", '{"name":"Books"}'],
        [
            "collection",
            "update",
            "Books",
            "--from-json",
            '{"class":"Renamed"}',
            "--dry-run",
        ],
        ["collection", "update", "Books", "--vector-name", "x", "--dry-run"],
        ["collection", "update", "Books", "--rq-bits", "3", "--dry-run"],
        ["collection", "add-vector", "Books", "title", "--rq-bits", "3", "--dry-run"],
        ["collection", "add-property", "Books", "--from-json", "{}", "--validate"],
        ["role", "create", "reader", "-p", "read_mcp", "-p", "invalid", "--validate"],
    ],
)
def test_mode_and_input_errors_precede_target_resolution(
    mock_target, invoke_cli, command
):
    mock_target.factory.side_effect = AssertionError("unexpected config load")
    result = invoke_cli(command)
    assert result.stderr == ""
    assert result.exit_code == 2, result.stdout
    assert json.loads(result.stdout)["error"]
    mock_target.factory.assert_not_called()


def test_validate_text_without_target(mock_target, invoke_cli):
    result = invoke_cli("role create reader -p read_mcp --validate --no-json")
    assert result.exit_code == 0 and not result.stderr
    assert result.stdout.strip() == "Input valid; cluster not checked"
    mock_target.factory.assert_not_called()
