from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import pytest
from click.testing import CliRunner
from weaviate.exceptions import InsufficientPermissionsError

from test.unittests.conftest import _mock_config_with_client
from weaviate_cli.main import main


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_node_list_empty_collection_reads_only_the_displayed_metadata(cli_runner, mode):
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        client.cluster.nodes.return_value = []
        client.collections.get.return_value.config.get.return_value.replication_config.factor = 2
        result = cli_runner.invoke(
            main, [mode, "node", "list", "--collection", "Books"]
        )

    assert result.exit_code == 0, result.stdout
    if mode == "--json":
        assert json.loads(result.stdout)["data"] == {
            "collection": "Books",
            "replication_factor": 2,
            "shards": [],
        }
        client.collections.get.assert_called_once_with("Books")
        client.collections.get.return_value.config.get.assert_called_once_with()
    else:
        assert result.stdout == "No shards found for collection 'Books'\n"
        client.collections.get.assert_not_called()


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize("close_fails", [False, True])
def test_shard_update_reports_only_completed_collections(cli_runner, mode, close_fails):
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        client.collections.list_all.return_value = {"Books": {}, "Articles": {}}
        if close_fails:
            client.close.side_effect = RuntimeError("cleanup failed")
        shard = MagicMock()
        shard.name = "s1"
        collection_config = client.collections.get.return_value.config
        collection_config.get_shards.return_value = [shard]
        collection_config.update_shards.side_effect = [None, RuntimeError("failed")]
        result = cli_runner.invoke(
            main, [mode, "shard", "update", "--all", "--status", "READY", "--yes"]
        )

    assert result.exit_code == 1
    if mode == "--no-json":
        assert (
            result.stdout
            == "Shards '['s1']' updated to state 'READY' for collection 'Books'\n"
        )
        assert "failed" in result.stderr
    else:
        envelope = json.loads(result.stdout)
        assert envelope["data"] is None
        assert "failed" in envelope["error"]["message"]
        if close_fails:
            assert envelope["metadata"]["warnings"] == [
                "Could not close the Weaviate client."
            ]
    assert ("Could not close the Weaviate client." in result.stderr) == close_fails
    client.close.assert_called_once_with()


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_missing_alias_update_is_not_success(cli_runner, mode):
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        client.alias.update.return_value = False
        result = cli_runner.invoke(main, [mode, "alias", "update", "Missing", "Books"])
    assert result.exit_code == 4
    if mode == "--json":
        payload = json.loads(result.stdout)
        assert payload["data"] is None
        assert payload["error"]["code"] == "ALIAS_NOT_FOUND"
    else:
        assert result.stdout == ""
    client.close.assert_called_once()


def test_alias_dry_run_invalid_name_preserves_command_error(cli_runner):
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = cli_runner.invoke(
            main, ["alias", "update", "", "Articles", "--dry-run", "--json"]
        )
    assert result.exit_code == 2
    envelope = json.loads(result.stdout)
    assert envelope["metadata"] == {"command": "alias update", "exit_code": 2}
    assert envelope["error"]["code"] == "USAGE_ERROR"
    assert "literal alias name" in envelope["error"]["message"]
    assert "hint" not in envelope["error"]
    config.assert_not_called()


def test_node_list_forbidden_emits_json_envelope_and_exit_3(cli_runner: CliRunner):
    client = MagicMock()
    client.cluster.nodes.side_effect = InsufficientPermissionsError(
        httpx.Response(403, json={"error": [{"message": "forbidden read_nodes"}]})
    )
    with patch(
        "weaviate_cli.main.ConfigManager", return_value=_mock_config_with_client(client)
    ):
        result = cli_runner.invoke(main, ["node", "list"])

    assert result.exit_code == 3
    payload = json.loads(result.stdout)
    assert payload["data"] is None
    assert payload["error"]["code"] == "FORBIDDEN"
    assert payload["metadata"]["command"] == "node list"
    assert payload["metadata"]["exit_code"] == 3


def test_alias_list_and_get_not_found_contracts(cli_runner: CliRunner):
    client = MagicMock()
    client.alias.list_all.return_value = {
        "docs": SimpleNamespace(alias="docs", collection="Articles")
    }
    client.alias.get.return_value = None

    with patch(
        "weaviate_cli.main.ConfigManager", return_value=_mock_config_with_client(client)
    ):
        res_list = cli_runner.invoke(main, ["alias", "list"])
        res_missing = cli_runner.invoke(main, ["alias", "get", "missing"])

    assert res_list.exit_code == 0
    list_payload = json.loads(res_list.stdout)
    assert list_payload["data"] == {
        "aliases": [{"alias": "docs", "collection": "Articles"}]
    }
    assert list_payload["metadata"]["command"] == "alias list"

    assert res_missing.exit_code == 4
    missing_payload = json.loads(res_missing.stdout)
    assert missing_payload["error"]["code"] == "ALIAS_NOT_FOUND"


def test_replication_list_and_export_get_json_envelopes(cli_runner: CliRunner):
    client = MagicMock()
    client.cluster.replications.query.return_value = []
    client.export.get_status.return_value = SimpleNamespace(
        export_id="exp-1",
        backend="s3",
        path="s3://bucket/exp-1",
        status=SimpleNamespace(value="SUCCESS"),
        collections=["Articles"],
        started_at=None,
        error=None,
        took_in_ms=42,
        shard_status=None,
    )

    with patch(
        "weaviate_cli.main.ConfigManager", return_value=_mock_config_with_client(client)
    ):
        res_rep = cli_runner.invoke(main, ["replication", "list"])
        res_exp = cli_runner.invoke(main, ["export", "get", "exp-1", "--backend", "s3"])

    assert res_rep.exit_code == 0
    assert json.loads(res_rep.stdout)["data"] == {"replications": []}

    assert res_exp.exit_code == 0
    exp_payload = json.loads(res_exp.stdout)
    assert exp_payload["data"]["export_id"] == "exp-1"
    assert exp_payload["data"]["status"] == "SUCCESS"
    assert exp_payload["metadata"]["command"] == "export get"


def test_node_list_allows_shards_with_collection_and_rejects_minimal_conflict(
    cli_runner,
):
    from unittest.mock import MagicMock, patch

    mock_client = MagicMock()
    with (
        patch(
            "weaviate_cli.main.ConfigManager.get_client",
            return_value=mock_client,
        ),
        patch("weaviate_cli.managers.node_manager.NodeManager") as mock_nm_cls,
    ):
        ok_res = cli_runner.invoke(
            main, ["node", "list", "--shards", "--collection", "Articles"]
        )
        bad_res = cli_runner.invoke(
            main, ["node", "list", "--minimal", "--collection", "Articles"]
        )

    assert ok_res.exit_code == 0, ok_res.stderr
    mock_nm_cls.return_value.get_nodes.assert_called_once_with(
        minimal=False,
        shards=True,
        collections=False,
        collection="Articles",
        shard=None,
        include_empty_replication_factor=True,
    )
    assert bad_res.exit_code == 2
    assert json.loads(bad_res.stdout)["error"]["code"] == "CONFLICTING_OPTIONS"


def test_shard_state_501_returns_helpful_hint(cli_runner):
    from unittest.mock import MagicMock, patch

    import httpx
    from weaviate.exceptions import UnexpectedStatusCodeError

    mock_client = MagicMock()
    resp_501 = httpx.Response(501, json={"error": [{"message": "Not Implemented"}]})
    err_501 = UnexpectedStatusCodeError("Query sharding state", resp_501)

    mock_client.cluster.query_sharding_state.side_effect = err_501
    with patch("weaviate_cli.main.ConfigManager.get_client", return_value=mock_client):
        res = cli_runner.invoke(main, ["shard", "state", "Articles"])

    assert res.exit_code == 1
    payload = json.loads(res.stdout)
    assert payload["error"]["code"] == "SHARDING_STATE_UNSUPPORTED"
    assert payload["error"]["details"] == {"status_code": 501}
    assert "node list --collection Articles" in payload["error"]["hint"]
    assert "shard list --collection Articles" in payload["error"]["hint"]
