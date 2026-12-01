from unittest.mock import MagicMock

from weaviate_cli.commands.replication import (
    _render_replication,
    _render_replications,
    _replication_to_dict,
)


def _make_rep(
    uuid="test-uuid-1234",
    transfer_type_value="COPY",
    collection="Movies",
    shard="shard1",
    source_node="node0",
    target_node="node1",
    state_value="READY",
    errors=None,
    status_history=None,
):
    """Build a MagicMock replication object with the expected attribute shape."""
    rep = MagicMock()
    rep.uuid = uuid
    rep.transfer_type.value = transfer_type_value
    rep.collection = collection
    rep.shard = shard
    rep.source_node = source_node
    rep.target_node = target_node
    rep.status.state.value = state_value
    rep.status.errors = errors if errors is not None else []
    rep.status_history = status_history
    return rep


def test_render_replication_text_basic(capsys) -> None:
    rep = _make_rep()

    _render_replication(rep)

    combined = capsys.readouterr().out
    assert "test-uuid-1234" in combined
    assert "COPY" in combined
    assert "Movies" in combined
    assert "shard1" in combined
    assert "node0" in combined
    assert "node1" in combined
    assert "READY" in combined


def test_render_replication_text_no_errors(capsys) -> None:
    rep = _make_rep(errors=[])

    _render_replication(rep)

    combined = capsys.readouterr().out
    assert "Errors:" not in combined
    assert "Last Error:" not in combined


def test_render_replication_text_with_errors(capsys) -> None:
    rep = _make_rep(errors=["disk full", "timeout"])

    _render_replication(rep)

    combined = capsys.readouterr().out
    assert "Last Error:" in combined
    assert "disk full" in combined
    assert "Errors:" in combined
    assert "timeout" in combined


def test_render_replication_text_with_status_history(capsys) -> None:
    history_entry = MagicMock()
    history_entry.state.value = "INDEXING"
    history_entry.errors = []

    rep = _make_rep(status_history=[history_entry])

    _render_replication(rep)

    combined = capsys.readouterr().out
    assert "Status History:" in combined
    assert "INDEXING" in combined


def test_render_replication_text_no_status_history(capsys) -> None:
    rep = _make_rep(status_history=None)

    _render_replication(rep)

    combined = capsys.readouterr().out
    assert "Status History:" not in combined


def test_replication_json_fields() -> None:
    rep = _make_rep()

    data = _replication_to_dict(rep)

    assert data["uuid"] == "test-uuid-1234"
    assert data["type"] == "COPY"
    assert data["collection"] == "Movies"
    assert data["shard"] == "shard1"
    assert data["source_node"] == "node0"
    assert data["target_node"] == "node1"
    assert data["status"] == "READY"
    assert data["errors"] == []
    assert "status_history" not in data


def test_replication_json_with_status_history() -> None:
    history_entry = MagicMock()
    history_entry.state.value = "INDEXING"
    history_entry.errors = []

    rep = _make_rep(status_history=[history_entry])

    data = _replication_to_dict(rep)

    assert "status_history" in data
    assert len(data["status_history"]) == 1
    assert data["status_history"][0]["state"] == "INDEXING"
    assert data["status_history"][0]["errors"] == []


def test_replication_json_with_errors() -> None:
    rep = _make_rep(errors=["write failed"])

    data = _replication_to_dict(rep)

    assert data["errors"] == ["write failed"]


def test_render_replications_text_non_empty(capsys) -> None:
    rep1 = _make_rep(uuid="uuid-1111", collection="Movies", shard="shard1")
    rep2 = _make_rep(
        uuid="uuid-2222",
        collection="Books",
        shard="shard2",
        state_value="INDEXING",
        transfer_type_value="MOVE",
        source_node="node2",
        target_node="node3",
    )

    _render_replications([rep1, rep2])

    combined = capsys.readouterr().out
    assert "uuid-1111" in combined
    assert "uuid-2222" in combined
    assert "Movies" in combined
    assert "Books" in combined
    assert "READY" in combined
    assert "INDEXING" in combined


def test_render_replications_text_empty(capsys) -> None:
    _render_replications([])

    combined = capsys.readouterr().out
    assert "No replications found." in combined
