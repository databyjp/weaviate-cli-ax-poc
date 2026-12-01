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
)


@click.group("alias", cls=AXGroup)
def alias_group() -> None:
    """Manage collection aliases in Weaviate."""


@alias_group.command("create")
@click.argument("alias_name")
@click.argument("collection", shell_complete=collection_name_complete)
def create_alias_cli(app: CommandContext, alias_name: str, collection: str) -> None:
    """Create an alias pointing to a collection."""
    from weaviate_cli.managers.alias_manager import AliasManager

    with app.sdk_client() as client:
        alias_man = AliasManager(client)
        alias_man.create_alias(alias_name=alias_name, collection=collection)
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
    from weaviate_cli.managers.alias_manager import AliasManager

    with app.sdk_client() as client:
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

    app.ok(payload, text_renderer=_render_text)


@alias_group.command("get")
@click.argument("alias_name")
def get_alias_cli(app: CommandContext, alias_name: str) -> None:
    """Get details for a specific alias."""
    from weaviate_cli.managers.alias_manager import AliasManager

    with app.sdk_client() as client:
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
    from weaviate_cli.managers.alias_manager import AliasManager

    if dry_run:
        try:
            ALIAS.convert(alias_name, None, app.click_ctx)
            QUALIFIED_COLLECTION.convert(collection, None, app.click_ctx)
        except click.BadParameter as exc:
            # Preview validates after parsing, so report a command error rather than a parser hint.
            raise classify_exception(exc) from exc
    with app.sdk_client() as client:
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
        app.dry_run(
            action="update",
            alias=alias_name,
            current_collection=alias.collection,
            collection=collection,
            message=f"Would set alias '{alias_name}' to '{collection}' (currently '{alias.collection}').",
        )
        return
    app.ok_message(
        f"Alias '{alias_name}' to collection '{collection}' updated successfully."
    )


@alias_group.command("delete")
@click.argument("alias_name", type=ALIAS)
def delete_alias_cli(app: CommandContext, alias_name: str) -> None:
    """Delete a collection alias."""
    from weaviate_cli.managers.alias_manager import AliasManager

    with app.sdk_client() as client:
        alias_man = AliasManager(client)
        alias_man.delete_alias(alias_name=alias_name)
    app.ok_message(f"Alias '{alias_name}' deleted successfully.")
