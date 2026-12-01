"""Click commands for the 'shard' resource group."""

from __future__ import annotations

import click

from weaviate_cli.completion.complete import collection_name_complete
from weaviate_cli.defaults import GetShardsDefaults, UpdateShardsDefaults
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
    yes_option,
)


@click.group("shard", cls=AXGroup)
def shard_group() -> None:
    """Inspect and manage collection shards."""


@shard_group.command("list")
@click.option(
    "--collection",
    default=GetShardsDefaults.collection,
    help="Filter shards to a specific collection.",
    shell_complete=collection_name_complete,
)
def list_shards_cli(app: CommandContext, collection: str | None) -> None:
    """List shards for all collections or a specific collection."""
    from weaviate_cli.managers.shard_manager import ShardManager

    with app.sdk_client() as client:
        groups = ShardManager(client).iter_shards(collection)
        if app.json_output:
            rows = [
                {
                    "collection": name,
                    "shards": [
                        {
                            "name": getattr(s, "name", "N/A"),
                            "status": str(getattr(s, "status", "N/A")),
                            "vector_queue_length": getattr(
                                s, "vector_queue_size", None
                            ),
                        }
                        for s in shards
                    ],
                    "total_shards": len(shards),
                }
                for name, shards in groups
            ]
            data = (
                rows[0]
                if collection is not None
                else {"collections": rows, "total_collections": len(rows)}
            )
        else:
            total = 0
            for name, shards in groups:
                total += 1
                click.echo(f"Collection {name:<29}: Shards {len(shards):<15}")
                for shard in shards:
                    click.echo(
                        f"Shard Name: {getattr(shard, 'name', 'N/A')}, Status: {getattr(shard, 'status', 'N/A')}, Queue Length: {getattr(shard, 'vector_queue_size', 'N/A')}"
                    )
            if collection is None:
                click.echo(f"{'':<30}{'':<16}")
                click.echo(f"Total: {total} collections")
            return
    app.ok(data)


@shard_group.command("update")
@click.option(
    "--collection",
    default=UpdateShardsDefaults.collection,
    help="The name of the collection to update shards for.",
    shell_complete=collection_name_complete,
)
@click.option(
    "--status",
    default=UpdateShardsDefaults.status,
    type=click.Choice(["READY", "READONLY"]),
    help=f"Target shard status (default: '{UpdateShardsDefaults.status}').",
)
@click.option(
    "--shards",
    default=UpdateShardsDefaults.shards,
    help="Comma separated list of shard names to update.",
)
@click.option(
    "--all",
    "update_all",
    is_flag=True,
    help="Update shards across all collections (requires --yes).",
)
@yes_option(
    "Confirm updates to multiple shards, all shards in a collection, or all collections."
)
def update_shards_cli(
    app: CommandContext,
    status: str,
    collection: str | None,
    shards: str | None,
    update_all: bool,
    yes: bool,
) -> None:
    """Update shard statuses."""
    from weaviate_cli.managers.shard_manager import ShardManager

    if not update_all and collection is None:
        raise CLIError(
            code="MISSING_TARGET",
            message="Either --collection or --all must be specified.",
            exit_code=ExitCode.USAGE,
            hint="Specify --collection and a shard selector, or --all.",
        )
    if shards is not None and any(not name.strip() for name in shards.split(",")):
        raise ValueError("--shards cannot contain an empty name.")
    if update_all or shards is None or "," in shards:
        app.require_confirmation(
            yes=yes, message="Updating multiple or all shards requires --yes."
        )

    with app.sdk_client() as client:
        updates = ShardManager(client).iter_shard_updates(
            status=status, collection=collection, shards=shards, all=update_all
        )
        if app.json_output:
            rows = [
                {"collection": name, "shards_updated": selected}
                for name, selected in updates
            ]
            data = {
                "status": "success",
                **(
                    {"state": status, "collections": rows}
                    if update_all
                    else {**rows[0], "state": status}
                ),
            }
        else:
            for name, selected in updates:
                click.echo(
                    f"Shards '{selected}' updated to state '{status}' for collection '{name}'"
                )
            return
    app.ok(data)


@shard_group.command("state")
@click.argument("collection", shell_complete=collection_name_complete)
@click.option(
    "--shard",
    default=None,
    help="Filter sharding state to a specific shard.",
)
def shard_state_cli(
    app: CommandContext,
    collection: str,
    shard: str | None,
) -> None:
    """Inspect sharding state for a collection."""
    from weaviate.exceptions import UnexpectedStatusCodeError

    from weaviate_cli.managers.cluster_manager import ClusterManager

    with app.sdk_client() as client:
        manager = ClusterManager(client, click.echo)
        try:
            state = manager.query_sharding_state(collection, shard)
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            if status_code is None and isinstance(
                exc.__cause__, UnexpectedStatusCodeError
            ):
                status_code = getattr(exc.__cause__, "status_code", None)
            if status_code == 501:
                raise CLIError(
                    code="SHARDING_STATE_UNSUPPORTED",
                    message=(
                        f"Sharding state endpoint returned HTTP 501 Not Implemented for "
                        f"collection '{collection}'."
                    ),
                    exit_code=ExitCode.RUNTIME,
                    hint=(
                        "The sharding-state endpoint requires a cluster with replication "
                        "enabled. Use 'weaviate-cli shard list --collection "
                        f"{collection}' or 'weaviate-cli node list --collection "
                        f"{collection}' to inspect shard status."
                    ),
                    details={"status_code": 501},
                ) from exc
            raise
        if not state:
            raise CLIError(
                code="SHARDING_STATE_NOT_FOUND",
                message=f"No sharding state found for collection '{collection}'.",
                exit_code=ExitCode.NOT_FOUND,
            )

        shards_data = [
            {
                "name": s.name,
                "replicas": list(s.replicas) if s.replicas else [],
            }
            for s in state.shards
        ]

    def _render_text() -> None:
        if shard:
            click.echo(
                f"Sharding state for collection '{collection}', shard '{shard}':"
            )
        else:
            click.echo(f"Sharding state for collection '{collection}':")
        manager.print_sharding_state(state, json_output=False)

    app.ok(
        {"collection": collection, "shards": shards_data}, text_renderer=_render_text
    )
