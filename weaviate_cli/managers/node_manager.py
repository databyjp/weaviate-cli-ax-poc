from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import NotRequired, TypedDict

from weaviate.client import WeaviateClient
from weaviate.collections.classes.cluster import NodeMinimal, NodeVerbose


@dataclass
class NodeInfo:
    """Information about a node in the cluster."""

    name: str
    status: str
    version: str
    object_count: int
    shard_count: int


@dataclass
class ShardInfo:
    """Information about a shard in the cluster."""

    name: str
    collection: str
    node_objects: dict[str, int]  # node_name -> object_count
    vector_indexing_status: str
    loaded: bool | None
    vector_queue_length: int = 0
    compressed: bool | None = None


@dataclass
class CollectionInfo:
    """Information about a collection in the cluster."""

    name: str
    node_objects: dict[str, int]  # node_name -> object_count
    total_objects: int


class NodeListRow(TypedDict):
    name: str
    status: str
    version: str
    object_count: NotRequired[int]
    shard_count: NotRequired[int]


class ShardListRow(TypedDict):
    name: str
    collection: NotRequired[str]
    node_distribution: dict[str, int]
    status: str
    vector_queue_length: int
    compressed: bool | None
    loaded: bool | None


class CollectionListRow(TypedDict):
    name: str
    replication_factor: int | None
    node_distribution: dict[str, int]
    total_objects: int


class NodeRows(TypedDict):
    nodes: list[NodeListRow]


class CollectionRows(TypedDict):
    collections: list[CollectionListRow]


class ShardRows(TypedDict):
    shards: list[ShardListRow]
    collection: NotRequired[str]
    replication_factor: NotRequired[int | None]


NodeListData = NodeRows | CollectionRows | ShardRows


class NodeStatisticsRow(TypedDict):
    name: str | None
    status: str | None
    ready: bool | None
    db_loaded: bool | None
    is_voter: bool | None
    is_open: bool | None
    leader_id: str | None
    leader_address: str | None
    initial_last_applied_index: int | None
    candidates: dict[str, object] | None
    raft: dict[str, object] | None


class ClusterStatisticsData(TypedDict):
    synchronized: bool
    nodes: list[NodeStatisticsRow]


_RAFT_SUFFRAGE_LABELS: dict[int, str] = {
    0: "Voter",
    1: "Nonvoter",
    2: "Staging",
}


def _format_suffrage(value: object) -> object:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return _RAFT_SUFFRAGE_LABELS.get(value, str(value))
    return value


def _serialize_raft_stats(raft: object) -> dict[str, object] | None:
    if raft is None:
        return None
    latest_cfg = getattr(raft, "latest_configuration", None) or []
    members = [
        {
            "node_id": getattr(m, "node_id", None),
            "address": getattr(m, "address", None),
            "suffrage": _format_suffrage(getattr(m, "suffrage", None)),
        }
        for m in latest_cfg
    ]
    return {
        "state": getattr(raft, "state", None),
        "term": getattr(raft, "term", None),
        "applied_index": getattr(raft, "applied_index", None),
        "commit_index": getattr(raft, "commit_index", None),
        "fsm_pending": getattr(raft, "fsm_pending", None),
        "last_contact": getattr(raft, "last_contact", None),
        "last_log_index": getattr(raft, "last_log_index", None),
        "last_log_term": getattr(raft, "last_log_term", None),
        "last_snapshot_index": getattr(raft, "last_snapshot_index", None),
        "last_snapshot_term": getattr(raft, "last_snapshot_term", None),
        "latest_configuration_index": getattr(raft, "latest_configuration_index", None),
        "latest_configuration": members,
        "num_peers": getattr(raft, "num_peers", None),
    }


class NodeManager:
    def __init__(self, client: WeaviateClient):
        self.client = client

    def get_cluster_statistics(self) -> ClusterStatisticsData:
        """Fetch Raft consensus statistics from GET /v1/cluster/statistics."""
        stats = self.client.cluster.statistics()
        raw_nodes = getattr(stats, "statistics", None) or []
        node_entries: list[NodeStatisticsRow] = []
        for entry in raw_nodes:
            node_entries.append(
                {
                    "name": getattr(entry, "name", None),
                    "status": getattr(entry, "status", None),
                    "ready": getattr(entry, "ready", None),
                    "db_loaded": getattr(entry, "db_loaded", None),
                    "is_voter": getattr(entry, "is_voter", None),
                    "is_open": getattr(entry, "is_open", None),
                    "leader_id": getattr(entry, "leader_id", None),
                    "leader_address": getattr(entry, "leader_address", None),
                    "initial_last_applied_index": getattr(
                        entry, "initial_last_applied_index", None
                    ),
                    "candidates": getattr(entry, "candidates", None),
                    "raft": _serialize_raft_stats(getattr(entry, "raft", None)),
                }
            )

        return {
            "synchronized": bool(getattr(stats, "synchronized", False)),
            "nodes": node_entries,
        }

    def get_nodes(
        self,
        minimal: bool = False,
        shards: bool = False,
        collections: bool = False,
        collection: str | None = None,
        shard: str | None = None,
        include_empty_replication_factor: bool = True,
    ) -> NodeListData:
        """Return node, collection, or shard rows for the requested cluster view.

        When a collection has no shards, its replication factor requires a separate
        schema read. Only request it for consumers that display the factor.
        """
        if minimal:
            nodes = self.__get_nodes_minimal()
            nodes_data: list[NodeListRow] = [
                {"name": n.name, "status": str(n.status), "version": n.version}
                for n in nodes
            ]
            return {"nodes": nodes_data}

        nodes = self.__get_nodes_verbose(collection=collection, shard=shard)
        if collection:
            collection_shards = self.get_collection_shards(
                collection, nodes, shard_name=shard
            )
            rf = (
                (
                    self.client.collections.get(collection)
                    .config.get()
                    .replication_config.factor
                )
                if collection_shards or include_empty_replication_factor
                else None
            )
            shards_data: list[ShardListRow] = [
                {
                    "name": s.name,
                    "node_distribution": s.node_objects,
                    "status": str(s.vector_indexing_status),
                    "vector_queue_length": s.vector_queue_length,
                    "compressed": s.compressed,
                    "loaded": s.loaded,
                }
                for s in collection_shards
            ]
            return {
                "collection": collection,
                "replication_factor": rf,
                "shards": shards_data,
            }
        if shards or shard:
            shard_objects = self.get_shards_objects(nodes, shard_name=shard)
            shards_data = [
                {
                    "name": s.name,
                    "collection": s.collection,
                    "node_distribution": s.node_objects,
                    "status": str(s.vector_indexing_status),
                    "vector_queue_length": s.vector_queue_length,
                    "compressed": s.compressed,
                    "loaded": s.loaded,
                }
                for s in shard_objects
            ]
            return {"shards": shards_data}
        if collections:
            collection_objects = self.get_collections_objects(nodes)
            cols_data: list[CollectionListRow] = []
            for c in collection_objects:
                rf = (
                    self.client.collections.get(c.name)
                    .config.get()
                    .replication_config.factor
                )
                cols_data.append(
                    {
                        "name": c.name,
                        "replication_factor": rf,
                        "node_distribution": c.node_objects,
                        "total_objects": c.total_objects,
                    }
                )
            return {"collections": cols_data}
        node_objects = self.get_nodes_objects(nodes)
        nodes_data = [
            {
                "name": n.name,
                "status": str(n.status),
                "version": n.version,
                "object_count": n.object_count,
                "shard_count": n.shard_count,
            }
            for n in node_objects
        ]
        return {"nodes": nodes_data}

    def get_nodes_objects(
        self, nodes: Sequence[NodeVerbose] | None = None
    ) -> list[NodeInfo]:
        if nodes is None:
            nodes = self.__get_nodes_verbose()

        node_infos = []
        for node in nodes:
            object_count = (
                sum(shard.object_count for shard in node.shards) if node.shards else 0
            )
            shard_count = len(node.shards) if node.shards else 0

            node_infos.append(
                NodeInfo(
                    name=node.name,
                    status=node.status,
                    version=node.version,
                    object_count=object_count,
                    shard_count=shard_count,
                )
            )
        return node_infos

    def get_shards_objects(
        self, nodes=None, *, shard_name: str | None = None
    ) -> list[ShardInfo]:
        if nodes is None:
            nodes = self.__get_nodes_verbose(shard=shard_name)
        return self._collect_shards(nodes, shard_name=shard_name)

    @staticmethod
    def _collect_shards(
        nodes, *, collection: str | None = None, shard_name: str | None = None
    ) -> list[ShardInfo]:
        shard_dict: dict[str, ShardInfo] = {}

        for node in nodes:
            if not node.shards:
                continue

            for shard in node.shards:
                if collection is not None and shard.collection != collection:
                    continue
                if shard_name is not None and shard.name != shard_name:
                    continue
                shard_key = f"{shard.collection}:{shard.name}"
                qlen = int(getattr(shard, "vector_queue_length", 0) or 0)
                compressed = getattr(shard, "compressed", None)
                if shard_key not in shard_dict:
                    shard_dict[shard_key] = ShardInfo(
                        name=shard.name,
                        collection=shard.collection,
                        node_objects={},
                        vector_indexing_status=shard.vector_indexing_status,
                        loaded=shard.loaded,
                        vector_queue_length=qlen,
                        compressed=compressed,
                    )
                else:
                    shard_dict[shard_key].vector_queue_length += qlen
                    if compressed is True:
                        shard_dict[shard_key].compressed = True
                shard_dict[shard_key].node_objects[node.name] = shard.object_count

        return list(shard_dict.values())

    def get_collections_objects(self, nodes=None) -> list[CollectionInfo]:
        if nodes is None:
            nodes = self.__get_nodes_verbose()

        collection_dict: dict[str, CollectionInfo] = {}

        for node in nodes:
            if not node.shards:
                continue

            for shard in node.shards:
                if shard.collection not in collection_dict:
                    collection_dict[shard.collection] = CollectionInfo(
                        name=shard.collection, node_objects={}, total_objects=0
                    )

                current_count = collection_dict[shard.collection].node_objects.get(
                    node.name, 0
                )
                collection_dict[shard.collection].node_objects[node.name] = (
                    current_count + shard.object_count
                )
                collection_dict[shard.collection].total_objects += shard.object_count

        return list(collection_dict.values())

    def get_collection_shards(
        self,
        collection_name: str,
        nodes=None,
        *,
        shard_name: str | None = None,
    ) -> list[ShardInfo]:
        """Get shard information for a specific collection."""
        if nodes is None:
            nodes = self.__get_nodes_verbose(
                collection=collection_name, shard=shard_name
            )

        return self._collect_shards(
            nodes, collection=collection_name, shard_name=shard_name
        )

    def __get_nodes_verbose(
        self, collection: str | None = None, shard: str | None = None
    ) -> list[NodeVerbose]:
        if shard is not None:
            return self.client.cluster.nodes(
                output="verbose", collection=collection, shard=shard
            )
        return self.client.cluster.nodes(output="verbose", collection=collection)

    def __get_nodes_minimal(self) -> list[NodeMinimal]:
        return self.client.cluster.nodes(output="minimal")
