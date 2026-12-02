import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner, Result


@pytest.fixture
def cli_runner() -> CliRunner:
    return CliRunner(mix_stderr=False)


@pytest.fixture
def mock_client():
    return MagicMock()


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
def mock_target(mock_client):
    with patch("weaviate_cli.main.ConfigManager") as factory:
        config = factory.return_value
        config.target_description = "https://demo.weaviate.cloud"
        config.source = "env"
        config.get_client.return_value = mock_client
        yield SimpleNamespace(config=config, client=mock_client, factory=factory)


@pytest.fixture
def isolated_env(tmp_path):
    def isolate(**extra):
        return patch.dict("os.environ", {"HOME": str(tmp_path), **extra}, clear=True)

    return isolate


@pytest.fixture
def cli_stdout(cli_runner):
    """Invoke the real command with a mocked SDK client and return successful stdout."""
    from weaviate_cli.main import main

    def invoke(client, args: str) -> str:
        with patch("weaviate_cli.main.ConfigManager") as config:
            config.return_value.get_client.return_value = client
            result = cli_runner.invoke(main, args)
        assert result.exit_code == 0, (result.stdout, result.stderr, result.exception)
        assert result.stderr == ""
        return result.stdout

    return invoke


def _mock_config_with_client(client: MagicMock) -> MagicMock:
    cfg = MagicMock()
    cfg.target_description = "https://demo.weaviate.cloud"
    cfg.source = "env"
    cfg.get_client.return_value = client
    return cfg
