import json
from dataclasses import dataclass, replace

import httpx
import pytest
from weaviate.exceptions import InsufficientPermissionsError

from weaviate_cli.managers.node_manager import NodeManager


@dataclass
class Stats:
    object_count: int
    shard_count: int


@dataclass
class Shard:
    collection: str
    name: str
    node: str
    object_count: int
    vector_indexing_status: str
    vector_queue_length: int
    compressed: bool
    loaded: bool


@dataclass
class Node:
    git_hash: str
    name: str
    shards: list[Shard] | None
    stats: Stats | None
    status: str
    version: str


def make_shard(collection, name, node, objects):
    return Shard(collection, name, node, objects, "READY", 0, False, True)


def make_node(name, status, shards):
    return Node(
        "fd8d6af",
        name,
        shards,
        Stats(sum(s.object_count for s in shards), len(shards)),
        status,
        "1.26.13",
    )


@pytest.fixture
def populated_cluster_nodes():
    return [
        make_node(
            "weaviate-0",
            "HEALTHY",
            [
                make_shard("Books", "s1", "weaviate-0", 146),
                make_shard("Articles", "s2", "weaviate-0", 190),
            ],
        ),
        make_node(
            "weaviate-1", "UNHEALTHY", [make_shard("Books", "s1", "weaviate-1", 146)]
        ),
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


def test_get_shards_objects_populated_cluster(mock_client, populated_cluster_nodes):
    mock_client.cluster.nodes.return_value = populated_cluster_nodes
    node_manager = NodeManager(mock_client)

    shards = node_manager.get_shards_objects()

    assert len(shards) == 2

    # Check first shard
    shard = next(s for s in shards if s.name == "s1")
    assert shard.collection == "Books"
    assert shard.node_objects == {"weaviate-0": 146, "weaviate-1": 146}
    assert shard.vector_indexing_status == "READY"
    assert shard.loaded is True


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


def test_get_collection_shards(mock_client, populated_cluster_nodes):
    mock_client.cluster.nodes.return_value = populated_cluster_nodes
    node_manager = NodeManager(mock_client)

    shards = node_manager.get_collection_shards("Books")

    assert len(shards) == 1
    assert shards[0].name == "s1"
    assert shards[0].node_objects == {"weaviate-0": 146, "weaviate-1": 146}
    assert shards[0].vector_indexing_status == "READY"
    assert shards[0].loaded is True


def test_get_collection_shards_nonexistent_collection(
    mock_client, populated_cluster_nodes
):
    mock_client.cluster.nodes.return_value = populated_cluster_nodes
    node_manager = NodeManager(mock_client)

    shards = node_manager.get_collection_shards("NonexistentCollection")

    assert len(shards) == 0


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
    merged = all_shards[0]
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
    assert len(payload["shards"]) == 1
    assert payload["shards"][0]["name"] == "s1"
    assert payload["shards"][0]["vector_queue_length"] == 50
    assert payload["shards"][0]["compressed"] is True


def test_get_cluster_statistics_json_and_text(mock_target, invoke_cli):
    from types import SimpleNamespace

    mock_client = mock_target.client
    mock_client.cluster.statistics.return_value = SimpleNamespace(
        synchronized=True,
        statistics=[
            SimpleNamespace(
                name="weaviate-0",
                status="HEALTHY",
                ready=True,
                db_loaded=True,
                is_voter=True,
                is_open=True,
                leader_id="weaviate-0",
                leader_address="10.0.0.1:8300",
                initial_last_applied_index=120,
                candidates={},
                raft=SimpleNamespace(
                    state="Leader",
                    term=3,
                    applied_index=120,
                    commit_index=120,
                    fsm_pending=0,
                    last_contact="0",
                    last_log_index=120,
                    last_log_term=3,
                    last_snapshot_index=100,
                    last_snapshot_term=2,
                    latest_configuration_index=1,
                    latest_configuration=[
                        SimpleNamespace(
                            node_id="weaviate-0",
                            address="10.0.0.1:8300",
                            suffrage=0,
                        )
                    ],
                    num_peers=0,
                ),
            )
        ],
    )

    node_manager = NodeManager(mock_client)
    res = node_manager.get_cluster_statistics()
    assert res["synchronized"] is True
    assert res["nodes"][0]["raft"]["state"] == "Leader"
    assert res["nodes"][0]["raft"]["latest_configuration"][0]["suffrage"] == "Voter"
    assert res["nodes"][0]["raft"]["applied_index"] == 120

    out_text = invoke_cli("--no-json node stats").stdout
    assert "Cluster Synchronized: True" in out_text
    assert "Leader" in out_text
    assert "120/120" in out_text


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
        assert result.stdout == "No shards found for collection 'Books'\n"
        client.collections.get.assert_not_called()


def test_node_list_forbidden_emits_json_envelope_and_exit_3(mock_target, invoke_cli):
    client = mock_target.client
    client.cluster.nodes.side_effect = InsufficientPermissionsError(
        httpx.Response(403, json={"error": [{"message": "forbidden read_nodes"}]})
    )
    result = invoke_cli(["node", "list"])

    assert result.exit_code == 3
    payload = json.loads(result.stdout)
    assert payload["data"] is None
    assert payload["error"]["code"] == "FORBIDDEN"
    assert payload["metadata"]["command"] == "node list"
    assert payload["metadata"]["exit_code"] == 3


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
