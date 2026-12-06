import json
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock, patch

import httpx
import pytest
from click.testing import CliRunner, Result


@pytest.fixture
def cli_runner() -> CliRunner:
    return CliRunner(mix_stderr=False)


@pytest.fixture
def mock_client():
    client = MagicMock()
    client._connection.server_version = "1.41.0"
    return client


def parse_envelope(result: Result) -> dict:
    try:
        envelope = json.loads(result.stdout)
    except ValueError as exc:
        pytest.fail(
            f"Invalid JSON: {exc}; exit={result.exit_code}, stderr={result.stderr!r}"
        )
    assert (
        isinstance(envelope, dict) and {"data", "error", "metadata"} <= envelope.keys()
    )
    return envelope


@pytest.fixture
def invoke_cli(cli_runner: CliRunner):
    from weaviate_cli.main import main

    def invoke(
        args: str | Sequence[str],
        *,
        env: dict[str, str] | None = None,
        input: str | None = None,
    ) -> Result:
        return cli_runner.invoke(main, args, env=env, input=input)

    return invoke


@pytest.fixture
def invoke_json(invoke_cli):
    """Forwards `env` and `input` to `invoke_cli`. Asserts the exit code unless
    `expect_exit` is None, and asserts empty stderr on expected success unless
    `allow_stderr` is set.
    """

    def invoke(
        args: str | Sequence[str],
        *,
        expect_exit: int | None = 0,
        allow_stderr: bool = False,
        env: dict[str, str] | None = None,
        input: str | None = None,
    ) -> tuple[Result, dict[str, Any]]:
        result = invoke_cli(args, env=env, input=input)
        envelope = parse_envelope(result)
        if expect_exit is not None:
            assert result.exit_code == expect_exit, (result.stdout, result.stderr)
        if expect_exit == 0 and not allow_stderr:
            assert result.stderr == ""
        return result, envelope

    return invoke


@pytest.fixture
def mock_target(mock_client):
    with patch("weaviate_cli.main.ConfigManager") as factory:
        config = factory.return_value
        config.target_description = "https://demo.weaviate.cloud"
        config.rest_base_url = "https://demo.weaviate.cloud"
        config.source = "env"
        config.get_client.return_value = mock_client
        yield SimpleNamespace(config=config, client=mock_client, factory=factory)


@pytest.fixture
def isolated_env(tmp_path):
    def isolate(**extra):
        return patch.dict("os.environ", {"HOME": str(tmp_path), **extra}, clear=True)

    return isolate


@pytest.fixture
def reads(mock_target):
    # Only read methods exist. Accidentally taking a write path fails the invocation.
    config_get = Mock()
    collections = SimpleNamespace(
        exists=Mock(return_value=True),
        get=Mock(return_value=SimpleNamespace(config=SimpleNamespace(get=config_get))),
    )
    client = SimpleNamespace(
        collections=collections,
        get_meta=Mock(return_value={"version": "1.41.0", "modules": {}}),
        close=Mock(),
        alias=SimpleNamespace(get=Mock()),
        _connection=SimpleNamespace(
            server_version="1.41.0",
            get=Mock(return_value=httpx.Response(200, json={"class": "Books"})),
        ),
    )
    mock_target.config.get_client.return_value = client
    yield SimpleNamespace(client=client, config_get=config_get)
    client.close.assert_called_once()


@pytest.fixture
def invoke_preview(invoke_json):
    def preview(*command, exit_code=0):
        result, envelope = invoke_json([*command, "--dry-run"], expect_exit=exit_code)
        assert result.stderr == ""
        if exit_code:
            return envelope["error"]
        data = envelope["data"]
        assert data["dry_run"] and data["cluster_checked"]
        assert data["target"] == "https://demo.weaviate.cloud"
        return data

    return preview
