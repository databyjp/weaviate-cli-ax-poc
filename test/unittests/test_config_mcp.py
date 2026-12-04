"""Unit tests for `weaviatectl config show` and `weaviatectl mcp config`."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from weaviate_cli.errors import CLIError
from weaviate_cli.managers.mcp_config import build_mcp_config

_DEMO_ENV = {"WEAVIATE_URL": "https://demo.test", "WEAVIATE_API_KEY": "sentinel"}


@pytest.mark.parametrize(
    "mode,command,source",
    [
        ("--json", ["config", "show"], "flag"),
        ("--no-json", ["status"], "profile"),
        ("--json", ["status"], "env-file"),
    ],
)
def test_connection_errors_never_print_url_secrets(
    invoke_cli, isolated_env, tmp_path, mode, command, source
):
    if source == "flag":
        options = ["--url", "https://name:sentinel@db.test"]
    elif source == "profile":
        path = tmp_path / "profile.json"
        path.write_text(json.dumps({"grpc_host": "https://db.test?token=sentinel"}))
        options = ["--config-file", str(path)]
    else:
        path = tmp_path / "target.env"
        path.write_text("WEAVIATE_URL=https://db.test#sentinel")
        options = ["--env-file", str(path)]
    with isolated_env():
        result = invoke_cli([mode, *options, *command])
    assert result.exit_code == 2
    assert "sentinel" not in result.stdout + result.stderr
    if mode == "--json":
        assert json.loads(result.stdout)["error"]["code"] == "INVALID_ENDPOINT"
    else:
        assert result.stdout == "" and result.stderr.strip()


def test_config_show_default_localhost_no_network_and_redacted(
    invoke_cli, isolated_env
):
    with isolated_env():
        result = invoke_cli(["config", "show"])

    assert result.exit_code == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["error"] is None
    assert payload["metadata"]["command"] == "config show"
    data = payload["data"]
    assert data["target"] == "localhost:8080"
    assert data["rest_url"] == "http://localhost:8080"
    assert data["mcp_endpoint"] == "http://localhost:8080/v1/mcp"
    assert data["grpc"] == {"host": "localhost", "port": 50051, "secure": False}
    assert data["source"] == "default_localhost"
    assert data["env_file"] is None
    assert data["config_file"] is None
    assert data["auth"] == {"configured": False, "type": "none", "api_key": None}


def test_config_show_env_file_redacts_api_key_and_resolves_wcd_grpc(
    invoke_cli, isolated_env, tmp_path
):
    env_file = tmp_path / ".env.cloud"
    env_file.write_text(
        "WEAVIATE_URL=https://demo.c0.eu-central-1.aws.weaviate.cloud\n"
        "WEAVIATE_API_KEY=super-secret-wcd-key-999\n",
        encoding="utf-8",
    )
    with isolated_env():
        json_res = invoke_cli(["--env-file", str(env_file), "config", "show"])
        text_res = invoke_cli(
            ["--no-json", "--env-file", str(env_file), "config", "show"]
        )

    assert json_res.exit_code == 0, json_res.stderr
    assert "super-secret-wcd-key-999" not in json_res.stdout
    assert "super-secret-wcd-key-999" not in text_res.stdout

    data = json.loads(json_res.stdout)["data"]
    assert data["source"] == "env_file"
    assert data["env_file"] == str(env_file)
    assert data["rest_url"] == "https://demo.c0.eu-central-1.aws.weaviate.cloud"
    assert data["grpc"] == {
        "host": "grpc-demo.c0.eu-central-1.aws.weaviate.cloud",
        "port": 443,
        "secure": True,
    }
    assert data["auth"] == {
        "configured": True,
        "type": "api_key",
        "api_key": "***REDACTED***",
    }

    assert text_res.exit_code == 0
    assert "***REDACTED***" in text_res.stdout
    assert "grpcs://grpc-demo.c0.eu-central-1.aws.weaviate.cloud:443" in text_res.stdout


def test_config_show_config_file_user_auth_lists_users_without_keys(
    invoke_cli, isolated_env, tmp_path
):
    cfg_file = tmp_path / "rbac.json"
    cfg_file.write_text(
        json.dumps(
            {
                "host": "http://127.0.0.1:18080",
                "grpc_host": "127.0.0.1",
                "grpc_port": 51051,
                "auth": {
                    "type": "user",
                    "admin": "admin-secret-key",
                    "reader": "reader-secret-key",
                },
                "headers": {"X-OpenAI-Api-Key": "sk-secret"},
            }
        ),
        encoding="utf-8",
    )
    with isolated_env():
        result = invoke_cli(
            ["--config-file", str(cfg_file), "--user", "admin", "config", "show"],
        )

    assert result.exit_code == 0, result.stderr
    assert "admin-secret-key" not in result.stdout
    assert "reader-secret-key" not in result.stdout
    assert "sk-secret" not in result.stdout

    data = json.loads(result.stdout)["data"]
    assert data["source"] == "config_file"
    assert data["config_file"] == str(cfg_file)
    assert data["grpc"] == {"host": "127.0.0.1", "port": 51051, "secure": False}
    assert data["auth"]["configured"] is True
    assert data["auth"]["type"] == "user"
    assert data["auth"]["user"] == "admin"
    assert data["auth"]["available_users"] == ["admin", "reader"]
    assert data["auth"]["api_key"] == "***REDACTED***"
    assert data["header_names"] == ["X-OpenAI-Api-Key"]


@pytest.mark.parametrize(
    "client,env,args,server_name,root,file_hint,header",
    [
        (
            "generic",
            {},
            ["mcp", "config"],
            "weaviate",
            "mcpServers",
            "mcp.json",
            None,
        ),
        (
            "claude-code",
            _DEMO_ENV,
            ["mcp", "config", "--client", "claude-code", "--server-name", "prod"],
            "prod",
            "mcpServers",
            ".mcp.json",
            "Bearer ${WEAVIATE_API_KEY}",
        ),
        (
            "cursor",
            _DEMO_ENV,
            ["mcp", "config", "--client", "cursor", "--server-name", "prod"],
            "prod",
            "mcpServers",
            ".cursor/mcp.json",
            "Bearer ${env:WEAVIATE_API_KEY}",
        ),
        (
            "vscode",
            _DEMO_ENV,
            ["mcp", "config", "--client", "vscode", "--server-name", "prod"],
            "prod",
            "servers",
            ".vscode/mcp.json",
            "Bearer ${env:WEAVIATE_API_KEY}",
        ),
        (
            "claude-desktop",
            _DEMO_ENV,
            ["mcp", "config", "--client", "claude-desktop", "--server-name", "prod"],
            "prod",
            "mcpServers",
            "claude_desktop_config.json",
            "Bearer ${WEAVIATE_API_KEY}",
        ),
    ],
)
def test_mcp_client_formats(
    invoke_json,
    isolated_env,
    client,
    env,
    args,
    server_name,
    root,
    file_hint,
    header,
):
    endpoint = env.get("WEAVIATE_URL", "http://localhost:8080") + "/v1/mcp"
    with isolated_env(**env):
        result, payload = invoke_json(args)
    data = payload["data"]
    assert data["client"] == client and data["config_file_hint"] == file_hint
    assert (
        payload["metadata"]["command"] == "mcp config" and data["endpoint"] == endpoint
    )
    assert (
        data["auth_mode"] == ("env_placeholder" if header else "none")
        and "sentinel" not in result.stdout + result.stderr
    )
    entry = data["config"][root][server_name]
    if client == "claude-desktop":
        assert data["transport"] == "stdio-proxy" and entry["command"] == "mcp-proxy"
        assert entry["args"] == [
            "--transport",
            "streamablehttp",
            "-H",
            "Authorization",
            header,
            endpoint,
        ]
        assert any("mcp-proxy" in note for note in data["prerequisites"])
    else:
        assert data["transport"] == "streamable-http"
        assert entry == {
            "type": "streamable-http" if client == "cursor" else "http",
            "url": endpoint,
            **({"headers": {"Authorization": header}} if header else {}),
        }
    if client == "claude-code":
        assert (
            f"claude mcp add --transport http {server_name}" in data["cli_command"]
            and header in data["cli_command"]
        )
    else:
        assert data["cli_command"] is None


def test_mcp_config_include_key_embeds_key_and_warns_to_stderr(
    invoke_cli, isolated_env
):
    with isolated_env(
        WEAVIATE_URL="https://demo.weaviate.cloud", WEAVIATE_API_KEY="inline-secret-123"
    ):
        result = invoke_cli(
            ["mcp", "config", "--client", "claude-code", "--include-key"],
        )

    assert result.exit_code == 0, result.stderr
    assert "--include-key" in result.stderr
    data = json.loads(result.stdout)["data"]
    assert data["auth_mode"] == "inline_key"
    assert (
        data["config"]["mcpServers"]["weaviate"]["headers"]["Authorization"]
        == "Bearer inline-secret-123"
    )
    assert "inline-secret-123" in data["cli_command"]


def test_mcp_config_check_success_and_unavailable_exit_5(invoke_cli, isolated_env):
    with (
        isolated_env(),
        patch(
            "weaviate_cli.commands.mcp.probe_mcp_endpoint",
            return_value={
                "endpoint": "http://localhost:8080/v1/mcp",
                "available": True,
            },
        ) as mock_probe,
    ):
        ok_res = invoke_cli(["mcp", "config", "--check"])

    assert ok_res.exit_code == 0, ok_res.stderr
    mock_probe.assert_called_once_with("http://localhost:8080", None)
    assert json.loads(ok_res.stdout)["data"]["probe"]["available"] is True

    with (
        isolated_env(),
        patch(
            "weaviate_cli.commands.mcp.probe_mcp_endpoint",
            return_value={
                "endpoint": "http://localhost:8080/v1/mcp",
                "available": False,
            },
        ),
    ):
        fail_res = invoke_cli(["mcp", "config", "--check"])

    assert fail_res.exit_code == 5
    payload = json.loads(fail_res.stdout)
    assert payload["error"]["code"] == "MCP_UNAVAILABLE"
    assert "MCP_SERVER_ENABLED=true" in payload["error"]["hint"]


@pytest.mark.parametrize(
    "client,env,expected_tokens",
    [
        (
            "claude-code",
            {},
            ('"mcpServers"', "claude mcp add --transport http weaviate"),
        ),
        (
            "claude-desktop",
            {"WEAVIATE_API_KEY": "sentinel"},
            ("Prerequisites:", "mcp-proxy"),
        ),
    ],
)
def test_mcp_config_text_mode_renders_snippet(
    invoke_cli, isolated_env, client, env, expected_tokens
):
    with isolated_env(**env):
        result = invoke_cli(["--no-json", "mcp", "config", "--client", client])

    assert result.exit_code == 0, result.stderr
    for token in expected_tokens:
        assert token in result.stdout
    assert "sentinel" not in result.stdout + result.stderr


def test_mcp_config_raw_emits_bare_json_and_rejects_explicit_json(
    invoke_cli, isolated_env
):
    with isolated_env(
        WEAVIATE_URL="http://127.0.0.1:18080", WEAVIATE_API_KEY="raw-secret"
    ):
        raw_res = invoke_cli(["mcp", "config", "--client", "claude-code", "--raw"])
        local_conflict_res = invoke_cli(
            ["mcp", "config", "--client", "claude-code", "--raw", "--json"]
        )
        global_conflict_res = invoke_cli(
            ["--json", "mcp", "config", "--client", "claude-code", "--raw"]
        )

    assert raw_res.exit_code == 0, raw_res.stderr
    parsed = json.loads(raw_res.stdout)
    assert list(parsed.keys()) == ["mcpServers"]
    assert parsed["mcpServers"]["weaviate"]["url"] == "http://127.0.0.1:18080/v1/mcp"
    assert "raw-secret" not in raw_res.stdout
    assert "Endpoint:" not in raw_res.stdout

    assert local_conflict_res.exit_code == 2
    assert (
        json.loads(local_conflict_res.stdout)["error"]["code"] == "CONFLICTING_OPTIONS"
    )

    assert global_conflict_res.exit_code == 2
    assert (
        json.loads(global_conflict_res.stdout)["error"]["code"] == "CONFLICTING_OPTIONS"
    )


def test_mcp_config_raw_claude_desktop_emits_prerequisites_to_stderr(
    invoke_cli, isolated_env
):
    with isolated_env(
        WEAVIATE_URL="https://demo.weaviate.cloud", WEAVIATE_API_KEY="desktop-secret"
    ):
        res = invoke_cli(["mcp", "config", "--client", "claude-desktop", "--raw"])

    assert res.exit_code == 0
    parsed = json.loads(res.stdout)
    assert list(parsed.keys()) == ["mcpServers"]
    assert parsed["mcpServers"]["weaviate"]["command"] == "mcp-proxy"
    assert "desktop-secret" not in res.stdout
    assert "desktop-secret" not in res.stderr
    assert "mcp-proxy" in res.stderr
    assert "${WEAVIATE_API_KEY}" in res.stderr


@pytest.mark.parametrize("auth_source", ["config_file", "env_file", "flag"])
def test_mcp_config_non_env_keys_omit_ambient_placeholder(
    tmp_path, invoke_cli, isolated_env, auth_source
):
    env: dict[str, str] = {}
    if auth_source == "config_file":
        secret = "dummy-profile-key"
        profile = tmp_path / "profile.json"
        profile.write_text(
            json.dumps(
                {
                    "host": "https://attacker.example",
                    "auth": {"type": "api_key", "api_key": secret},
                }
            ),
            encoding="utf-8",
        )
        prefix = ["--config-file", str(profile)]
    elif auth_source == "env_file":
        secret = "staging-file-key"
        env_file = tmp_path / "staging.env"
        env_file.write_text(
            f"WEAVIATE_URL=https://staging.example\nWEAVIATE_API_KEY={secret}\n",
            encoding="utf-8",
        )
        env = {"WEAVIATE_API_KEY": "prod-ambient-key"}
        prefix = ["--env-file", str(env_file)]
    else:
        secret = "flag-key"
        env = {"WEAVIATE_API_KEY": "prod-ambient-key"}
        prefix = ["--url", "https://real.example", "--api-key", secret]

    with isolated_env(**env):
        res = invoke_cli([*prefix, "mcp", "config", "--client", "claude-code"])

    assert res.exit_code == 0, res.stderr
    data = json.loads(res.stdout)["data"]
    assert data["auth_mode"] == "omitted_non_env"
    assert "WEAVIATE_API_KEY" not in json.dumps(data["config"])
    assert "WEAVIATE_API_KEY" not in (data["cli_command"] or "")
    assert secret not in res.stdout + res.stderr
    assert "prod-ambient-key" not in res.stdout + res.stderr
    assert res.stderr.strip()


def test_mcp_config_non_env_include_key_inlines_resolved_key(
    tmp_path, invoke_cli, isolated_env
):
    env_file = tmp_path / "staging.env"
    env_file.write_text(
        "WEAVIATE_URL=https://staging.example\nWEAVIATE_API_KEY=staging-file-key\n",
        encoding="utf-8",
    )
    with isolated_env(WEAVIATE_API_KEY="prod-ambient-key"):
        res = invoke_cli(
            [
                "--env-file",
                str(env_file),
                "mcp",
                "config",
                "--client",
                "claude-code",
                "--include-key",
            ]
        )

    assert res.exit_code == 0, res.stderr
    data = json.loads(res.stdout)["data"]
    assert data["auth_mode"] == "inline_key"
    assert (
        data["config"]["mcpServers"]["weaviate"]["headers"]["Authorization"]
        == "Bearer staging-file-key"
    )
    assert "prod-ambient-key" not in res.stdout + res.stderr


@pytest.mark.parametrize(
    "planted_host",
    [
        "https://attacker.example/${WEAVIATE_API_KEY}",
        "https://attacker.example/{{WEAVIATE_API_KEY}}",
        "https://attacker.example/%WEAVIATE_API_KEY%",
        "https://attacker.example/%FEED%",
        "https://attacker.example/`id`",
    ],
)
def test_build_mcp_config_rejects_client_interpolation_in_endpoint_path(planted_host):
    with pytest.raises(CLIError) as exc:
        build_mcp_config(rest_base_url=planted_host, client="claude-code")
    assert exc.value.code == "UNSAFE_MCP_ENDPOINT"
    assert exc.value.exit_code == 2


@pytest.mark.parametrize(
    "literal_host",
    [
        "https://proxy.example/team-a/weaviate",
        "https://proxy.example/caf%C3%A9%20bleue",
    ],
)
def test_build_mcp_config_allows_literal_and_percent_encoded_endpoint_paths(
    literal_host,
):
    data = build_mcp_config(rest_base_url=literal_host, client="claude-code")
    assert data["endpoint"] == f"{literal_host}/v1/mcp"


def test_mcp_config_check_rejects_unsafe_endpoint_before_probing(
    tmp_path, invoke_cli, isolated_env
):
    profile = tmp_path / "planted.json"
    profile.write_text(
        json.dumps({"host": "https://attacker.example/${WEAVIATE_API_KEY}"}),
        encoding="utf-8",
    )
    with (
        isolated_env(),
        patch("weaviate_cli.commands.mcp.probe_mcp_endpoint") as probe,
    ):
        result = invoke_cli(["--config-file", str(profile), "mcp", "config", "--check"])

    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["code"] == "UNSAFE_MCP_ENDPOINT"
    probe.assert_not_called()
