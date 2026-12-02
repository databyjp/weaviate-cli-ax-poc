from dataclasses import replace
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

from test.unittests.conftest import parse_envelope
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
    "method,args,sdk_call",
    [
        (
            "start_replication",
            ("Books", "s1", "n1", "n2", kind.value),
            call.replicate(
                collection="Books",
                shard="s1",
                source_node="n1",
                target_node="n2",
                replication_type=kind,
            ),
        )
        for kind in (ReplicationType.COPY, ReplicationType.MOVE)
    ]
    + [
        ("delete_replication", ("op",), call.replications.delete(uuid="op")),
        ("delete_all_replication", (), call.replications.delete_all()),
        ("cancel_replication", ("op",), call.replications.cancel(uuid="op")),
    ],
)
def test_mutation_dispatch(mock_client, method, args, sdk_call):
    mock_client.cluster.replicate.return_value = UUID(int=1)
    result = getattr(ReplicationManager(mock_client), method)(*args)
    assert mock_client.cluster.mock_calls == [sdk_call]
    if method == "start_replication":
        assert result == str(UUID(int=1))


def test_invalid_transfer_type_never_dispatches(mock_client):
    with pytest.raises(ValueError):
        ReplicationManager(mock_client).start_replication(
            "Books", "s1", "n1", "n2", "CLONE"
        )
    mock_client.cluster.replicate.assert_not_called()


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
    from types import SimpleNamespace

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
    "mode,history,errors",
    [
        ("--json", False, []),
        ("--json", True, ["disk full", "timeout"]),
        ("--no-json", False, []),
        ("--no-json", True, ["disk full", "timeout"]),
    ],
)
def test_replication_get(invoke_cli, mock_target, operation, mode, history, errors):
    op_id = str(operation.uuid)
    lookup = mock_target.client.cluster.replications.get
    lookup.return_value = replace(
        operation,
        status=Status(State.READY, errors),
        status_history=[Status(State.HYDRATING, [])] if history else None,
    )
    args = [mode, "replication", "get", op_id]
    if history:
        args.append("--history")
    result = invoke_cli(args)
    assert result.exit_code == 0, result.exception
    assert result.stderr == ""
    lookup.assert_called_once_with(uuid=op_id, include_history=history)
    if mode == "--json":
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
        assert parse_envelope(result)["data"] == expected
    else:
        lines = result.stdout.splitlines()
        assert {
            f"------ {op_id} ------",
            "Type: COPY",
            "Collection: Movies",
            "Shard: shard1",
            "Status: READY",
            "Source Node: node0",
            "Target Node: node1",
        } <= set(lines)
        if errors:
            assert "Last Error: disk full" in lines
            assert "Errors:\n  - disk full\n  - timeout\n" in result.stdout
        else:
            assert "Last Error:" not in result.stdout and "Errors:" not in result.stdout
        assert ("Status History:" in lines) is history
        assert ("  - HYDRATING" in lines) is history


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize("empty", [True, False], ids=["empty", "multiple"])
def test_replication_list(invoke_cli, mock_target, operation, mode, empty):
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
    result = invoke_cli([mode, "replication", "list"])
    assert result.exit_code == 0, result.exception
    assert result.stderr == ""
    if mode == "--json":
        data = parse_envelope(result)["data"]
        if empty:
            assert data == {"replications": []}
        else:
            assert [
                (row["uuid"], row["collection"], row["status"])
                for row in data["replications"]
            ] == [
                (str(operation.uuid), "Movies", "READY"),
                (str(other.uuid), "Books", "HYDRATING"),
            ]
    elif empty:
        assert result.stdout == "No replications found.\n"
    else:
        rows = [
            [cell.strip() for cell in line.split("|")[1:-1]]
            for line in result.stdout.splitlines()
            if line.startswith("|")
        ]
        assert rows[1:] == [
            [
                str(operation.uuid),
                "READY",
                "Movies",
                "shard1",
                "node0",
                "node1",
                "COPY",
                "",
                "",
            ],
            [
                str(other.uuid),
                "HYDRATING",
                "Books",
                "shard2",
                "node2",
                "node3",
                "MOVE",
                "",
                "",
            ],
        ]
