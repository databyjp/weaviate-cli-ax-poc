"""Click commands for the 'alias' resource group."""

from __future__ import annotations

import click

from weaviate_cli.completion.complete import collection_name_complete
from weaviate_cli.errors import CLIError, ExitCode, classify_exception
from weaviate_cli.identifiers import ALIAS, QUALIFIED_COLLECTION
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
    dry_run_option,
    yes_option,
)


@click.group("alias", cls=AXGroup)
def alias_group() -> None:
    """Manage collection aliases in Weaviate."""


@alias_group.command("create")
@click.argument("alias_name")
@click.argument("collection", shell_complete=collection_name_complete)
def create_alias_cli(app: CommandContext, alias_name: str, collection: str) -> None:
    """Create an alias pointing to a collection."""
    from weaviate_cli.managers.alias_manager import create_alias

    with app.sdk_client() as client:
        create_alias(client, alias_name, collection)
    app.ok_message(
        f"Alias '{alias_name}' to collection '{collection}' created successfully."
    )


@alias_group.command("list")
@click.option(
    "--collection",
    default=None,
    help="Filter aliases by collection name.",
    shell_complete=collection_name_complete,
)
def list_aliases_cli(app: CommandContext, collection: str | None) -> None:
    """List all aliases, or aliases for a specific collection."""
    with app.sdk_client() as client:
        aliases = client.alias.list_all(collection=collection)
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
            click.echo(f"Alias: {alias.alias} -> {alias.collection}")
            click.echo(f"\n{separator}")

    app.ok(payload, text_renderer=_render_text)


@alias_group.command("get")
@click.argument("alias_name")
def get_alias_cli(app: CommandContext, alias_name: str) -> None:
    """Get details for a specific alias."""
    with app.sdk_client() as client:
        alias = client.alias.get(alias_name=alias_name)
        if alias is None:
            raise CLIError(
                code="ALIAS_NOT_FOUND",
                message=f"Alias '{alias_name}' not found.",
                exit_code=ExitCode.NOT_FOUND,
                hint="Run 'weaviatectl alias list' to see existing aliases.",
            )

    def _render_text() -> None:
        separator = "-" * 50
        click.echo(f"Alias '{alias_name}'")
        click.echo(f"\n{separator}")
        click.echo(f"Alias: {alias.alias} -> {alias.collection}")
        click.echo(f"\n{separator}")

    app.ok(
        {"alias": alias.alias, "collection": alias.collection},
        text_renderer=_render_text,
    )


@alias_group.command("update")
@click.argument("alias_name")
@click.argument("collection", shell_complete=collection_name_complete)
@dry_run_option
def update_alias_cli(
    app: CommandContext,
    alias_name: str,
    collection: str,
    dry_run: bool,
) -> None:
    """Repoint an existing alias to a collection."""
    from weaviate_cli.managers.alias_manager import preview_alias_update, update_alias

    if dry_run:
        try:
            _ = ALIAS.convert(alias_name, None, app.click_ctx)
            _ = QUALIFIED_COLLECTION.convert(collection, None, app.click_ctx)
        except click.BadParameter as exc:
            # Preview validates after parsing, so report a command error rather than a parser hint.
            raise classify_exception(exc) from exc
        with app.sdk_client() as client:
            alias = preview_alias_update(client, alias_name, collection)
        app.dry_run(
            action="update",
            alias=alias_name,
            current_collection=alias.collection,
            collection=collection,
            message=f"Would set alias '{alias_name}' to '{collection}' (currently '{alias.collection}').",
        )
        return
    with app.sdk_client() as client:
        update_alias(client, alias_name, collection)
    app.ok_message(
        f"Alias '{alias_name}' to collection '{collection}' updated successfully."
    )


@alias_group.command("delete")
@click.argument("alias_name", type=ALIAS)
@yes_option("Confirm removal of the alias binding (required).")
def delete_alias_cli(app: CommandContext, alias_name: str, yes: bool) -> None:
    """Remove an alias without deleting the collection or its data."""
    app.require_confirmation(
        yes=yes, message=f"Deleting alias '{alias_name}' requires --yes."
    )
    with app.sdk_client() as client:
        if not client.alias.delete(alias_name=alias_name):
            raise CLIError(
                code="ALIAS_NOT_FOUND",
                message=f"Alias '{alias_name}' not found.",
                exit_code=ExitCode.NOT_FOUND,
            )
    app.ok_message(f"Alias '{alias_name}' deleted successfully.")
