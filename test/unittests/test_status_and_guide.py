"""Unit tests for `weaviatectl status` and `weaviatectl guide`."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import pytest
from weaviate.exceptions import InsufficientPermissionsError

from weaviate_cli.main import main
from weaviate_cli.managers.status_manager import StatusManager, probe_mcp_endpoint


def _mock_client(*, collections: dict | None = None, version="1.41.0") -> MagicMock:
    client = MagicMock()
    client._connection.server_version = version
    client.is_live.return_value = True
    client.is_ready.return_value = True
    client.get_meta.return_value = {
        "version": version,
        "hostname": "http://[::]:8080",
        "modules": {"text2vec-weaviate": {}, "generative-anthropic": {}},
    }
    client.collections.list_all.return_value = (
        {"Articles": None} if collections is None else collections
    )
    client.cluster.nodes.return_value = [
        SimpleNamespace(name="node-0", status="HEALTHY", version=version)
    ]
    client.users.get_my_user.return_value = SimpleNamespace(
        user_id="agent1",
        roles={"admin": None},
    )
    return client


def test_status_manager_full_access():
    client = _mock_client()
    manager = StatusManager(
        client,
        target="https://demo.weaviate.cloud",
        config_source="env_file",
        rest_base_url="https://demo.weaviate.cloud",
        mcp_probe=lambda url, key: {"endpoint": f"{url}/v1/mcp", "available": True},
    )
    status = manager.get_status()

    assert status["target"] == "https://demo.weaviate.cloud"
    assert status["config_source"] == "env_file"
    assert status["live"] is True
    assert status["ready"] is True
    assert status["version"] == "1.41.0"
    assert status["user"] == {"user_id": "agent1", "roles": ["admin"]}
    assert status["collections"] == {
        "accessible": True,
        "count": 1,
        "names": ["Articles"],
    }
    assert status["nodes"] == {
        "accessible": True,
        "count": 1,
        "healthy": 1,
        "nodes": [{"name": "node-0", "status": "HEALTHY", "version": "1.41.0"}],
    }
    assert status["vectorizers"] == ["text2vec-weaviate"]
    assert status["modules"] == ["generative-anthropic", "text2vec-weaviate"]
    assert status["mcp"] == {
        "endpoint": "https://demo.weaviate.cloud/v1/mcp",
        "available": True,
    }
    assert status["warnings"] == []


def test_status_manager_degrades_gracefully_on_forbidden_nodes_and_collections():
    client = _mock_client()
    forbidden = InsufficientPermissionsError(
        httpx.Response(403, json={"error": [{"message": "forbidden"}]})
    )
    client.cluster.nodes.side_effect = forbidden
    client.collections.list_all.side_effect = forbidden
    client.users.get_my_user.side_effect = RuntimeError("unavailable")

    manager = StatusManager(
        client,
        target="https://demo.weaviate.cloud",
        config_source="env",
        rest_base_url="https://demo.weaviate.cloud",
        mcp_probe=lambda url, key: {"endpoint": f"{url}/v1/mcp", "available": False},
    )
    status = manager.get_status()

    assert status["live"] is True
    assert status["user"] is None
    assert status["collections"]["accessible"] is False
    assert status["nodes"]["accessible"] is False
    assert len(status["warnings"]) == 2


@pytest.mark.parametrize(
    "status,expected",
    [
        (200, {"available": True}),
        (404, {"available": False}),
        (403, {"available": True, "auth_required": True}),
        (None, {"available": None}),
    ],
)
def test_probe_availability(status, expected):
    with patch(
        "weaviate_cli.managers.status_manager.httpx.post",
        return_value=httpx.Response(status or 500, json={"result": {}}),
        side_effect=None if status else httpx.ConnectError("offline"),
    ):
        assert probe_mcp_endpoint("https://db.test", "secret") == {
            "endpoint": "https://db.test/v1/mcp",
            **expected,
        }


@pytest.mark.parametrize("sse", [False, True], ids=["json-write", "sse-read-only"])
def test_probe_tools_list(sse):
    tools = (
        ["weaviate-query-hybrid"]
        if sse
        else ["weaviate-query-hybrid", "weaviate-objects-upsert"]
    )
    body = {
        "jsonrpc": "2.0",
        "id": 2,
        "result": {"tools": [{"name": name} for name in tools]},
    }
    reply = (
        httpx.Response(
            200,
            text=f"event: message\ndata: {json.dumps(body)}\n\n",
            headers={"content-type": "text/event-stream"},
        )
        if sse
        else httpx.Response(200, json=body)
    )
    init = httpx.Response(
        200, json={"result": {}}, headers={"Mcp-Session-Id": "sess-123"}
    )
    with patch(
        "weaviate_cli.managers.status_manager.httpx.post", side_effect=[init, reply]
    ) as post:
        result = probe_mcp_endpoint("https://db.test", "secret")
    assert result["available"] and result["write_enabled"] is (not sse)
    assert result["tools"] == sorted(tools)
    assert [call.kwargs["json"]["method"] for call in post.call_args_list] == [
        "initialize",
        "tools/list",
    ]
    assert post.call_args.kwargs["headers"]["Mcp-Session-Id"] == "sess-123"


@pytest.mark.parametrize("topic", sorted(main.commands))
def test_all_topics_render_markdown(invoke_cli, topic):
    result = invoke_cli(["guide", topic])
    assert result.exit_code == 0 and result.stderr == ""
    assert result.stdout.startswith(f"# weaviatectl guide: {topic}")


def test_status_cli_json_and_text_modes(invoke_cli, mock_target):
    client = _mock_client(collections={})
    forbidden = InsufficientPermissionsError(
        httpx.Response(403, json={"error": [{"message": "forbidden"}]})
    )
    client.cluster.nodes.side_effect = forbidden

    mock_config = mock_target.config
    mock_config.target_description = "https://demo.weaviate.cloud"
    mock_config.source = "env_file"
    mock_config.rest_base_url = "https://demo.weaviate.cloud"
    mock_config.get_api_key.return_value = "secret"
    mock_config.get_client.return_value = client

    with patch(
        "weaviate_cli.managers.status_manager.probe_mcp_endpoint",
        return_value={
            "endpoint": "https://demo.weaviate.cloud/v1/mcp",
            "available": True,
        },
    ):
        res_json = invoke_cli(["status"])
        assert res_json.exit_code == 0
        payload = json.loads(res_json.stdout)
        assert payload["error"] is None
        assert payload["data"]["version"] == "1.41.0"
        assert payload["data"]["min_server_version"] == "1.41.0"
        assert payload["data"]["tested_server_versions"] == ["1.41.0"]
        assert payload["data"]["collections"]["count"] == 0
        assert payload["data"]["nodes"]["accessible"] is False
        assert payload["data"]["vectorizers"] == ["text2vec-weaviate"]
        assert payload["metadata"]["command"] == "status"
        assert payload["metadata"]["warnings"] == [payload["data"]["nodes"]["error"]]
        assert "Warning:" in res_json.stderr

        res_text = invoke_cli(["--no-json", "status"])
        assert res_text.exit_code == 0
        assert "https://demo.weaviate.cloud" in res_text.stdout
        assert "CLI support: 1.41.0+ (tested: 1.41.0)" in res_text.stdout
        assert "Visible collections: 0" in res_text.stdout
        assert "Vectorizers: text2vec-weaviate" in res_text.stdout
        assert "Native MCP: available" in " ".join(res_text.stdout.split())


def test_status_reports_newer_server_warning(mock_target, invoke_json):
    mock_target.config.get_client.return_value = _mock_client(version="1.42.0")
    mock_target.config.rest_base_url = None

    result, payload = invoke_json(["status"], allow_stderr=True)

    [warning] = payload["metadata"]["warnings"]
    assert "1.42.0" in warning
    assert result.stderr == f"Warning: {warning}\n"


def test_guide_cli_outputs_raw_markdown_by_default_even_when_piped(invoke_cli):
    result = invoke_cli(["guide"])
    assert result.exit_code == 0
    assert result.stderr == ""
    assert result.stdout.startswith("# weaviatectl guide")
    for command in main.commands:
        assert f"`{command}`" in result.stdout


def test_guide_cli_topic_filter_and_unknown_topic(invoke_cli, invoke_json):
    res_topic = invoke_cli(["guide", "collection"])
    assert res_topic.exit_code == 0 and res_topic.stderr == ""
    assert res_topic.stdout.startswith("# weaviatectl guide: collection")
    assert "--from-file" in res_topic.stdout

    _, payload = invoke_json(["guide", "nonexistent"], expect_exit=2)
    assert payload["error"]["code"] == "UNKNOWN_TOPIC"
    assert "collection" in payload["error"]["hint"]


def test_group_help_points_to_guide(invoke_cli):
    group_help = invoke_cli(["collection", "--help"])
    assert group_help.exit_code == 0
    assert "weaviatectl guide collection" in group_help.stdout


@pytest.mark.parametrize("command", [["guide", "config"], ["local", "template"]])
def test_file_ready_commands_honor_explicit_json(invoke_cli, command):
    raw = invoke_cli(command)
    global_json = invoke_cli(["--json", *command])
    leaf_json = invoke_cli([*command, "--json"])
    leaf_text = invoke_cli(["--json", *command, "--no-json"])
    assert all(
        result.exit_code == 0 for result in (raw, global_json, leaf_json, leaf_text)
    )
    assert json.loads(global_json.stdout) == json.loads(leaf_json.stdout)
    assert raw.stdout.startswith("#") and leaf_text.stdout == raw.stdout


def test_guide_cli_schema_introspects_live_click_tree(invoke_json):
    _, payload = invoke_json(["guide", "--schema"])
    assert payload["error"] is None
    assert payload["metadata"]["command"] == "guide"
    schema = payload["data"]["schema"]
    assert schema["path"] == "weaviatectl"
    assert set(schema["subcommands"].keys()) == set(main.commands.keys())

    _, scoped = invoke_json(["--no-json", "guide", "--schema", "collection"])
    assert scoped["metadata"]["command"] == "guide"
    assert scoped["data"]["topic"] == "collection"
    create_opts = {
        opt["name"]
        for opt in scoped["data"]["schema"]["subcommands"]["create"]["options"]
    }
    assert {
        "from_file",
        "from_json",
        "template",
        "dry_run",
        "validate",
    } <= create_opts
