"""Click commands for the 'node' resource group."""

from __future__ import annotations

from typing import TYPE_CHECKING

import click

from weaviate_cli.completion.complete import collection_name_complete
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.formatting import render_table
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
)

if TYPE_CHECKING:
    from weaviate_cli.managers.node_manager import ClusterStatisticsData, NodeListData


def _render_cluster_statistics(payload: ClusterStatisticsData) -> None:
    node_entries = payload["nodes"]
    click.echo(f"Cluster Synchronized: {payload['synchronized']}")
    if not node_entries:
        click.echo("No node statistics reported.")
    else:
        table_rows = []
        headers = [
            "Node",
            "Status",
            "Ready",
            "Raft State",
            "Leader",
            "Term",
            "Applied/Commit",
            "FSM Pending",
            "Voter",
        ]
        for node in node_entries:
            raft = node["raft"] or {}
            applied = raft.get("applied_index", "-")
            commit = raft.get("commit_index", "-")
            table_rows.append(
                [
                    node["name"],
                    node["status"],
                    node["ready"],
                    raft.get("state", "-"),
                    node["leader_id"] or "-",
                    raft.get("term", "-"),
                    f"{applied}/{commit}",
                    raft.get("fsm_pending", "-"),
                    node["is_voter"],
                ]
            )
        render_table(headers, table_rows, align="l")


def _node_distribution(distribution: dict[str, int]) -> str:
    return ", ".join(f"{node}: {count}" for node, count in distribution.items())


def _render_nodes(result: NodeListData, *, minimal: bool) -> None:
    table_rows = []
    if "nodes" in result:
        headers = ["Node Name", "Status", "Version"] + (
            [] if minimal else ["Object Count", "Shard Count"]
        )
        for node in result["nodes"]:
            row: list[object] = [node["name"], node["status"], node["version"]]
            if not minimal:
                row.extend([node.get("object_count"), node.get("shard_count")])
            table_rows.append(row)
    elif "collections" in result:
        headers = [
            "Col. Name",
            "Repl. Factor",
            "Node Distribution",
            "Total Objects",
        ]
        for col in result["collections"]:
            table_rows.append(
                [
                    col["name"],
                    col["replication_factor"],
                    _node_distribution(col["node_distribution"]),
                    col["total_objects"],
                ]
            )
    else:
        collection = result.get("collection")
        if collection and not result["shards"]:
            click.echo(f"No shards found for collection '{collection}'")
            return
        if collection:
            click.echo(
                f"\nCollection: {collection} (Replication Factor: {result.get('replication_factor')})"
            )
        headers = [
            "Shard Name",
            *([] if collection else ["Collection"]),
            "Node Distribution",
            "Status",
            "Queue Length",
            "Compressed",
            "Loaded",
        ]
        for shard in result["shards"]:
            table_rows.append(
                [
                    shard["name"],
                    *([] if collection else [shard.get("collection")]),
                    _node_distribution(shard["node_distribution"]),
                    shard["status"],
                    shard["vector_queue_length"],
                    shard["compressed"],
                    shard["loaded"],
                ]
            )
    render_table(headers, table_rows)


@click.group("node", cls=AXGroup)
def node_group() -> None:
    """Inspect Weaviate cluster nodes and Raft consensus statistics."""


@node_group.command(
    "list",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl node list --minimal\n"
        "  weaviatectl node list --shards\n"
        "  weaviatectl node list --collection Articles --shard shard-1"
    ),
)
@click.option(
    "--minimal",
    is_flag=True,
    help="Get minimal node information (fast for large clusters).",
)
@click.option(
    "--shards",
    is_flag=True,
    help="Show per-shard node information (including async vector queue length and compression).",
)
@click.option(
    "--collections",
    is_flag=True,
    help="Show per-collection node information.",
)
@click.option(
    "--collection",
    default=None,
    help="Filter shard details to a specific collection (may be combined with --shards and --shard).",
    shell_complete=collection_name_complete,
)
@click.option(
    "--shard",
    default=None,
    type=str,
    help="Filter shard details to a specific shard name (may be combined with --shards and --collection).",
)
def list_nodes_cli(
    app: CommandContext,
    minimal: bool,
    shards: bool,
    collections: bool,
    collection: str | None,
    shard: str | None,
) -> None:
    """List cluster nodes and their status."""
    from weaviate_cli.managers.node_manager import NodeManager

    shard_view = bool(shards or collection or shard)
    if sum([shard_view, collections, minimal]) > 1:
        raise CLIError(
            code="CONFLICTING_OPTIONS",
            message=(
                "Shard options (--shards, --collection, --shard) cannot be combined "
                "with --minimal or --collections, and --minimal cannot be combined "
                "with --collections."
            ),
            exit_code=ExitCode.USAGE,
        )
    with app.sdk_client() as client:
        node_man = NodeManager(client)
        result = node_man.get_nodes(
            minimal=minimal,
            shards=shards,
            collections=collections,
            collection=collection,
            shard=shard,
            include_empty_replication_factor=app.json_output,
        )
    app.ok(result, text_renderer=lambda: _render_nodes(result, minimal=minimal))


@node_group.command(
    "stats",
    epilog=(
        "\b\nExamples:\n  weaviatectl node stats\n  weaviatectl node stats --no-json"
    ),
)
def node_stats_cli(
    app: CommandContext,
) -> None:
    """Show Raft consensus and cluster synchronization statistics (/v1/cluster/statistics)."""
    from weaviate_cli.managers.node_manager import NodeManager

    with app.sdk_client() as client:
        node_man = NodeManager(client)
        result = node_man.get_cluster_statistics()
    app.ok(result, text_renderer=lambda: _render_cluster_statistics(result))
