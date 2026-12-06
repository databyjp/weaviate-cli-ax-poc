from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import patch

import click
import pytest
import yaml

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
_GUARDRAIL_FILE = Path(__file__).with_name("command_guardrails.yaml")
_GUARDRAILS = yaml.safe_load(_GUARDRAIL_FILE.read_text(encoding="utf-8"))


@pytest.mark.parametrize("command", _GUARDRAILS["requires confirmation"])
def test_command_requires_confirmation(mock_target, invoke_json, command):
    target, key = "https://stage.test", "sentinel"
    result, payload = invoke_json(
        f"--url {target} --api-key {key} {command}", expect_exit=2
    )

    assert payload["data"] is None
    assert payload["error"]["code"] == "CONFIRMATION_REQUIRED"
    mock_target.config.get_client.assert_not_called()
    mock_target.config.get_async_client.assert_not_called()

    hint = payload["error"]["hint"]
    assert "same invocation with --yes" in hint
    assert key not in result.stdout + result.stderr
    assert "stage.test" not in hint and "--api-key" not in hint
    # A replacement command without the original target flags could act on another cluster.
    assert "weaviatectl " not in hint and "weaviate-cli " not in hint


@pytest.mark.parametrize("command", _GUARDRAILS["validates offline"])
def test_command_validates_offline(mock_target, invoke_json, command):
    mock_target.factory.side_effect = AssertionError("validation must work offline")
    _, payload = invoke_json(command)

    assert payload["data"]["valid"] is True
    assert payload["data"]["cluster_checked"] is False
    mock_target.factory.assert_not_called()


@pytest.mark.parametrize(
    ("stage", "code", "command"),
    [
        (stage, code, command)
        for stage, cases in _GUARDRAILS["rejects invalid input"].items()
        for code, commands in cases.items()
        for command in commands
    ],
)
def test_command_rejects_invalid_input(mock_target, invoke_json, stage, code, command):
    result, payload = invoke_json(command, expect_exit=2)

    assert result.stderr == ""
    assert payload["data"] is None
    assert payload["error"]["code"] == code
    mock_target.config.get_client.assert_not_called()
    mock_target.config.get_async_client.assert_not_called()
    if stage == "before loading a target":
        mock_target.factory.assert_not_called()
    else:
        assert stage == "before connecting"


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
