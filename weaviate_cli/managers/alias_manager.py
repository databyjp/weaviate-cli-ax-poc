from weaviate.aliases.alias import AliasReturn
from weaviate.client import WeaviateClient

from weaviate_cli.errors import CLIError, ExitCode


def update_alias(client: WeaviateClient, alias_name: str, collection: str) -> None:
    """Repoint an existing alias or raise ALIAS_NOT_FOUND if it disappeared."""
    if not client.alias.update(alias_name=alias_name, new_target_collection=collection):
        raise CLIError(
            "ALIAS_NOT_FOUND",
            f"Alias '{alias_name}' not found.",
            exit_code=ExitCode.NOT_FOUND,
        )


def preview_alias_update(
    client: WeaviateClient, alias_name: str, collection: str
) -> AliasReturn:
    """Return the current alias after verifying that its proposed target exists."""
    from weaviate_cli.managers.collection_manager import CollectionManager

    alias = client.alias.get(alias_name=alias_name)
    if alias is None:
        raise CLIError(
            "ALIAS_NOT_FOUND",
            f"Alias '{alias_name}' not found.",
            exit_code=ExitCode.NOT_FOUND,
        )
    # The SDK's exists() capitalizes the namespace, not the collection.
    CollectionManager(client).get_collection(collection)
    return alias
