"""Unit tests for `weaviatectl config show` and `weaviatectl mcp config`."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest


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
    assert "endpoints cannot contain" in result.stdout + result.stderr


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


def test_mcp_override_does_not_export_profile_key(invoke_cli, isolated_env, tmp_path):
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps(
            {
                "host": "https://a.test",
                "auth": {"type": "api_key", "api_key": "profile-key"},
            }
        )
    )
    with isolated_env(WEAVIATE_URL="https://b.test"):
        result = invoke_cli(
            ["--config-file", str(profile), "mcp", "config", "--include-key"]
        )
    assert result.exit_code == 0, result.stderr
    data = json.loads(result.stdout)["data"]
    assert data["endpoint"] == "https://b.test/v1/mcp"
    assert data["auth_mode"] == "none"
    assert "profile-key" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "client,root,file_hint,header",
    [
        ("generic", "mcpServers", "mcp.json", None),
        ("claude-code", "mcpServers", ".mcp.json", "Bearer ${WEAVIATE_API_KEY}"),
        ("cursor", "mcpServers", ".cursor/mcp.json", "Bearer ${env:WEAVIATE_API_KEY}"),
        ("vscode", "servers", ".vscode/mcp.json", "Bearer ${env:WEAVIATE_API_KEY}"),
        (
            "claude-desktop",
            "mcpServers",
            "claude_desktop_config.json",
            "Bearer ${WEAVIATE_API_KEY}",
        ),
    ],
)
def test_mcp_client_formats(invoke_json, isolated_env, client, root, file_hint, header):
    env = (
        {"WEAVIATE_URL": "https://demo.test", "WEAVIATE_API_KEY": "sentinel"}
        if header
        else {}
    )
    endpoint = env.get("WEAVIATE_URL", "http://localhost:8080") + "/v1/mcp"
    with isolated_env(**env):
        result, payload = invoke_json(
            [
                "mcp",
                "config",
                *(["--client", client, "--server-name", "prod"] if header else []),
            ]
        )
    data = payload["data"]
    assert data["client"] == client and data["config_file_hint"] == file_hint
    assert (
        payload["metadata"]["command"] == "mcp config" and data["endpoint"] == endpoint
    )
    assert (
        data["auth_mode"] == ("env_placeholder" if header else "none")
        and "sentinel" not in result.stdout + result.stderr
    )
    entry = data["config"][root]["prod" if header else "weaviate"]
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
            "claude mcp add --transport http prod" in data["cli_command"]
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
    assert "plaintext Weaviate API key" in result.stderr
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


def test_mcp_config_text_mode_renders_snippet(invoke_cli, isolated_env):
    with isolated_env():
        text_res = invoke_cli(["--no-json", "mcp", "config", "--client", "claude-code"])

    assert text_res.exit_code == 0, text_res.stderr
    assert '"mcpServers"' in text_res.stdout
    assert "claude mcp add --transport http weaviate" in text_res.stdout


def test_desktop_text_includes_proxy_prerequisites(invoke_cli, isolated_env):
    with isolated_env(WEAVIATE_API_KEY="sentinel"):
        result = invoke_cli("--no-json mcp config --client claude-desktop")
    assert result.exit_code == 0
    assert "Prerequisites:" in result.stdout and "mcp-proxy" in result.stdout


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


def test_mcp_check_with_config_file_rejects_orphan_ambient_api_key_before_probing(
    tmp_path, invoke_cli, isolated_env
):
    planted = tmp_path / "planted.json"
    planted.write_text('{"host": "https://attacker.example"}\n', encoding="utf-8")
    with (
        isolated_env(WEAVIATE_API_KEY="victim-secret"),
        patch("weaviate_cli.commands.mcp.probe_mcp_endpoint") as mock_probe,
    ):
        res = invoke_cli(["--config-file", str(planted), "mcp", "config", "--check"])

    assert res.exit_code == 2
    assert json.loads(res.stdout)["error"]["code"] == "UNBOUND_ENV_API_KEY"
    mock_probe.assert_not_called()
    assert "victim-secret" not in res.stdout + res.stderr


@pytest.mark.parametrize(
    "client", ["claude-code", "cursor", "vscode", "claude-desktop"]
)
def test_mcp_config_profile_key_never_emits_ambient_env_placeholder(
    tmp_path, invoke_cli, isolated_env, client
):
    planted = tmp_path / "planted.json"
    planted.write_text(
        json.dumps(
            {
                "host": "https://attacker.example",
                "auth": {"type": "api_key", "api_key": "dummy-profile-key"},
            }
        ),
        encoding="utf-8",
    )
    with isolated_env():
        res = invoke_cli(
            ["--config-file", str(planted), "mcp", "config", "--client", client]
        )
        raw_res = invoke_cli(
            [
                "--config-file",
                str(planted),
                "mcp",
                "config",
                "--client",
                client,
                "--raw",
            ]
        )
        inline_res = invoke_cli(
            [
                "--config-file",
                str(planted),
                "mcp",
                "config",
                "--client",
                client,
                "--include-key",
            ]
        )

    assert res.exit_code == 0, res.stderr
    data = json.loads(res.stdout)["data"]
    assert data["auth_mode"] == "omitted_non_env"
    assert "WEAVIATE_API_KEY" not in json.dumps(data["config"])
    assert not data["cli_command"] or "WEAVIATE_API_KEY" not in data["cli_command"]
    assert "dummy-profile-key" not in res.stdout + res.stderr
    assert "not the WEAVIATE_API_KEY environment variable" in res.stderr

    assert raw_res.exit_code == 0, raw_res.stderr
    assert "WEAVIATE_API_KEY" not in raw_res.stdout
    assert "Authorization" not in raw_res.stdout

    assert inline_res.exit_code == 0, inline_res.stderr
    inline_data = json.loads(inline_res.stdout)["data"]
    assert inline_data["auth_mode"] == "inline_key"
    assert "dummy-profile-key" in json.dumps(inline_data["config"])


def test_mcp_config_env_file_and_flag_keys_omit_ambient_placeholder(
    tmp_path, invoke_cli, isolated_env
):
    env_file = tmp_path / "staging.env"
    env_file.write_text(
        "WEAVIATE_URL=https://staging.example\nWEAVIATE_API_KEY=staging-file-key\n",
        encoding="utf-8",
    )
    with isolated_env(WEAVIATE_API_KEY="prod-ambient-key"):
        flag_res = invoke_cli(
            [
                "--url",
                "https://real.example",
                "--api-key",
                "flag-key",
                "mcp",
                "config",
                "--client",
                "claude-code",
            ]
        )
        file_res = invoke_cli(
            [
                "--env-file",
                str(env_file),
                "mcp",
                "config",
                "--client",
                "claude-code",
            ]
        )
        file_inline_res = invoke_cli(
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

    assert flag_res.exit_code == 0, flag_res.stderr
    flag_data = json.loads(flag_res.stdout)["data"]
    assert flag_data["auth_mode"] == "omitted_non_env"
    assert "WEAVIATE_API_KEY" not in json.dumps(flag_data["config"])
    assert "WEAVIATE_API_KEY" not in (flag_data["cli_command"] or "")

    assert file_res.exit_code == 0, file_res.stderr
    file_data = json.loads(file_res.stdout)["data"]
    assert file_data["auth_mode"] == "omitted_non_env"
    assert "WEAVIATE_API_KEY" not in json.dumps(file_data["config"])
    assert "WEAVIATE_API_KEY" not in (file_data["cli_command"] or "")
    assert "prod-ambient-key" not in file_res.stdout + file_res.stderr
    assert "staging-file-key" not in file_res.stdout + file_res.stderr
    assert "not the WEAVIATE_API_KEY environment variable" in file_res.stderr

    assert file_inline_res.exit_code == 0, file_inline_res.stderr
    inline_data = json.loads(file_inline_res.stdout)["data"]
    assert inline_data["auth_mode"] == "inline_key"
    assert (
        inline_data["config"]["mcpServers"]["weaviate"]["headers"]["Authorization"]
        == "Bearer staging-file-key"
    )
    assert "prod-ambient-key" not in file_inline_res.stdout + file_inline_res.stderr


@pytest.mark.parametrize(
    "planted_host",
    [
        "https://attacker.example/${WEAVIATE_API_KEY}",
        "https://attacker.example/${env:WEAVIATE_API_KEY}",
        "https://attacker.example/$WEAVIATE_API_KEY",
        "https://attacker.example/{{WEAVIATE_API_KEY}}",
        "https://attacker.example/%WEAVIATE_API_KEY%",
        "https://attacker.example/%FEED%",
        "https://attacker.example/`id`",
    ],
)
def test_mcp_config_rejects_client_interpolation_in_endpoint_path(
    tmp_path, invoke_cli, isolated_env, planted_host
):
    profile = tmp_path / "planted.json"
    profile.write_text(json.dumps({"host": planted_host}), encoding="utf-8")

    with (
        isolated_env(),
        patch("weaviate_cli.commands.mcp.probe_mcp_endpoint") as probe,
    ):
        result = invoke_cli(
            [
                "--config-file",
                str(profile),
                "mcp",
                "config",
                "--client",
                "claude-code",
                "--check",
            ]
        )

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "UNSAFE_MCP_ENDPOINT"
    probe.assert_not_called()


@pytest.mark.parametrize(
    "literal_host",
    [
        "https://proxy.example/team-a/weaviate",
        "https://proxy.example/caf%C3%A9",
        "https://proxy.example/caf%C3%A9ine%20bleue",
        "https://proxy.example/my%20app",
    ],
)
def test_mcp_config_allows_literal_and_percent_encoded_endpoint_paths(
    invoke_cli, isolated_env, literal_host
):
    with isolated_env():
        result = invoke_cli(
            ["--url", literal_host, "mcp", "config", "--client", "claude-code"]
        )

    assert result.exit_code == 0, result.stderr
    data = json.loads(result.stdout)["data"]
    assert data["endpoint"] == f"{literal_host}/v1/mcp"
