import json
from dataclasses import dataclass, replace
from types import SimpleNamespace

import pytest

from weaviate_cli.managers.node_manager import NodeManager


@dataclass
class Shard:
    collection: str
    name: str
    object_count: int
    vector_indexing_status: str
    vector_queue_length: int
    compressed: bool
    loaded: bool


@dataclass
class Node:
    name: str
    shards: list[Shard] | None
    status: str
    version: str


def make_shard(collection: str, name: str, objects: int) -> Shard:
    return Shard(collection, name, objects, "READY", 0, False, True)


def make_node(name: str, status: str, shards: list[Shard]) -> Node:
    return Node(name, shards, status, "1.41.0")


@pytest.fixture
def populated_cluster_nodes():
    return [
        make_node(
            "weaviate-0",
            "HEALTHY",
            [
                make_shard("Books", "s1", 146),
                make_shard("Articles", "s2", 190),
            ],
        ),
        make_node("weaviate-1", "UNHEALTHY", [make_shard("Books", "s1", 146)]),
    ]


def test_get_nodes_objects_populated_cluster(mock_client, populated_cluster_nodes):
    mock_client.cluster.nodes.return_value = populated_cluster_nodes
    node_manager = NodeManager(mock_client)

    nodes = node_manager.get_nodes_objects()

    assert len(nodes) == 2
    assert nodes[0].name == "weaviate-0"
    assert nodes[0].object_count == 336
    assert nodes[0].shard_count == 2
    assert nodes[0].status == "HEALTHY"

    assert nodes[1].name == "weaviate-1"
    assert nodes[1].object_count == 146
    assert nodes[1].shard_count == 1
    assert nodes[1].status == "UNHEALTHY"


def test_get_collections_objects_populated_cluster(
    mock_client, populated_cluster_nodes
):
    mock_client.cluster.nodes.return_value = populated_cluster_nodes
    node_manager = NodeManager(mock_client)

    collections = node_manager.get_collections_objects()

    assert len(collections) == 2

    books = next(c for c in collections if c.name == "Books")
    assert books.node_objects == {"weaviate-0": 146, "weaviate-1": 146}
    assert books.total_objects == 292

    articles = next(c for c in collections if c.name == "Articles")
    assert articles.node_objects == {"weaviate-0": 190}
    assert articles.total_objects == 190


def test_replica_fold_keeps_collection_identity_and_first_replica_state(
    mock_client, populated_cluster_nodes
):
    first, second = populated_cluster_nodes[:2]
    books = replace(
        first.shards[0],
        collection="Books",
        name="shared",
        vector_queue_length=2,
        compressed=False,
        loaded=True,
        vector_indexing_status="READY",
    )
    first.shards = [books, replace(books, collection="Articles")]
    second.shards = [
        replace(
            books,
            vector_queue_length=3,
            compressed=True,
            loaded=False,
            vector_indexing_status="INDEXING",
        )
    ]
    manager = NodeManager(mock_client)

    all_shards = manager.get_shards_objects(nodes=[first, second])
    assert [shard.collection for shard in all_shards] == ["Books", "Articles"]
    assert all_shards[1].vector_queue_length == 2
    assert manager.get_collection_shards("Books", nodes=[first, second]) == [
        all_shards[0]
    ]
    assert manager.get_collection_shards("Missing", nodes=[first, second]) == []
    merged = all_shards[0]
    assert merged.node_objects == {"weaviate-0": 146, "weaviate-1": 146}
    assert sum(merged.node_objects.values()) == 292
    assert (merged.vector_queue_length, merged.compressed) == (5, True)
    assert (merged.loaded, merged.vector_indexing_status) == (True, "READY")
    assert manager.get_shards_objects(nodes=[]) == []
    assert manager.get_collection_shards("Books", nodes=[]) == []
    mock_client.cluster.nodes.assert_not_called()


def test_node_list_surfaces_queue_length_compressed_and_shard_filter(
    mock_client, populated_cluster_nodes
):
    populated_cluster_nodes[0].shards[0].vector_queue_length = 42
    populated_cluster_nodes[0].shards[0].compressed = True
    populated_cluster_nodes[1].shards[0].vector_queue_length = 8
    mock_client.cluster.nodes.return_value = populated_cluster_nodes

    node_manager = NodeManager(mock_client)
    payload = node_manager.get_nodes(shard="s1")

    mock_client.cluster.nodes.assert_called_once_with(
        output="verbose", collection=None, shard="s1"
    )
    assert "shards" in payload
    assert len(payload["shards"]) == 1
    assert payload["shards"][0]["name"] == "s1"
    assert payload["shards"][0]["vector_queue_length"] == 50
    assert payload["shards"][0]["compressed"] is True


def test_get_cluster_statistics_json_and_text(mock_target, invoke_cli, invoke_json):
    mock_target.client.cluster.statistics.return_value = SimpleNamespace(
        synchronized=True,
        statistics=[
            SimpleNamespace(
                name="weaviate-0",
                status="HEALTHY",
                ready=True,
                is_voter=True,
                leader_id="weaviate-0",
                raft=SimpleNamespace(
                    state="Leader",
                    term=3,
                    applied_index=120,
                    commit_index=120,
                    fsm_pending=0,
                    latest_configuration=[
                        SimpleNamespace(
                            node_id="weaviate-0",
                            address="10.0.0.1:8300",
                            suffrage=0,
                        )
                    ],
                ),
            )
        ],
    )

    _, payload = invoke_json("node stats")
    data = payload["data"]
    assert data["synchronized"] is True
    raft = data["nodes"][0]["raft"]
    assert raft["state"] == "Leader"
    assert raft["applied_index"] == 120
    assert raft["latest_configuration"][0]["suffrage"] == "Voter"

    text = invoke_cli("--no-json node stats")
    assert text.exit_code == 0 and not text.stderr
    assert "Leader" in text.stdout
    assert "120/120" in text.stdout


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_node_list_empty_collection_reads_only_the_displayed_metadata(
    mock_target, invoke_cli, mode
):
    client = mock_target.client
    client.cluster.nodes.return_value = []
    client.collections.get.return_value.config.get.return_value.replication_config.factor = 2
    result = invoke_cli([mode, "node", "list", "--collection", "Books"])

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
        assert "Books" in result.stdout
        client.collections.get.assert_not_called()


@pytest.mark.parametrize("flags,exit_code", [("--shards", 0), ("--minimal", 2)])
def test_node_list_collection_options(mock_target, invoke_json, flags, exit_code):
    mock_target.client.cluster.nodes.return_value = []
    _, payload = invoke_json(
        f"node list --collection Articles {flags}", expect_exit=exit_code
    )
    if exit_code:
        assert payload["error"]["code"] == "CONFLICTING_OPTIONS"
        mock_target.config.get_client.assert_not_called()
    else:
        mock_target.client.cluster.nodes.assert_called_once_with(
            output="verbose", collection="Articles"
        )
