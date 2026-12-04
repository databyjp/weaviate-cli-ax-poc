from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, call
from uuid import UUID

import pytest
from weaviate.classes.replication import ReplicationType
from weaviate.outputs.replication import (
    ReplicateOperationState as State,
)
from weaviate.outputs.replication import (
    ReplicateOperationStatus as Status,
)
from weaviate.outputs.replication import ReplicateOperationWithoutHistory

from weaviate_cli.errors import CLIError
from weaviate_cli.managers.replication_manager import ReplicationManager


@pytest.fixture
def operation():
    return ReplicateOperationWithoutHistory(
        uuid=UUID(int=1),
        collection="Movies",
        shard="shard1",
        source_node="node0",
        target_node="node1",
        transfer_type=ReplicationType.COPY,
        status=Status(State.READY, []),
        status_history=None,
    )


@pytest.mark.parametrize(
    "options,allowed,transfer",
    [
        ([], False, "MOVE"),
        (["--type", "MOVE"], False, "MOVE"),
        (["--yes"], True, "MOVE"),
        (["--type", "COPY"], True, "COPY"),
    ],
)
def test_shard_move_requires_confirmation(
    invoke_json, mock_target, options, allowed, transfer
):
    mock_target.client.cluster.replicate.return_value = UUID(int=1)
    args = [
        "replication",
        "create",
        "--collection",
        "Books",
        "--shard",
        "s1",
        "--source-node",
        "n1",
        "--target-node",
        "n2",
        *options,
    ]
    _, payload = invoke_json(args, expect_exit=0 if allowed else 2)
    client = mock_target.config.get_client
    if not allowed:
        assert payload["error"]["code"] == "CONFIRMATION_REQUIRED"
        client.assert_not_called()
    else:
        assert payload["data"]["uuid"] == str(UUID(int=1))
        assert client.return_value.cluster.replicate.call_args.kwargs == {
            "collection": "Books",
            "shard": "s1",
            "source_node": "n1",
            "target_node": "n2",
            "replication_type": ReplicationType(transfer),
        }


@pytest.mark.parametrize(
    ("args", "method", "expected_kwargs"),
    [
        (["delete", str(UUID(int=1))], "delete", {"uuid": str(UUID(int=1))}),
        (["delete", "--all", "--yes"], "delete_all", {}),
        (["cancel", str(UUID(int=1))], "cancel", {"uuid": str(UUID(int=1))}),
    ],
)
def test_replication_delete_and_cancel_dispatch(
    mock_target, invoke_json, args, method, expected_kwargs
):
    _, payload = invoke_json(["replication", *args])
    assert payload["data"]["status"] == "success"
    replications = mock_target.client.cluster.replications
    getattr(replications, method).assert_called_once_with(**expected_kwargs)
    for other in ("delete", "delete_all", "cancel"):
        if other != method:
            getattr(replications, other).assert_not_called()


def test_query_intersects_collection_and_target_node(mock_client, operation):
    query = mock_client.cluster.replications.query
    query.return_value = [operation, replace(operation, target_node="other")]
    matches = ReplicationManager(mock_client).query_replications(
        collection="Movies", target_node="node1", include_history=True
    )
    assert matches == [operation]
    query.assert_called_once_with(
        collection="Movies", target_node="node1", include_history=True
    )


def test_wait_polls_until_ready(mock_client, operation):
    lookup = mock_client.cluster.replications.get
    lookup.side_effect = [
        replace(operation, status=Status(State.HYDRATING, [])),
        operation,
    ]
    sleep = Mock()
    result = ReplicationManager(mock_client).wait_for_replication(
        "op", sleep_fn=sleep, monotonic_fn=lambda: 0
    )
    assert result is operation
    assert lookup.call_args_list == [call(uuid="op", include_history=False)] * 2
    sleep.assert_called_once_with(1.0)


@pytest.mark.parametrize(
    "state, errors, code, exit_code, detail",
    [
        (None, [], "REPLICATION_NOT_FOUND", 4, "op"),
        (State.CANCELLED, [], "REPLICATION_FAILED", 1, "CANCELLED"),
        ("FAILED", ["disk full"], "REPLICATION_FAILED", 1, "disk full"),
        (State.HYDRATING, [], "REPLICATION_TIMEOUT", 1, "HYDRATING"),
    ],
)
def test_wait_stops_on_error(mock_client, state, errors, code, exit_code, detail):
    mock_client.cluster.replications.get.return_value = (
        None
        if state is None
        else SimpleNamespace(
            status=SimpleNamespace(
                state=SimpleNamespace(value=getattr(state, "value", state)),
                errors=errors,
            )
        )
    )
    sleep = Mock()
    with pytest.raises(CLIError) as exc:
        ReplicationManager(mock_client).wait_for_replication(
            "op", timeout=1, monotonic_fn=iter([0, 1]).__next__, sleep_fn=sleep
        )
    assert (exc.value.code, exc.value.exit_code) == (code, exit_code)
    assert detail in str(exc.value)
    if code == "REPLICATION_TIMEOUT":
        assert "replication get op --history" in (exc.value.hint or "")
    sleep.assert_not_called()


@pytest.mark.parametrize(
    "history,errors",
    [(False, []), (True, ["disk full", "timeout"])],
)
def test_replication_get(
    invoke_cli, invoke_json, mock_target, operation, history, errors
):
    op_id = str(operation.uuid)
    lookup = mock_target.client.cluster.replications.get
    lookup.return_value = replace(
        operation,
        status=Status(State.READY, errors),
        status_history=[Status(State.HYDRATING, [])] if history else None,
    )
    args = ["replication", "get", op_id, *(["--history"] if history else [])]
    _, payload = invoke_json(args)
    lookup.assert_called_once_with(uuid=op_id, include_history=history)
    expected = {
        "uuid": op_id,
        "type": "COPY",
        "collection": "Movies",
        "shard": "shard1",
        "source_node": "node0",
        "target_node": "node1",
        "status": "READY",
        "errors": errors,
    }
    if history:
        expected["status_history"] = [{"state": "HYDRATING", "errors": []}]
    assert payload["data"] == expected
    if history:
        text = invoke_cli(["--no-json", *args])
        assert text.exit_code == 0 and not text.stderr
        assert all(
            token in text.stdout
            for token in (op_id, "Movies", "disk full", "HYDRATING")
        )


@pytest.mark.parametrize("empty", [True, False], ids=["empty", "multiple"])
def test_replication_list(invoke_cli, invoke_json, mock_target, operation, empty):
    other = replace(
        operation,
        uuid=UUID(int=2),
        collection="Books",
        shard="shard2",
        source_node="node2",
        target_node="node3",
        transfer_type=ReplicationType.MOVE,
        status=Status(State.HYDRATING, []),
    )
    mock_target.client.cluster.replications.query.return_value = (
        [] if empty else [operation, other]
    )
    _, payload = invoke_json(["replication", "list"])
    if empty:
        assert payload["data"] == {"replications": []}
    else:
        assert [
            (row["uuid"], row["collection"], row["status"])
            for row in payload["data"]["replications"]
        ] == [
            (str(operation.uuid), "Movies", "READY"),
            (str(other.uuid), "Books", "HYDRATING"),
        ]
    text = invoke_cli(["--no-json", "replication", "list"])
    assert text.exit_code == 0 and not text.stderr
    if not empty:
        assert all(
            token in text.stdout
            for token in (str(operation.uuid), "Movies", "COPY", "Books", "MOVE")
        )
