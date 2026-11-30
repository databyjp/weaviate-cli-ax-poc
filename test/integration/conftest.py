from contextlib import ExitStack

import pytest

from test.temporary_collections import temporary_collection


@pytest.fixture
def create_temp_collection(collection_manager):
    with ExitStack() as cleanup:

        def create(purpose, schema):
            return cleanup.enter_context(
                temporary_collection(collection_manager, purpose, schema)
            )

        yield create
