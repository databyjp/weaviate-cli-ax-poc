import copy
from typing import Any

from weaviate_cli.errors import CLIError, ExitCode

from .common import parse_json_object

COLLECTION_TEMPLATE: dict[str, Any] = {
    "class": "Articles",
    "description": "Collection description",
    "vectorConfig": {
        "default": {
            "vectorizer": {"none": {}},
        },
    },
    "properties": [
        {
            "name": "title",
            "dataType": ["text"],
            "description": "Document title",
        },
        {
            "name": "body",
            "dataType": ["text"],
            "description": "Document body",
        },
        {
            "name": "category",
            "dataType": ["text"],
            "description": "Exact-match filter category",
            "tokenization": "field",
            "indexSearchable": False,
        },
    ],
    "multiTenancyConfig": {
        "enabled": False,
    },
}


def get_collection_template() -> dict[str, Any]:
    """Return a fresh copy of the starter Weaviate /v1/schema collection template."""
    return copy.deepcopy(COLLECTION_TEMPLATE)


def require_name(document: dict[str, Any], field: str, error_code: str) -> str:
    """Read the name needed to identify the operation's target."""
    name = document.get(field)
    if not isinstance(name, str) or not name.strip():
        raise CLIError(
            error_code,
            f"Supply a non-empty '{field}' in the definition.",
            exit_code=ExitCode.USAGE,
        )
    return name


def parse_collection_json(raw: str, *, source: str = "input") -> dict[str, Any]:
    """Read a collection definition and its target without interpreting server fields."""
    definition = parse_json_object(raw, source=source, label="Collection definition")
    collection_name(definition)
    return definition


def collection_name(definition: dict[str, Any]) -> str:
    """Read the literal path segment used for the SDK's existence check."""
    name = require_name(definition, "class", "INVALID_COLLECTION_SPEC")
    if name in (".", "..") or any(char in name for char in "/\\?#%"):
        raise CLIError(
            "INVALID_COLLECTION_SPEC",
            "'class' must name one collection, not a URL path.",
            exit_code=ExitCode.USAGE,
        )
    return name
