import re
from typing import cast

from weaviate.aliases.alias import AliasReturn
from weaviate.client import WeaviateClient
from weaviate.exceptions import UnexpectedStatusCodeError

from weaviate_cli.errors import CLIError, ExitCode


def create_alias(client: WeaviateClient, alias_name: str, collection: str) -> None:
    """Create an alias, reporting an existing binding as a conflict."""
    try:
        client.alias.create(alias_name=alias_name, target_collection=collection)
    except UnexpectedStatusCodeError as exc:
        # Raft forwarding loses ErrAliasExists but retains the duplicate message.
        prefix = {
            422: "validation: ",
            500: "rpc error: code = Internal desc = ",
        }.get(exc.status_code)
        body = cast(object, exc.error)  # For HTTP errors the SDK exposes decoded JSON.
        errors = body.get("error") if isinstance(body, dict) else None
        if prefix and isinstance(errors, list):
            for entry in errors:
                message = entry.get("message") if isinstance(entry, dict) else None
                if isinstance(message, str) and re.fullmatch(
                    prefix
                    + r"updating schema: TYPE_CREATE_ALIAS: create alias: .+, alias already exists",
                    message,
                ):
                    raise CLIError(
                        "CONFLICT",
                        message,
                        exit_code=ExitCode.NOT_FOUND,
                        details={"status_code": exc.status_code},
                    ) from exc
        raise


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
