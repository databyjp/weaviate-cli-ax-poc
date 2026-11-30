"""Collections owned by a live test, never by name or prefix alone."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

from weaviate_cli.managers.collection_manager import CollectionManager


def temporary_name(purpose: str) -> str:
    return f"TmpWeaviateCli_{purpose}_{uuid4().hex}"


@contextmanager
def temporary_collection(
    manager: CollectionManager, purpose: str, schema: dict[str, Any]
) -> Iterator[str]:
    """Delete only the exact collection whose creation this context acknowledged."""
    name = temporary_name(purpose)
    manager.create_collection({**schema, "class": name})
    try:
        yield name
    finally:
        manager.delete_collection(name)
