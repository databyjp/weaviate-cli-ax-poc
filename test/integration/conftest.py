import json
import os
from collections.abc import Iterator, Sequence
from contextlib import ExitStack
from typing import Any

import pytest
import weaviate
from click.testing import CliRunner, Result

from test.temporary_collections import temporary_collection
from weaviate_cli.main import main
from weaviate_cli.managers.collection_manager import CollectionManager
from weaviate_cli.managers.config_manager import ConfigManager


@pytest.fixture
def invoke_cli():
    runner = CliRunner(mix_stderr=False)

    def invoke(
        args: str | Sequence[str],
        *,
        env: dict[str, str] | None = None,
        input: str | None = None,
    ) -> Result:
        return runner.invoke(main, args, env=env, input=input)

    return invoke


@pytest.fixture
def invoke_json(invoke_cli):
    def invoke(
        args: str | Sequence[str],
        *,
        expect_exit: int | None = 0,
        allow_stderr: bool = False,
        env: dict[str, str] | None = None,
        input: str | None = None,
    ) -> tuple[Result, dict[str, Any]]:
        result = invoke_cli(args, env=env, input=input)
        try:
            envelope = json.loads(result.stdout)
        except ValueError as exc:
            pytest.fail(
                f"Invalid JSON: {exc}; exit={result.exit_code}, stderr={result.stderr!r}"
            )
        assert (
            isinstance(envelope, dict)
            and {"data", "error", "metadata"} <= envelope.keys()
        )
        if expect_exit is not None:
            assert result.exit_code == expect_exit, (result.stdout, result.stderr)
        if expect_exit == 0 and not allow_stderr:
            assert result.stderr == ""
        return result, envelope

    return invoke


@pytest.fixture(scope="session", autouse=True)
def verify_server_version():
    """Refuse to run the matrix against a server other than the requested image."""
    expected = os.environ.get("WEAVIATE_VERSION")
    if expected:
        with ConfigManager().get_client() as target:
            assert target.get_meta()["version"] == expected


@pytest.fixture
def client() -> Iterator[weaviate.WeaviateClient]:
    with ConfigManager().get_client() as client:
        yield client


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
