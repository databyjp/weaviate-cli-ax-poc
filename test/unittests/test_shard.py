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


@pytest.mark.parametrize(
    "exists,method,kwargs,expected",
    [
        (False, "iter_shards", {"collection": "Missing"}, ("COLLECTION_NOT_FOUND", 4)),
        (
            True,
            "iter_shard_updates",
            {"status": "READY", "collection": "Books", "shards": "missing"},
            ("SHARD_NOT_FOUND", 4),
        ),
        (
            True,
            "iter_shard_updates",
            {"status": "READY", "collection": "Books", "all": True},
            ("CONFLICTING_OPTIONS", 2),
        ),
        (
            True,
            "iter_shard_updates",
            {"status": "READY", "shards": "shard1", "all": True},
            ("CONFLICTING_OPTIONS", 2),
        ),
        (True, "iter_shard_updates", {"status": "unknown"}, ("INVALID_INPUT", 2)),
    ],
)
def test_shard_manager_errors(shard_client, exists, method, kwargs, expected):
    shard_client.collections.exists.return_value = exists
    with pytest.raises(CLIError) as exc:
        list(getattr(ShardManager(shard_client), method)(**kwargs))
    assert (exc.value.code, exc.value.exit_code) == expected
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


@pytest.mark.parametrize(
    "command,code",
    [
        ("shard update", "MISSING_TARGET"),
        ("shard update --collection Books", "CONFIRMATION_REQUIRED"),
        ("shard update --collection Books --shards a,b", "CONFIRMATION_REQUIRED"),
        ('shard update --collection Books --shards "" --yes', "INVALID_INPUT"),
    ],
)
def test_shard_update_refuses_unconfirmed_or_empty_selection(
    mock_target, invoke_json, command, code
):
    result, payload = invoke_json(command, expect_exit=2)
    assert result.stderr == ""
    assert payload["error"]["code"] == code
    mock_target.config.get_client.assert_not_called()


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_shard_update_reports_only_completed_collections(mock_target, invoke_cli, mode):
    client = mock_target.client
    client.collections.list_all.return_value = {"Books": {}, "Articles": {}}
    shard = SimpleNamespace(name="s1")
    collection_config = client.collections.get.return_value.config
    collection_config.get_shards.return_value = [shard]
    collection_config.update_shards.side_effect = [None, RuntimeError("failed")]
    result = invoke_cli(
        [mode, "shard", "update", "--all", "--status", "READY", "--yes"]
    )

    assert result.exit_code == 1
    if mode == "--no-json":
        assert all(token in result.stdout for token in ("Books", "s1", "READY"))
        assert "Articles" not in result.stdout
        assert "failed" in result.stderr
    else:
        envelope = json.loads(result.stdout)
        assert envelope["data"] is None
        assert "failed" in envelope["error"]["message"]
        assert result.stderr == ""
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
