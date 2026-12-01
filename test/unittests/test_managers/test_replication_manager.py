from unittest.mock import MagicMock

import pytest

from weaviate_cli.managers.replication_manager import ReplicationManager

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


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


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def replication_manager(mock_client: MagicMock) -> ReplicationManager:
    """ReplicationManager wired to a mocked client."""
    mock_client.cluster = MagicMock()
    return ReplicationManager(mock_client)


# ---------------------------------------------------------------------------
# start_replication
# ---------------------------------------------------------------------------


def test_start_replication_success(
    replication_manager: ReplicationManager, mock_client: MagicMock
) -> None:
    """start_replication returns a UUID string on success."""
    expected_uuid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    mock_client.cluster.replicate.return_value = expected_uuid

    result = replication_manager.start_replication(
        collection="Movies",
        shard="shard0",
        source_node="node0",
        target_node="node1",
        type_="COPY",
    )

    assert result == expected_uuid
    mock_client.cluster.replicate.assert_called_once()


def test_start_replication_error(
    replication_manager: ReplicationManager, mock_client: MagicMock
) -> None:
    error = RuntimeError("network failure")
    mock_client.cluster.replicate.side_effect = error

    with pytest.raises(RuntimeError) as exc_info:
        replication_manager.start_replication(
            collection="Movies",
            shard="shard0",
            source_node="node0",
            target_node="node1",
            type_="COPY",
        )

    assert exc_info.value is error


# ---------------------------------------------------------------------------
# delete_replication
# ---------------------------------------------------------------------------


def test_delete_replication_success(
    replication_manager: ReplicationManager, mock_client: MagicMock
) -> None:
    """delete_replication calls client.cluster.replications.delete with the uuid."""
    op_id = "test-op-id"

    replication_manager.delete_replication(op_id)

    mock_client.cluster.replications.delete.assert_called_once_with(uuid=op_id)


def test_delete_replication_error(
    replication_manager: ReplicationManager, mock_client: MagicMock
) -> None:
    op_id = "bad-op-id"
    error = RuntimeError("not found")
    mock_client.cluster.replications.delete.side_effect = error

    with pytest.raises(RuntimeError) as exc_info:
        replication_manager.delete_replication(op_id)

    assert exc_info.value is error


# ---------------------------------------------------------------------------
# delete_all_replication
# ---------------------------------------------------------------------------


def test_delete_all_replication_success(
    replication_manager: ReplicationManager, mock_client: MagicMock
) -> None:
    """delete_all_replication calls client.cluster.replications.delete_all."""
    replication_manager.delete_all_replication()

    mock_client.cluster.replications.delete_all.assert_called_once_with()


def test_delete_all_replication_error(
    replication_manager: ReplicationManager, mock_client: MagicMock
) -> None:
    error = RuntimeError("server error")
    mock_client.cluster.replications.delete_all.side_effect = error

    with pytest.raises(RuntimeError) as exc_info:
        replication_manager.delete_all_replication()

    assert exc_info.value is error


# ---------------------------------------------------------------------------
# cancel_replication
# ---------------------------------------------------------------------------


def test_cancel_replication_success(
    replication_manager: ReplicationManager, mock_client: MagicMock
) -> None:
    """cancel_replication calls client.cluster.replications.cancel with the uuid."""
    op_id = "cancel-op-id"

    replication_manager.cancel_replication(op_id)

    mock_client.cluster.replications.cancel.assert_called_once_with(uuid=op_id)


def test_cancel_replication_error(
    replication_manager: ReplicationManager, mock_client: MagicMock
) -> None:
    op_id = "bad-cancel-id"
    error = RuntimeError("timed out")
    mock_client.cluster.replications.cancel.side_effect = error

    with pytest.raises(RuntimeError) as exc_info:
        replication_manager.cancel_replication(op_id)

    assert exc_info.value is error


# ---------------------------------------------------------------------------
# get_replication
# ---------------------------------------------------------------------------


def test_get_replication_success(
    replication_manager: ReplicationManager, mock_client: MagicMock
) -> None:
    """get_replication returns the object returned by the client."""
    op_id = "get-op-id"
    expected = _make_rep(uuid=op_id)
    mock_client.cluster.replications.get.return_value = expected

    result = replication_manager.get_replication(op_id, include_history=False)

    assert result is expected
    mock_client.cluster.replications.get.assert_called_once_with(
        uuid=op_id, include_history=False
    )


def test_get_replication_with_history(
    replication_manager: ReplicationManager, mock_client: MagicMock
) -> None:
    """get_replication passes include_history=True to the client."""
    op_id = "get-op-id-history"
    expected = _make_rep(uuid=op_id)
    mock_client.cluster.replications.get.return_value = expected

    result = replication_manager.get_replication(op_id, include_history=True)

    assert result is expected
    mock_client.cluster.replications.get.assert_called_once_with(
        uuid=op_id, include_history=True
    )


def test_get_replication_error(
    replication_manager: ReplicationManager, mock_client: MagicMock
) -> None:
    op_id = "missing-id"
    error = RuntimeError("not found")
    mock_client.cluster.replications.get.side_effect = error

    with pytest.raises(RuntimeError) as exc_info:
        replication_manager.get_replication(op_id, include_history=False)

    assert exc_info.value is error


def test_query_replications_combinable_filters_and_wait(
    replication_manager: ReplicationManager, mock_client: MagicMock
) -> None:
    from weaviate_cli.managers.local_manager import render_template_compose_yaml

    op_pending = _make_rep(uuid="op-1", state_value="HYDRATING")
    op_ready = _make_rep(uuid="op-1", state_value="READY")
    mock_client.cluster.replications.query.return_value = [
        op_ready,
        _make_rep(target_node="other"),
    ]
    mock_client.cluster.replications.get.side_effect = [op_pending, op_ready]

    ops = replication_manager.query_replications(
        collection="Articles", target_node="node1", include_history=True
    )
    assert ops == [op_ready]
    mock_client.cluster.replications.query.assert_called_once_with(
        include_history=True, collection="Articles", target_node="node1"
    )

    clock = iter([0.0, 1.0, 2.0])
    final = replication_manager.wait_for_replication(
        "op-1",
        timeout=30.0,
        sleep_fn=lambda _: None,
        monotonic_fn=lambda: next(clock),
    )
    assert final.status.state.value == "READY"

    template_yaml = render_template_compose_yaml()
    assert "RUNTIME_OVERRIDES_ENABLED" in template_yaml
    assert "RUNTIME_OVERRIDES_PATH" in template_yaml
