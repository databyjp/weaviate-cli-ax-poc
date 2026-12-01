from dataclasses import replace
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
from weaviate_cli.main import main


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


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize("history", [False, True], ids=["no-history", "history"])
@pytest.mark.parametrize(
    "errors", [[], ["disk full", "timeout"]], ids=["clean", "errors"]
)
def test_replication_get(cli_runner, mock_target, operation, mode, history, errors):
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
    result = cli_runner.invoke(main, args)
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
def test_replication_list(cli_runner, mock_target, operation, mode, empty):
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
    result = cli_runner.invoke(main, [mode, "replication", "list"])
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
