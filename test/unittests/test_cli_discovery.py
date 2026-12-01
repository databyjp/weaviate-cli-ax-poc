"""Discovery must work in a fresh interpreter, outside pytest's SDK import cache."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import click
import pytest
from click.shell_completion import BashComplete

from weaviate_cli.commands.collection import collection_group
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.main import main
from weaviate_cli.specs.collection import (
    VALID_DISTANCE_METRICS,
    VALID_FILTER_STRATEGIES,
    VALID_TOKENIZATIONS,
    VALID_VECTOR_INDEX_TYPES,
)

_CLI_WITHOUT_SDK = """\
import sys

class RejectSDK:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'weaviate' or fullname.startswith('weaviate.'):
            sys.exit(f'CLI attempted to import {fullname}')

sys.meta_path.insert(0, RejectSDK())
from weaviate_cli.main import main
main(prog_name='weaviate-cli')
"""


def invoke_without_sdk(args, env):
    return subprocess.run(
        [sys.executable, "-c", _CLI_WITHOUT_SDK, *args],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )


@pytest.fixture
def malformed_profile_env(tmp_path):
    profile = tmp_path / ".config/weaviate/config.json"
    profile.parent.mkdir(parents=True)
    profile.write_text("{", encoding="utf-8")
    return {
        **{k: v for k, v in os.environ.items() if not k.startswith("WEAVIATE_")},
        "HOME": str(tmp_path),
    }


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--help"], "Usage: weaviate-cli"),
        (["--version"], "Weaviate CLI version"),
        (["collection", "-h"], "Usage: weaviate-cli collection"),
        (["collection", "add-vector", "--help"], "--filter-strategy"),
        (["user", "create", "--help"], "--expires-at"),
        (["user", "update", "--help"], "--clear-expiry"),
        (["guide"], "# weaviate-cli guide"),
        (["guide", "role"], "# weaviate-cli guide: role"),
        (["guide", "--schema"], '"path": "weaviate-cli collection add-vector"'),
        (["guide", "--schema", "backup"], '"path": "weaviate-cli backup restore"'),
    ],
)
def test_cli_discovery_without_sdk_or_profile(malformed_profile_env, args, expected):
    result = invoke_without_sdk(args, malformed_profile_env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr == ""
    assert expected in result.stdout


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--json", "config", "show"], '"slow_connection": true'),
        (["mcp", "config", "--raw"], '"mcpServers"'),
        (["local", "template"], "services:"),
    ],
)
def test_configured_commands_without_sdk(monkeypatch, tmp_path, args, expected):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SLOW_CONNECTION", "1")
    env = {k: v for k, v in os.environ.items() if not k.startswith("WEAVIATE_")}
    result = invoke_without_sdk(args, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr == ""
    assert expected in result.stdout


def test_config_read_failure_without_sdk(malformed_profile_env):
    profile = Path(malformed_profile_env["HOME"]) / ".config/weaviate/config.json"
    profile.unlink()
    profile.mkdir()
    result = invoke_without_sdk(["--json", "config", "show"], malformed_profile_env)
    assert result.returncode == 1
    assert result.stderr == ""
    assert json.loads(result.stdout)["error"]["code"] == "RUNTIME_ERROR"


@pytest.mark.parametrize(
    ("argv", "error_code", "command"),
    [
        (["config", "show"], "INVALID_CONFIG", "config show"),
        (["collection", "get"], "USAGE_ERROR", "collection get"),
    ],
)
def test_cli_parses_command_before_loading_profile(
    malformed_profile_env, argv, error_code, command
):
    result = invoke_without_sdk(["--json", *argv], malformed_profile_env)
    assert result.returncode == 2
    assert result.stderr == ""
    payload = json.loads(result.stdout)
    assert payload["data"] is None
    assert payload["error"]["code"] == error_code
    assert payload["metadata"] == {"command": command, "exit_code": 2}


def test_new_role_name_completion_without_sdk(malformed_profile_env):
    result = invoke_without_sdk(
        [],
        {
            **malformed_profile_env,
            "_WEAVIATE_CLI_COMPLETE": "bash_complete",
            "COMP_WORDS": "weaviate-cli role create rea",
            "COMP_CWORD": "3",
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == ""
    assert result.stderr == ""


@pytest.mark.parametrize("group", ["collection", "role"])
def test_dynamic_name_completion_uses_root_target(tmp_path, monkeypatch, group):
    profile = tmp_path / "team profile.json"
    profile.write_text("{}")
    args = [
        "--config-file",
        str(profile),
        "--user",
        "reader",
        "--env-file",
        "team.env",
        "--url=https://selected.invalid",
        "--grpc-url",
        "grpcs://grpc.selected.invalid",
        "--api-key",
        "test-key",
        "--json",
        group,
        "get",
    ]
    monkeypatch.delenv("COMP_WORDS", raising=False)
    completion = BashComplete(main, {}, "weaviate-cli", "_WEAVIATE_CLI_COMPLETE")
    with (
        patch("weaviate_cli.completion.complete.ConfigManager") as config,
        patch("weaviate_cli.completion.complete.prepare_sdk") as prepare,
    ):
        client = config.return_value.get_client.return_value
        if group == "collection":
            client.collections.list_all.return_value = {"Readers": None, "Books": None}
        else:
            client.roles.list_all.return_value = {
                n: SimpleNamespace(name=n) for n in ("Readers", "Editors")
            }
        matches = completion.get_completions(args, "rea")

    config.assert_called_once_with(
        config_file=str(profile),
        user="reader",
        env_file="team.env",
        url="https://selected.invalid",
        grpc_url="grpcs://grpc.selected.invalid",
        api_key="test-key",
    )

    assert [m.value for m in matches] == ["Readers"]
    prepare.assert_called_once_with()
    client.close.assert_called_once_with()


@pytest.mark.parametrize("group", ["collection", "role"])
@pytest.mark.parametrize("failure", ["config", "connect", "list"])
def test_dynamic_name_completion_returns_no_matches_on_failure(group, failure, capsys):
    completion = BashComplete(main, {}, "weaviate-cli", "_WEAVIATE_CLI_COMPLETE")
    with patch("weaviate_cli.completion.complete.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        if failure == "config":
            config.side_effect = CLIError(
                "INVALID_CONFIG", "Invalid profile.", exit_code=ExitCode.USAGE
            )
        elif failure == "connect":
            config.return_value.get_client.side_effect = ConnectionError("offline")
        else:
            listing = client.roles if group == "role" else client.collections
            listing.list_all.side_effect = RuntimeError("forbidden")
        assert completion.get_completions([group, "get"], "rea") == []
        if failure == "list":
            client.close.assert_called_once_with()
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("group", ["collection", "role"])
def test_invalid_explicit_profile_never_completes_from_default(tmp_path, group):
    completion = BashComplete(main, {}, "weaviate-cli", "_WEAVIATE_CLI_COMPLETE")
    args = ["--config-file", str(tmp_path / "missing.json"), group, "get"]
    with patch("weaviate_cli.completion.complete.ConfigManager") as config:
        assert completion.get_completions(args, "rea") == []
    config.assert_not_called()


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
