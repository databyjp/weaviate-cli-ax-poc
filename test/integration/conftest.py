import os
from collections.abc import Iterator
from contextlib import ExitStack

import pytest
import weaviate

from test.temporary_collections import temporary_collection
from weaviate_cli.managers.collection_manager import CollectionManager
from weaviate_cli.managers.config_manager import ConfigManager


@pytest.fixture(scope="session", autouse=True)
def verify_server_version():
    """Refuse to run the matrix against a server other than the requested image."""
    expected = os.environ.get("WEAVIATE_VERSION")
    if expected:
        with ConfigManager().get_client() as target:
            assert target.get_meta()["version"] == expected


@pytest.fixture
def client() -> Iterator[weaviate.WeaviateClient]:
    client = ConfigManager().get_client()
    try:
        yield client
    finally:
        client.close()


@pytest.fixture
def collection_manager(client: weaviate.WeaviateClient) -> CollectionManager:
    return CollectionManager(client)


@pytest.fixture
def create_temp_collection(collection_manager):
    with ExitStack() as cleanup:

        def create(purpose, schema):
            return cleanup.enter_context(
                temporary_collection(collection_manager, purpose, schema)
            )

        yield create
