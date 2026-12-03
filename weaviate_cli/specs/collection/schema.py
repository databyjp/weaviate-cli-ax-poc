import copy
import re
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


def parse_collection_json(
    raw: str, *, source: str = "input"
) -> tuple[str, dict[str, Any]]:
    """Return the submitted name and the unmodified collection definition."""
    definition = parse_json_object(raw, source=source, label="Collection definition")
    return collection_name(definition), definition


def collection_name(definition: dict[str, Any]) -> str:
    """Read one case-insensitive 'class' field without rewriting the request."""
    keys = [key for key in definition if re.fullmatch("class", key, re.IGNORECASE)]
    if len(keys) > 1:
        raise CLIError(
            "INVALID_COLLECTION_SPEC",
            f"Specify 'class' only once; found {', '.join(keys)}.",
            exit_code=ExitCode.USAGE,
        )
    name = require_name(
        definition, keys[0] if keys else "class", "INVALID_COLLECTION_SPEC"
    )
    if name in (".", "..") or any(char in name for char in "/\\?#%"):
        raise CLIError(
            "INVALID_COLLECTION_SPEC",
            "'class' must name one collection, not a URL path.",
            exit_code=ExitCode.USAGE,
        )
    return name
