"""Click commands for the 'alias' resource group."""

from __future__ import annotations

import click

from weaviate_cli.completion.complete import collection_name_complete
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.identifiers import ALIAS, QUALIFIED_COLLECTION
from weaviate_cli.runtime import (
    DEFAULT_CONTEXT_SETTINGS,
    AXGroup,
    dry_run_option,
    emit_dry_run,
    emit_success,
    emit_success_message,
    get_runtime,
    handle_command_error,
    leaf_json_option,
    sdk_client,
)


@click.group("alias", cls=AXGroup)
def alias_group() -> None:
    """Manage collection aliases in Weaviate."""


@alias_group.command("create", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("alias_name")
@click.argument("collection", shell_complete=collection_name_complete)
@leaf_json_option
@click.pass_context
def create_alias_cli(
    ctx: click.Context, alias_name: str, collection: str, json_output: bool | None
) -> None:
    """Create an alias pointing to a collection."""
    from weaviate_cli.managers.alias_manager import AliasManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "alias create"
    try:
        with sdk_client(ctx, runtime) as client:
            alias_man = AliasManager(client)
            alias_man.create_alias(alias_name=alias_name, collection=collection)
        emit_success_message(
            runtime,
            command,
            f"Alias '{alias_name}' to collection '{collection}' created successfully.",
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@alias_group.command("list", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.option(
    "--collection",
    default=None,
    help="Filter aliases by collection name.",
    shell_complete=collection_name_complete,
)
@leaf_json_option
@click.pass_context
def list_aliases_cli(
    ctx: click.Context, collection: str | None, json_output: bool | None
) -> None:
    """List all aliases, or aliases for a specific collection."""
    from weaviate_cli.managers.alias_manager import AliasManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "alias list"
    try:
        with sdk_client(ctx, runtime) as client:
            alias_man = AliasManager(client)
            aliases = (
                alias_man.list_aliases(collection=collection)
                if collection
                else alias_man.list_aliases()
            )
            aliases_data = [
                {"alias": a.alias, "collection": a.collection} for a in aliases.values()
            ]
            payload: dict[str, object] = (
                {"collection": collection, "aliases": aliases_data}
                if collection
                else {"aliases": aliases_data}
            )

        def _render_text() -> None:
            separator = "-" * 50
            if collection:
                click.echo(f"Aliases for collection '{collection}'")
                click.echo(f"\n{separator}")
                if not aliases:
                    click.echo(f"No aliases found for collection '{collection}'.")
                    return
            else:
                click.echo("Aliases")
                click.echo(f"\n{separator}")
                if not aliases:
                    click.echo("No aliases found.")
                    return
            for alias in aliases.values():
                alias_man.print_alias(alias)
                click.echo(f"\n{separator}")

        emit_success(runtime, payload, command=command, text_renderer=_render_text)
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@alias_group.command("get", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("alias_name")
@leaf_json_option
@click.pass_context
def get_alias_cli(
    ctx: click.Context, alias_name: str, json_output: bool | None
) -> None:
    """Get details for a specific alias."""
    from weaviate_cli.managers.alias_manager import AliasManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "alias get"
    try:
        with sdk_client(ctx, runtime) as client:
            alias_man = AliasManager(client)
            alias = alias_man.get_alias(alias_name=alias_name)
            if alias is None:
                raise CLIError(
                    code="ALIAS_NOT_FOUND",
                    message=f"Alias '{alias_name}' not found.",
                    exit_code=ExitCode.NOT_FOUND,
                    hint="Run 'weaviate-cli alias list' to see existing aliases.",
                )

        def _render_text() -> None:
            separator = "-" * 50
            click.echo(f"Alias '{alias_name}'")
            click.echo(f"\n{separator}")
            alias_man.print_alias(alias, json_output=False)
            click.echo(f"\n{separator}")

        emit_success(
            runtime,
            {"alias": alias.alias, "collection": alias.collection},
            command=command,
            text_renderer=_render_text,
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@alias_group.command("update", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("alias_name")
@click.argument("collection", shell_complete=collection_name_complete)
@dry_run_option
@leaf_json_option
@click.pass_context
def update_alias_cli(
    ctx: click.Context,
    alias_name: str,
    collection: str,
    dry_run: bool,
    json_output: bool | None,
) -> None:
    """Repoint an existing alias to a collection."""
    from weaviate_cli.managers.alias_manager import AliasManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "alias update"
    try:
        if dry_run:
            ALIAS.convert(alias_name, None, ctx)
            QUALIFIED_COLLECTION.convert(collection, None, ctx)
        with sdk_client(ctx, runtime) as client:
            alias_man = AliasManager(client)
            if dry_run:
                alias = alias_man.get_alias(alias_name)
                if alias is None:
                    raise CLIError(
                        "ALIAS_NOT_FOUND",
                        f"Alias '{alias_name}' not found.",
                        exit_code=ExitCode.NOT_FOUND,
                    )
                from weaviate_cli.managers.collection_manager import CollectionManager

                # The SDK's exists() capitalizes the namespace, not the collection.
                CollectionManager(client).get_collection(collection)
            else:
                alias_man.update_alias(alias_name=alias_name, collection=collection)

        if dry_run:
            emit_dry_run(
                ctx,
                runtime,
                command,
                action="update",
                alias=alias_name,
                current_collection=alias.collection,
                collection=collection,
                message=f"Would set alias '{alias_name}' to '{collection}' (currently '{alias.collection}').",
            )
            return
        emit_success_message(
            runtime,
            command,
            f"Alias '{alias_name}' to collection '{collection}' updated successfully.",
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@alias_group.command("delete", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("alias_name", type=ALIAS)
@leaf_json_option
@click.pass_context
def delete_alias_cli(
    ctx: click.Context, alias_name: str, json_output: bool | None
) -> None:
    """Delete a collection alias."""
    from weaviate_cli.managers.alias_manager import AliasManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "alias delete"
    try:
        with sdk_client(ctx, runtime) as client:
            alias_man = AliasManager(client)
            alias_man.delete_alias(alias_name=alias_name)
        emit_success_message(
            runtime, command, f"Alias '{alias_name}' deleted successfully."
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)
