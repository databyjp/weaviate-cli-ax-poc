from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import pytest

from test.temporary_collections import temporary_collection, temporary_name
from weaviate_cli.errors import CLIError
from weaviate_cli.managers.collection_manager import CollectionManager


def test_temporary_names_identify_purpose_and_are_unique():
    a, b = (temporary_name("Export") for _ in range(2))
    assert a != b
    assert all(name.startswith("TmpWeaviateCli_Export_") for name in (a, b))


def test_partial_setup_does_not_claim_a_preexisting_collection():
    owned = temporary_name("Owned")
    preexisting = temporary_name("Collision")
    existing = {preexisting, "Unrelated"}

    def find_collection(*, path, status_codes):
        name = path.removeprefix("/schema/")
        return (
            httpx.Response(200, json={"class": name})
            if name in existing
            else httpx.Response(404)
        )

    def create_collection(schema):
        name = schema["class"]
        existing.add(name)
        return SimpleNamespace(name=name)

    sdk = Mock()
    sdk._connection.get.side_effect = find_collection
    sdk.collections.create_from_dict.side_effect = create_collection
    sdk.collections.delete.side_effect = existing.remove
    manager = CollectionManager(sdk)
    with (
        patch(
            "test.temporary_collections.temporary_name",
            side_effect=[owned, preexisting],
        ),
        pytest.raises(CLIError) as collision,
        ExitStack() as cleanup,
    ):
        cleanup.enter_context(temporary_collection(manager, "Owned", {}))
        assert owned in existing
        cleanup.enter_context(temporary_collection(manager, "Collision", {}))
    assert collision.value.code == "COLLECTION_EXISTS"
    assert existing == {preexisting, "Unrelated"}
    sdk.collections.delete.assert_called_once_with(owned)
    sdk.collections.list_all.assert_not_called()
