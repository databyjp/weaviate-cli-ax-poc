import json
from types import SimpleNamespace

import httpx
import pytest
from weaviate.exceptions import UnexpectedStatusCodeError

from weaviate_cli.errors import CLIError
from weaviate_cli.managers.shard_manager import ShardManager


@pytest.fixture
def shard_client(mock_target):
    client = mock_target.client
    client.collections.exists.return_value = True
    client.collections.get.return_value.config.get_shards.return_value = [
        SimpleNamespace(name="shard1", status="READY", vector_queue_size=7)
    ]
    return client


def test_get_shards_nonexistent_collection(shard_client):
    shard_client.collections.exists.return_value = False
    with pytest.raises(CLIError) as exc:
        list(ShardManager(shard_client).iter_shards("Missing"))
    assert (exc.value.code, exc.value.exit_code) == ("COLLECTION_NOT_FOUND", 4)


def test_update_shards_invalid_shard(shard_client):
    with pytest.raises(CLIError) as exc:
        list(ShardManager(shard_client).iter_shard_updates("READY", "Books", "missing"))
    assert (exc.value.code, exc.value.exit_code) == ("SHARD_NOT_FOUND", 4)
    shard_client.collections.get.return_value.config.update_shards.assert_not_called()


@pytest.mark.parametrize(
    "options,expected", [("", ["shard1", "shard2"]), ("--shards shard2", ["shard2"])]
)
def test_confirmed_shard_update_defaults_to_ready(
    shard_client, invoke_json, options, expected
):
    config = shard_client.collections.get.return_value.config
    config.get_shards.return_value.append(SimpleNamespace(name="shard2"))
    invoke_json(f"shard update --collection Books --yes {options}")
    shard_client.collections.get.assert_called_once_with("Books")
    config.update_shards.assert_called_once_with("READY", expected)


def test_get_shards_json_uses_vector_queue_length(shard_client, invoke_json):
    _, result = invoke_json("shard list --collection Books")
    [shard] = result["data"]["shards"]
    assert shard["vector_queue_length"] == 7 and "vector_queue_size" not in shard


def test_shard_list_defaults_to_all_collections(shard_client, invoke_json):
    shard_client.collections.list_all.return_value = {"Books": {}, "Articles": {}}
    invoke_json("shard list")
    shard_client.collections.list_all.assert_called_once_with()
    assert [args.args[0] for args in shard_client.collections.get.call_args_list] == [
        "Books",
        "Articles",
    ]


def test_update_shards_invalid_all_flags(mock_client):
    manager = ShardManager(mock_client)

    with pytest.raises(CLIError, match="Cannot use 'all' flag"):
        list(manager.iter_shard_updates("READY", "TestCollection", None, True))

    with pytest.raises(CLIError, match="Cannot use 'all' flag"):
        list(manager.iter_shard_updates("READY", None, "shard1", True))


def test_invalid_shard_input(mock_client):
    with pytest.raises(CLIError) as exc:
        list(ShardManager(mock_client).iter_shard_updates(status="unknown"))
    assert (exc.value.code, exc.value.exit_code) == ("INVALID_INPUT", 2)


@pytest.mark.parametrize(
    "options, code",
    [
        ("", "CONFIRMATION_REQUIRED"),
        ("--shards a,b", "CONFIRMATION_REQUIRED"),
        ('--shards "" --yes', "INVALID_INPUT"),
    ],
)
def test_shard_update_refuses_unconfirmed_or_empty_selection(
    mock_target, invoke_cli, options, code
):
    result = invoke_cli(f"shard update --collection Books {options}")
    assert result.stderr == ""
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["code"] == code
    mock_target.config.get_client.assert_not_called()


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize("close_fails", [False, True])
def test_shard_update_reports_only_completed_collections(
    mock_target, invoke_cli, mode, close_fails
):
    client = mock_target.client
    client.collections.list_all.return_value = {"Books": {}, "Articles": {}}
    if close_fails:
        client.close.side_effect = RuntimeError("cleanup failed")
    shard = SimpleNamespace(name="s1")
    collection_config = client.collections.get.return_value.config
    collection_config.get_shards.return_value = [shard]
    collection_config.update_shards.side_effect = [None, RuntimeError("failed")]
    result = invoke_cli(
        [mode, "shard", "update", "--all", "--status", "READY", "--yes"]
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


def test_shard_state_501_returns_helpful_hint(mock_target, invoke_json):
    response = httpx.Response(501, json={"error": [{"message": "Not Implemented"}]})
    mock_target.client.cluster.query_sharding_state.side_effect = (
        UnexpectedStatusCodeError("Query sharding state", response)
    )
    _, payload = invoke_json("shard state Articles", expect_exit=1)
    error = payload["error"]
    assert error["code"] == "SHARDING_STATE_UNSUPPORTED" and error["details"] == {
        "status_code": 501
    }
    assert (
        "node list --collection Articles" in error["hint"]
        and "shard list --collection Articles" in error["hint"]
    )
