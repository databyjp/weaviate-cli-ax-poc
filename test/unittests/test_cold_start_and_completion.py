"""CLI discovery must work in a fresh interpreter, outside pytest's SDK import cache.

One subprocess imports the CLI with SDK imports rejected, runs every cold-start
case through CliRunner, and reports per-case results that the tests below assert.
"""

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import patch

import pytest
from click.shell_completion import BashComplete

from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.main import main

# Runs in a fresh interpreter. Click must stay unimported until the resolver check,
# and the finder records SDK imports instead of exiting, because CliRunner would
# swallow SystemExit and a rejected module never reaches sys.modules.
_COLD_START_BATCH = """\
import json
import os
import sys

blocked = []


class RejectSDK:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "weaviate" or fullname.startswith("weaviate."):
            blocked.append(fullname)
            raise ModuleNotFoundError(f"Blocked SDK import: {fullname}", name=fullname)


sys.meta_path.insert(0, RejectSDK())
cases = json.load(sys.stdin)

from weaviate_cli.config.resolve import resolve_connection

resolve_connection(env={})
results = {
    "resolver_imports": sorted({"click", "weaviate"} & set(sys.modules)),
    "resolver_blocked": list(blocked),
}

from click.testing import CliRunner

from weaviate_cli.main import main

results["import_blocked"] = list(blocked)
results["import_weaviate_modules"] = [
    m for m in sys.modules if m == "weaviate" or m.startswith("weaviate.")
]

runner = CliRunner(mix_stderr=False)
for case in cases:
    blocked.clear()
    os.environ.clear()
    os.environ.update(case["env"])
    result = runner.invoke(main, case["args"], prog_name="weaviatectl")
    exception = result.exception
    results[case["id"]] = {
        "exit_code": result.exit_code,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "blocked": list(blocked),
        "exception": None
        if exception is None or isinstance(exception, SystemExit)
        else repr(exception),
    }

print(json.dumps(results))
"""

Home = Literal["malformed_profile", "profile_is_directory", "empty"]


@dataclass(frozen=True)
class ColdStartCase:
    id: str
    args: tuple[str, ...]
    home: Home
    env: dict[str, str] = field(default_factory=dict)


def _discovery(id: str, *args: str) -> ColdStartCase:
    return ColdStartCase(id, args, "malformed_profile")


_DISCOVERY_CASES = [
    (_discovery("help", "--help"), "Usage: weaviatectl"),
    (_discovery("version", "--version"), "weaviatectl version"),
    (_discovery("collection-h", "collection", "-h"), "Usage: weaviatectl collection"),
    (
        _discovery("add-vector-help", "collection", "add-vector", "--help"),
        "--filter-strategy",
    ),
    (_discovery("user-create-help", "user", "create", "--help"), "--expires-at"),
    (_discovery("user-update-help", "user", "update", "--help"), "--clear-expiry"),
    (_discovery("guide", "guide"), "# weaviatectl guide"),
    (_discovery("guide-role", "guide", "role"), "# weaviatectl guide: role"),
    (
        _discovery("guide-schema-all", "guide", "--schema"),
        '"path": "weaviatectl collection add-vector"',
    ),
    (
        _discovery("guide-schema-backup", "guide", "--schema", "backup"),
        '"path": "weaviatectl backup restore"',
    ),
]


def _configured(id: str, *args: str) -> ColdStartCase:
    return ColdStartCase(id, args, "empty", {"SLOW_CONNECTION": "1"})


_CONFIGURED_CASES = [
    (_configured("config-show", "--json", "config", "show"), '"slow_connection": true'),
    (_configured("mcp-config-raw", "mcp", "config", "--raw"), '"mcpServers"'),
    (_configured("local-template", "local", "template"), "services:"),
]

_CONFIG_READ_FAILURE = ColdStartCase(
    "config-read-failure", ("--json", "config", "show"), "profile_is_directory"
)

_PARSE_BEFORE_PROFILE_CASES = [
    (
        _discovery("parse-config-show", "--json", "config", "show"),
        "INVALID_CONFIG",
        "config show",
    ),
    (
        _discovery("parse-collection-get", "--json", "collection", "get"),
        "USAGE_ERROR",
        "collection get",
    ),
]

_NEW_ROLE_NAME_COMPLETION = ColdStartCase(
    "new-role-name-completion",
    (),
    "malformed_profile",
    {
        "_WEAVIATECTL_COMPLETE": "bash_complete",
        "COMP_WORDS": "weaviatectl role create rea",
        "COMP_CWORD": "3",
    },
)

_ALL_CASES = [
    *(case for case, _ in _DISCOVERY_CASES),
    *(case for case, _ in _CONFIGURED_CASES),
    _CONFIG_READ_FAILURE,
    *(case for case, _, _ in _PARSE_BEFORE_PROFILE_CASES),
    _NEW_ROLE_NAME_COMPLETION,
]


def _make_homes(root: Path) -> dict[Home, Path]:
    homes: dict[Home, Path] = {}
    for home in ("malformed_profile", "profile_is_directory", "empty"):
        homes[home] = root / home
        homes[home].mkdir()
    malformed = homes["malformed_profile"] / ".config/weaviate/config.json"
    malformed.parent.mkdir(parents=True)
    malformed.write_text("{", encoding="utf-8")
    (homes["profile_is_directory"] / ".config/weaviate/config.json").mkdir(parents=True)
    return homes


@pytest.fixture(scope="module")
def cold_start_results(tmp_path_factory) -> dict[str, Any]:
    homes = _make_homes(tmp_path_factory.mktemp("cold-start"))
    base_env = {k: v for k, v in os.environ.items() if not k.startswith("WEAVIATE_")}
    cases = [
        {
            "id": case.id,
            "args": list(case.args),
            "env": {**base_env, "HOME": str(homes[case.home]), **case.env},
        }
        for case in _ALL_CASES
    ]
    proc = subprocess.run(
        [sys.executable, "-c", _COLD_START_BATCH],
        cwd=Path(__file__).resolve().parents[2],
        env={**base_env, "HOME": str(homes["empty"])},
        input=json.dumps(cases),
        capture_output=True,
        text=True,
        timeout=30,
    )
    # Import-time output escapes CliRunner capture, so it must be empty here.
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stderr == ""
    return json.loads(proc.stdout)


def _case_result(results: dict[str, Any], case: ColdStartCase) -> dict[str, Any]:
    outcome = results[case.id]
    assert outcome["blocked"] == []
    assert outcome["exception"] is None, outcome["exception"]
    return outcome


def test_resolving_does_not_import_click_or_sdk(cold_start_results):
    assert cold_start_results["resolver_imports"] == []
    assert cold_start_results["resolver_blocked"] == []


def test_cli_import_does_not_import_sdk(cold_start_results):
    assert cold_start_results["import_blocked"] == []
    assert cold_start_results["import_weaviate_modules"] == []


@pytest.mark.parametrize(
    ("case", "expected"),
    [pytest.param(case, expected, id=case.id) for case, expected in _DISCOVERY_CASES],
)
def test_cli_discovery_without_sdk_or_profile(cold_start_results, case, expected):
    result = _case_result(cold_start_results, case)
    assert result["exit_code"] == 0, result["stdout"] + result["stderr"]
    assert result["stderr"] == ""
    assert expected in result["stdout"]


@pytest.mark.parametrize(
    ("case", "expected"),
    [pytest.param(case, expected, id=case.id) for case, expected in _CONFIGURED_CASES],
)
def test_configured_commands_without_sdk(cold_start_results, case, expected):
    result = _case_result(cold_start_results, case)
    assert result["exit_code"] == 0, result["stdout"] + result["stderr"]
    assert result["stderr"] == ""
    assert expected in result["stdout"]


def test_config_read_failure_without_sdk(cold_start_results):
    result = _case_result(cold_start_results, _CONFIG_READ_FAILURE)
    assert result["exit_code"] == 1
    assert result["stderr"] == ""
    assert json.loads(result["stdout"])["error"]["code"] == "RUNTIME_ERROR"


@pytest.mark.parametrize(
    ("case", "error_code", "command"),
    [
        pytest.param(case, error_code, command, id=case.id)
        for case, error_code, command in _PARSE_BEFORE_PROFILE_CASES
    ],
)
def test_cli_parses_command_before_loading_profile(
    cold_start_results, case, error_code, command
):
    result = _case_result(cold_start_results, case)
    assert result["exit_code"] == 2
    assert result["stderr"] == ""
    payload = json.loads(result["stdout"])
    assert payload["data"] is None
    assert payload["error"]["code"] == error_code
    assert payload["metadata"] == {"command": command, "exit_code": 2}


def test_new_role_name_completion_without_sdk(cold_start_results):
    result = _case_result(cold_start_results, _NEW_ROLE_NAME_COMPLETION)
    assert result["exit_code"] == 0, result["stdout"] + result["stderr"]
    assert result["stdout"].strip() == ""
    assert result["stderr"] == ""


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
    completion = BashComplete(main, {}, "weaviatectl", "_WEAVIATECTL_COMPLETE")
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
    completion = BashComplete(main, {}, "weaviatectl", "_WEAVIATECTL_COMPLETE")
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
    completion = BashComplete(main, {}, "weaviatectl", "_WEAVIATECTL_COMPLETE")
    args = ["--config-file", str(tmp_path / "missing.json"), group, "get"]
    with patch("weaviate_cli.completion.complete.ConfigManager") as config:
        assert completion.get_completions(args, "rea") == []
    config.assert_not_called()
