import json
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any, Protocol, TypedDict, Unpack
from unittest.mock import MagicMock, Mock, patch

import httpx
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


class InvokeCli(Protocol):
    """Run the root command in-process and capture its output streams."""

    def __call__(
        self,
        args: str | Sequence[str],
        *,
        env: dict[str, str] | None = None,
        input: str | None = None,
    ) -> Result: ...


class _InvokeOptions(TypedDict, total=False):
    env: dict[str, str] | None
    input: str | None


class InvokeJson(Protocol):
    """Run the root command and return its result and a validated JSON envelope."""

    def __call__(
        self,
        args: str | Sequence[str],
        *,
        expect_exit: int | None = 0,
        allow_stderr: bool = False,
        **kwargs: Unpack[_InvokeOptions],
    ) -> tuple[Result, dict[str, Any]]: ...


@pytest.fixture
def invoke_cli(cli_runner: CliRunner) -> InvokeCli:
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
def invoke_json(invoke_cli: InvokeCli) -> InvokeJson:
    """Forwards `env` and `input` to `invoke_cli`. Asserts the exit code unless
    `expect_exit` is None, and asserts empty stderr on expected success unless
    `allow_stderr` is set.
    """

    def invoke(
        args: str | Sequence[str],
        *,
        expect_exit: int | None = 0,
        allow_stderr: bool = False,
        **kwargs: Unpack[_InvokeOptions],
    ) -> tuple[Result, dict[str, Any]]:
        result = invoke_cli(args, **kwargs)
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
        config.source = "env"
        config.get_client.return_value = mock_client
        yield SimpleNamespace(config=config, client=mock_client, factory=factory)


@pytest.fixture
def isolated_env(tmp_path):
    def isolate(**extra):
        return patch.dict("os.environ", {"HOME": str(tmp_path), **extra}, clear=True)

    return isolate


# Deprecated: migrate callers to mock_target + invoke_cli/invoke_json; removed in Phase 4.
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


# Deprecated: migrate callers to mock_target + invoke_cli/invoke_json; removed in Phase 4.
def _mock_config_with_client(client: MagicMock) -> MagicMock:
    cfg = MagicMock()
    cfg.target_description = "https://demo.weaviate.cloud"
    cfg.source = "env"
    cfg.get_client.return_value = client
    return cfg


@pytest.fixture
def reads(mock_target):
    # Only read methods exist. Accidentally taking a write path fails the invocation.
    schema = SimpleNamespace(
        properties=[],
        references=[],
        vector_config={},
        vectorizer=None,
        replication_config=SimpleNamespace(factor=1),
        multi_tenancy_config=SimpleNamespace(
            enabled=False, auto_tenant_creation=False, auto_tenant_activation=False
        ),
    )
    config_get = Mock(return_value=schema)
    collections = SimpleNamespace(
        exists=Mock(return_value=True),
        get=Mock(return_value=SimpleNamespace(config=SimpleNamespace(get=config_get))),
    )
    client = SimpleNamespace(
        collections=collections,
        get_meta=Mock(return_value={"version": "1.38.1", "modules": {}}),
        close=Mock(),
        alias=SimpleNamespace(get=Mock()),
        _connection=SimpleNamespace(
            get=Mock(return_value=httpx.Response(200, json={"class": "Books"}))
        ),
    )
    mock_target.config.rest_base_url = "https://review.example:8443"
    mock_target.config.get_client.return_value = client
    yield SimpleNamespace(client=client, schema=schema, config_get=config_get)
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
        assert data["target"] == "https://review.example:8443"
        return data

    return preview
