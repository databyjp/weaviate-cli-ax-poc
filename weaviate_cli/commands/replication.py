"""Click commands for the 'replication' resource group."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import click

from weaviate_cli.formatting import render_table

if TYPE_CHECKING:
    import weaviate.outputs.replication as wvor

from weaviate_cli.completion.complete import collection_name_complete
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
    yes_option,
)


def _replication_to_dict(op: Any, *, include_history: bool = True) -> dict[str, Any]:
    data: dict[str, Any] = {
        "uuid": str(op.uuid),
        "type": op.transfer_type.value,
        "collection": op.collection,
        "shard": op.shard,
        "source_node": op.source_node,
        "target_node": op.target_node,
        "status": op.status.state.value,
        "errors": list(op.status.errors) if op.status.errors else [],
    }
    if include_history and op.status_history is not None:
        data["status_history"] = [
            {
                "state": s.state.value,
                "errors": list(s.errors) if s.errors else [],
            }
            for s in op.status_history
        ]
    return data


def _last_error(replication: wvor.ReplicateOperation) -> str:
    """Get the last error from a replication operation."""
    if len(replication.status.errors) > 0:
        return replication.status.errors[0]
    if replication.status_history is not None:
        for status in replication.status_history:
            if len(status.errors) > 0:
                return status.errors[0]
    return ""


def _render_replication(replication: wvor.ReplicateOperation) -> None:
    """Print replication in a human-readable format."""

    click.echo(f"{'-' * 6} {replication.uuid} {'-' * 6}")  # uuid is 36 chars long
    click.echo(f"Type: {replication.transfer_type.value}")
    click.echo(f"Collection: {replication.collection}")
    click.echo(f"Shard: {replication.shard}")
    click.echo(f"Source Node: {replication.source_node}")
    click.echo(f"Target Node: {replication.target_node}")

    click.echo(f"Status: {replication.status.state.value}")
    last_error = _last_error(replication)
    if last_error != "":
        click.echo(f"Last Error: {last_error}")

    if len(replication.status.errors) > 0:
        click.echo("Errors:")
        for error in replication.status.errors:
            click.echo(f"  - {error}")

    click.echo("-" * 50)

    if replication.status_history is not None:
        click.echo("Status History:")
        for status in replication.status_history:
            click.echo(f"  - {status.state.value}")
            if len(status.errors) > 0:
                click.echo("    Errors:")
                for error in status.errors:
                    click.echo(f"      - {error}")
                click.echo("-" * 50)


def _render_replications(replications: wvor.ReplicateOperations) -> None:
    """Print a list of replications in a human-readable format."""

    if not replications:
        click.echo("No replications found.")
        return

    table_rows = []
    headers = [
        "UUID",
        "Status",
        "Collection",
        "Shard",
        "Source Node",
        "Target Node",
        "Type",
        "History",
        "Last Error",
    ]

    for replication in replications:
        table_rows.append(
            [
                replication.uuid,
                replication.status.state.value,
                replication.collection,
                replication.shard,
                replication.source_node,
                replication.target_node,
                replication.transfer_type.value,
                (
                    " | ".join(
                        status.state.value for status in replication.status_history
                    )
                    if replication.status_history
                    else ""
                ),
                _last_error(replication),
            ]
        )

    render_table(headers, table_rows)


@click.group("replication", cls=AXGroup)
def replication_group() -> None:
    """Manage shard replication operations in Weaviate."""


@replication_group.command("create")
@click.option(
    "--collection",
    required=True,
    help="The name of the collection containing the shard to replicate.",
    shell_complete=collection_name_complete,
)
@click.option(
    "--shard",
    required=True,
    help="The shard to replicate.",
)
@click.option(
    "--source-node",
    required=True,
    help="The source node of the shard replication.",
)
@click.option(
    "--target-node",
    required=True,
    help="The target node of the shard replication.",
)
@click.option(
    "--type",
    "type_",
    default="MOVE",
    type=click.Choice(["COPY", "MOVE"]),
    help="The type of replication to perform (default: 'MOVE', requires --yes).",
)
@click.option(
    "--yes", "-y", is_flag=True, help="Confirm removing the source replica for MOVE."
)
@click.option(
    "--wait",
    is_flag=True,
    default=False,
    help="Wait for the replication operation to reach READY before returning.",
)
@click.option(
    "--timeout",
    type=float,
    default=300.0,
    show_default=True,
    help="Maximum seconds to wait when --wait is enabled.",
)
def create_replication_cli(
    app: CommandContext,
    collection: str,
    shard: str,
    source_node: str,
    target_node: str,
    type_: str,
    yes: bool,
    wait: bool,
    timeout: float,
) -> None:
    """Create and start a shard replication operation."""
    from weaviate_cli.managers.replication_manager import ReplicationManager

    if type_ == "MOVE":
        app.require_confirmation(
            yes=yes,
            message=f"Moving shard '{shard}' removes its replica on '{source_node}' and requires --yes.",
        )
    with app.sdk_client() as client:
        manager = ReplicationManager(client)
        uuid = manager.start_replication(
            collection=collection,
            shard=shard,
            source_node=source_node,
            target_node=target_node,
            type_=type_,
        )
        if wait:
            final_op = manager.wait_for_replication(uuid, timeout=timeout)
            data = _replication_to_dict(final_op, include_history=False)
            data["waited"] = True
            msg = f"Replication '{uuid}' completed with status: {data['status']}."
        else:
            msg = f"Replication successfully started with UUID: {uuid}."
            data = {"status": "success", "uuid": str(uuid), "message": msg}
    app.ok(data, text_renderer=lambda: click.echo(msg))


@replication_group.command("list")
@click.option(
    "--collection",
    default=None,
    help="Filter replications by collection.",
    shell_complete=collection_name_complete,
)
@click.option(
    "--shard",
    default=None,
    help="Filter replications by shard (requires --collection).",
)
@click.option(
    "--target-node",
    default=None,
    help="Filter replications by target node.",
)
@click.option(
    "--history/--no-history",
    default=False,
    help="Include replication operation history.",
)
def list_replications_cli(
    app: CommandContext,
    collection: str | None,
    shard: str | None,
    target_node: str | None,
    history: bool,
) -> None:
    """List replication operations, optionally filtered by collection, shard, or node."""
    from weaviate_cli.managers.replication_manager import ReplicationManager

    if shard and not collection:
        raise CLIError(
            code="INVALID_OPTIONS",
            message="Please provide --collection when specifying --shard.",
            exit_code=ExitCode.USAGE,
        )

    with app.sdk_client() as client:
        manager = ReplicationManager(client)
        ops = manager.query_replications(
            collection=collection,
            shard=shard,
            target_node=target_node,
            include_history=history,
        )

        reps = [_replication_to_dict(op, include_history=history) for op in (ops or [])]
    app.ok(
        {"replications": reps},
        text_renderer=lambda: _render_replications(ops),
    )


@replication_group.command("get")
@click.argument("op_id")
@click.option(
    "--history/--no-history",
    default=False,
    help="Include replication operation history.",
)
def get_replication_cli(app: CommandContext, op_id: str, history: bool) -> None:
    """Get a replication operation by OP_ID."""
    from weaviate_cli.managers.replication_manager import ReplicationManager

    with app.sdk_client() as client:
        manager = ReplicationManager(client)
        op = manager.get_replication(op_id=op_id, include_history=history)
        if op is None:
            raise CLIError(
                code="REPLICATION_NOT_FOUND",
                message=f"No replication operation found with UUID '{op_id}'.",
                exit_code=ExitCode.NOT_FOUND,
                hint="Run 'weaviate-cli replication list' to see existing replication operations.",
            )
    app.ok(
        _replication_to_dict(op, include_history=True),
        text_renderer=lambda: _render_replication(op),
    )


@replication_group.command("cancel")
@click.argument("op_id")
def cancel_replication_cli(app: CommandContext, op_id: str) -> None:
    """Cancel a replication operation by OP_ID."""
    from weaviate_cli.managers.replication_manager import ReplicationManager

    with app.sdk_client() as client:
        manager = ReplicationManager(client)
        manager.cancel_replication(op_id=op_id)
        msg = f"Replication with UUID '{op_id}' cancelled successfully."
    app.ok(
        {"status": "success", "uuid": op_id, "message": msg},
        text_renderer=lambda: click.echo(msg),
    )


@replication_group.command("delete")
@click.argument("op_id", type=click.UUID, required=False, default=None)
@click.option(
    "--all",
    "delete_all",
    is_flag=True,
    help="Delete all replication operations (requires --yes).",
)
@yes_option("Confirm deleting all replication operations (required with --all).")
def delete_replication_cli(
    app: CommandContext,
    op_id: str | None,
    delete_all: bool,
    yes: bool,
) -> None:
    """Delete a replication operation by OP_ID, or all with --all --yes."""
    from weaviate_cli.managers.replication_manager import ReplicationManager

    if delete_all and op_id:
        raise CLIError(
            code="CONFLICTING_OPTIONS",
            message="Cannot specify both OP_ID and --all.",
            exit_code=ExitCode.USAGE,
        )
    if not delete_all and not op_id:
        raise CLIError(
            code="MISSING_OP_ID",
            message="Either OP_ID or --all must be specified.",
            exit_code=ExitCode.USAGE,
            hint="Example: 'weaviate-cli replication delete <op-id>' or 'weaviate-cli replication delete --all --yes'.",
        )
    if delete_all:
        app.require_confirmation(
            yes=yes,
            message="Deleting all replication operations is destructive and requires --yes.",
            hint="Re-run with 'weaviate-cli replication delete --all --yes' after confirming.",
        )

    with app.sdk_client() as client:
        manager = ReplicationManager(client)
        if delete_all:
            manager.delete_all_replication()
            msg = "All replications scheduled for deletion successfully."
            data = {"status": "success", "deleted_all": True, "message": msg}
        else:
            assert op_id is not None
            op_id = str(op_id)
            manager.delete_replication(op_id=op_id)
            msg = f"Replication scheduled for deletion successfully with UUID: {op_id}"
            data = {"status": "success", "uuid": op_id, "message": msg}
    app.ok(data, text_renderer=lambda: click.echo(msg))
