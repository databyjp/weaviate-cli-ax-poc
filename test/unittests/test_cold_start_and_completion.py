"""Discovery must work in a fresh interpreter, outside pytest's SDK import cache."""

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from click.shell_completion import BashComplete

from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.main import main

_COLD_START_BATCH = """\
import json
import sys

blocked: list[str] = []

class RejectSDK:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "weaviate" or fullname.startswith("weaviate."):
            blocked.append(fullname)
            raise ModuleNotFoundError(f"Blocked SDK import: {fullname}", name=fullname)

sys.meta_path.insert(0, RejectSDK())
# Resolve first: importing CliRunner would itself load Click.
from weaviate_cli.config.resolve import resolve_connection
resolve_connection(env={})
results = {
    "resolver_imports": sorted({"click", "weaviate"} & set(sys.modules)),
    "resolver_blocked": list(blocked),
}

blocked.clear()
from click.testing import CliRunner
from weaviate_cli.main import main
results["import_blocked"] = list(blocked)
results["import_weaviate_modules"] = [
    m for m in sys.modules if m == "weaviate" or m.startswith("weaviate.")
]

runner = CliRunner(mix_stderr=False)
for case in json.load(sys.stdin):
    blocked.clear()
    result = runner.invoke(main, case["args"], env=case["env"], prog_name="weaviatectl")
    results[case["id"]] = {
        "exit_code": result.exit_code, "stdout": result.stdout,
        "stderr": result.stderr, "blocked": list(blocked),
    }
print(json.dumps(results))
"""

_DISCOVERY = {
    "--help": "Usage: weaviatectl",
    "--version": "weaviatectl version",
    "collection -h": "Usage: weaviatectl collection",
    "guide": "# weaviatectl guide",
    "guide collection": "Configure.Vectors.text2vec_transformers",
    "guide --schema": '"path": "weaviatectl collection add-vector"',
}
_CONFIGURED = {
    "--json config show": '"slow_connection": true',
    "mcp config --raw": '"mcpServers"',
    "local template": "services:",
}
_PARSE_ERRORS = {"config show": "INVALID_CONFIG", "collection get": "USAGE_ERROR"}


@pytest.fixture(scope="module")
def cold_start_results(tmp_path_factory):
    malformed = tmp_path_factory.mktemp("malformed")
    profile = malformed / ".config/weaviate/config.json"
    profile.parent.mkdir(parents=True)
    profile.write_text("{", encoding="utf-8")
    clean = tmp_path_factory.mktemp("clean")
    unreadable = tmp_path_factory.mktemp("unreadable")
    (unreadable / ".config/weaviate/config.json").mkdir(parents=True)

    def case(case_id, command, home, **env):
        return {
            "id": case_id,
            "args": command.split(),
            "env": {"HOME": str(home), **env},
        }

    cases = [
        *(case(cmd, cmd, malformed) for cmd in _DISCOVERY),
        *(case(cmd, cmd, clean, SLOW_CONNECTION="1") for cmd in _CONFIGURED),
        case("read failure", "--json config show", unreadable),
        *(case(cmd, f"--json {cmd}", malformed) for cmd in _PARSE_ERRORS),
        case("collection template", "collection create --template", malformed),
        case(
            "validate native collection",
            'collection create --from-json {"class":"Articles"} --validate',
            malformed,
        ),
        case(
            "validate native role",
            'role create --definition-json {"name":"reader","permissions":[{"action":"read_cluster"}]} --validate',
            malformed,
        ),
    ]
    case_env_keys = {
        "_WEAVIATECTL_COMPLETE",
        "COMP_WORDS",
        "COMP_CWORD",
        "SLOW_CONNECTION",
    }
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("WEAVIATE_") and k not in case_env_keys
    }
    result = subprocess.run(
        [sys.executable, "-c", _COLD_START_BATCH],
        cwd=Path(__file__).resolve().parents[2],
        env={**env, "HOME": str(malformed)},
        input=json.dumps(cases),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    return json.loads(result.stdout)


def test_resolving_does_not_import_click_or_sdk(cold_start_results):
    assert cold_start_results["resolver_imports"] == []
    assert cold_start_results["resolver_blocked"] == []


def test_cli_import_without_sdk(cold_start_results):
    assert cold_start_results["import_blocked"] == []
    assert cold_start_results["import_weaviate_modules"] == []


def _stdout(case, *, exit_code=0):
    assert case["blocked"] == []
    assert case["exit_code"] == exit_code, case
    assert case["stderr"] == ""
    return case["stdout"]


@pytest.mark.parametrize("command,expected", _DISCOVERY.items())
def test_cli_discovery_without_sdk_or_profile(cold_start_results, command, expected):
    assert expected in _stdout(cold_start_results[command])


@pytest.mark.parametrize("command,expected", _CONFIGURED.items())
def test_configured_commands_without_sdk(cold_start_results, command, expected):
    assert expected in _stdout(cold_start_results[command])


def test_config_read_failure_without_sdk(cold_start_results):
    payload = json.loads(_stdout(cold_start_results["read failure"], exit_code=1))
    assert payload["error"]["code"] == "RUNTIME_ERROR"


@pytest.mark.parametrize("command,error_code", _PARSE_ERRORS.items())
def test_cli_parses_command_before_loading_profile(
    cold_start_results, command, error_code
):
    payload = json.loads(_stdout(cold_start_results[command], exit_code=2))
    assert payload["data"] is None
    assert payload["error"]["code"] == error_code
    assert payload["metadata"] == {"command": command, "exit_code": 2}


def test_collection_template_and_validation_without_sdk_or_profile(cold_start_results):
    _stdout(cold_start_results["collection template"])
    _stdout(cold_start_results["validate native collection"])


def test_role_validation_without_sdk_or_profile(cold_start_results):
    data = json.loads(_stdout(cold_start_results["validate native role"]))["data"]
    assert data["valid"] and not data["cluster_checked"]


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
        client._connection.server_version = "1.41.0"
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


@pytest.mark.parametrize(
    ("group", "failure"),
    [
        ("collection", "config"),
        ("collection", "connect"),
        ("collection", "unsupported"),
        ("role", "unsupported"),
        ("collection", "list"),
        ("role", "list"),
    ],
)
def test_dynamic_name_completion_returns_no_matches_on_failure(group, failure, capsys):
    completion = BashComplete(main, {}, "weaviatectl", "_WEAVIATECTL_COMPLETE")
    with patch("weaviate_cli.completion.complete.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        listing = client.roles if group == "role" else client.collections
        client._connection.server_version = "1.41.0"
        if failure == "config":
            config.side_effect = CLIError(
                "INVALID_CONFIG", "Invalid profile.", exit_code=ExitCode.USAGE
            )
        elif failure == "connect":
            config.return_value.get_client.side_effect = ConnectionError("offline")
        elif failure == "unsupported":
            client._connection.server_version = "1.40.7"
        else:
            listing.list_all.side_effect = RuntimeError("forbidden")
        assert completion.get_completions([group, "get"], "rea") == []
        if failure == "unsupported":
            listing.list_all.assert_not_called()
        if failure in {"list", "unsupported"}:
            client.close.assert_called_once_with()
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("group", ["collection", "role"])
def test_invalid_explicit_profile_never_completes_from_default(tmp_path, group):
    completion = BashComplete(main, {}, "weaviatectl", "_WEAVIATECTL_COMPLETE")
    args = ["--config-file", str(tmp_path / "missing.json"), group, "get"]
    with patch("weaviate_cli.completion.complete.ConfigManager") as config:
        assert completion.get_completions(args, "rea") == []
    config.assert_not_called()
