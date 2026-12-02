from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import click
import pytest
from click.testing import CliRunner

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
    cli_runner, tmp_path, command, manager, method
):
    with (
        patch("weaviate_cli.main.ConfigManager") as config,
        patch("weaviate_cli.runtime.prepare_sdk") as sdk,
        patch(manager) as manager_cls,
    ):
        getattr(manager_cls.return_value, method).return_value = {"tested": True}
        result = cli_runner.invoke(
            main, ["--env-file", str(tmp_path / "missing.env"), *command, "--json"]
        )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"] == {"tested": True}
    config.assert_not_called()
    sdk.assert_not_called()


def test_config_failure_honors_leaf_json_and_command(cli_runner, tmp_path):
    result = cli_runner.invoke(
        main,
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


def test_main_without_config_file(cli_runner):
    result = cli_runner.invoke(main)
    assert result.exit_code == 0


def test_main_with_non_existing_config_file(cli_runner):
    with patch("weaviate_cli.main.ConfigManager") as mock_config:
        result = cli_runner.invoke(
            main, ["--config-file", "test_config.json", "shard", "list"]
        )
        assert result.exit_code == 2
        payload = json.loads(result.stdout)
        assert payload["data"] is None
        assert payload["error"]["code"] == "USAGE_ERROR"
        assert (
            "Invalid value for '--config-file': Path 'test_config.json' does not exist"
            in payload["error"]["message"]
        )
        mock_config.assert_not_called()


def test_main_with_invalid_command(cli_runner):
    result = cli_runner.invoke(main, ["invalid_command"])
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "USAGE_ERROR"
    assert "No such command 'invalid_command'" in payload["error"]["message"]


def test_main_help_and_short_h(cli_runner):
    for flag in ("--help", "-h"):
        result = cli_runner.invoke(main, [flag])
        assert result.exit_code == 0
        assert "WEAVIATE_URL" in result.stdout
        assert "WEAVIATE_API_KEY" in result.stdout
        assert "--url" in result.stdout
        assert "--env-file" in result.stdout
        assert "--json" in result.stdout
        assert "/v1/mcp" in result.stdout


def test_main_passes_env_file_to_config_manager(cli_runner, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("WEAVIATE_URL=http://localhost:8080\n", encoding="utf-8")
    with patch("weaviate_cli.main.ConfigManager") as mock_config:
        mock_manager = MagicMock()
        mock_manager.list_collections.return_value = []
        with patch(
            "weaviate_cli.managers.collection_manager.CollectionManager",
            return_value=mock_manager,
        ):
            result = cli_runner.invoke(
                main, ["--env-file", str(env_file), "collection", "list"]
            )
    assert result.exit_code == 0
    assert mock_config.call_args.kwargs["env_file"] == str(env_file)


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


def test_rbac001_user_warning_is_filtered():
    import warnings

    from weaviate.warnings import _Warnings

    from weaviate_cli.sdk_warnings import configure_warning_filters

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        configure_warning_filters()
        _Warnings.unknown_permission_encountered({"action": "manage_namespaces"})
    assert caught == []


def test_main_passes_url_and_api_key_flags_to_config_manager(cli_runner):
    mock_client = MagicMock()
    mock_client.collections.list_all.return_value = {}
    mock_config = MagicMock()
    mock_config.get_client.return_value = mock_client

    with patch("weaviate_cli.main.ConfigManager", return_value=mock_config) as mock_cls:
        result = cli_runner.invoke(
            main,
            [
                "--url",
                "https://demo.weaviate.cloud",
                "--api-key",
                "secret",
                "collection",
                "list",
            ],
        )

    assert result.exit_code == 0, result.stdout
    mock_cls.assert_called_once_with(
        config_file=None,
        user=None,
        env_file=None,
        url="https://demo.weaviate.cloud",
        api_key="secret",
        grpc_url=None,
    )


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
        ["backup", "restore", "bk-1", "--backend", "s3"],
        ["replication", "delete", "--all"],
        ["shard", "update", "--all", "--status", "READONLY"],
    ],
)
def test_destructive_operations_require_yes(cli_runner: CliRunner, argv: list[str]):
    with patch("weaviate_cli.main.ConfigManager") as mock_cfg:
        result = cli_runner.invoke(main, argv)

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["data"] is None
    assert payload["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert "--yes" in payload["error"]["hint"]
    mock_cfg.return_value.get_client.assert_not_called()


@pytest.mark.parametrize(
    "argv",
    [
        ["collection", "delete", "Articles"],
        ["collection", "delete-vector", "Articles", "vec"],
        ["tenant", "delete", "some-tenant", "--collection", "Articles"],
        ["backup", "restore", "bk", "--include", "Articles"],
    ],
)
def test_confirmation_preserves_original_invocation(cli_runner, argv):
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = cli_runner.invoke(
            main, ["--url", "https://stage.test", "--api-key", "sentinel", *argv]
        )
    assert result.exit_code == 2
    hint = json.loads(result.stdout)["error"]["hint"]
    assert "same invocation with --yes" in hint
    assert "weaviatectl" not in hint
    assert "weaviate-cli" not in hint
    assert "sentinel" not in result.stdout + result.stderr
    config.return_value.get_client.assert_not_called()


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
    cli_runner, argv, option, subcommand
):
    result = cli_runner.invoke(main, argv)
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "USAGE_ERROR"
    hint = payload["error"]["hint"]
    assert f"Global option '{option}' must be passed before the subcommand" in hint
    assert f"weaviatectl {option} ... {subcommand}" in hint


def test_unknown_subcommand_option_keeps_standard_help_hint(cli_runner):
    result = cli_runner.invoke(main, ["status", "--not-a-real-flag"])
    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "USAGE_ERROR"
    assert (
        payload["error"]["hint"]
        == "Run 'weaviatectl status --help' for usage and options."
    )


def test_local_destroy_accepts_short_y_confirmation(cli_runner):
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
        result = cli_runner.invoke(main, ["local", "destroy", "-y"])
    assert result.exit_code == 0, result.output
    manager_cls.return_value.destroy.assert_called_once_with()
