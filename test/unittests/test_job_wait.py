import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner
from weaviate.backup.backup import BackupStatus, BackupStatusReturn

from weaviate_cli.errors import CLIError
from weaviate_cli.main import main
from weaviate_cli.managers import job_wait


@pytest.mark.parametrize(
    "group,action,option",
    [
        ("backup", "create", "--wait"),
        ("backup", "restore", "--wait"),
        ("export", "create", "--wait"),
        ("backup", "get", "--wait-seconds 0"),
        ("export", "get", "--wait-seconds -3"),
        ("export", "create", "--include ns1:Articles"),
        ("export", "create", "--exclude Books,ns1:Articles"),
    ],
)
def test_invalid_job_options_do_not_connect(cli_runner, group, action, option):
    with patch("weaviate_cli.main.ConfigManager") as factory:
        result = cli_runner.invoke(
            main, ["--json", group, action, "job", *option.split()]
        )
    assert result.stderr == ""
    assert json.loads(result.stdout)["error"]
    assert result.exit_code == 2
    factory.return_value.get_client.assert_not_called()
    factory.return_value.get_async_client.assert_not_called()


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("server", ["1.40.7", "1.42.0"])
def test_wait_for_existing_backup_at_selected_location(cli_runner, restore, server):
    client = MagicMock(connect=AsyncMock(), close=AsyncMock())
    client._connection.server_version = server
    lookup = AsyncMock(
        side_effect=[
            BackupStatusReturn(id="job", path="base", status=state)
            for state in (BackupStatus.STARTED, BackupStatus.SUCCESS)
        ]
    )
    method = "get_restore_status" if restore else "get_create_status"
    setattr(client.backup, method, lookup)
    args = [
        "--json",
        "backup",
        "get",
        "job",
        "--backend",
        "filesystem",
        "--path",
        "base",
        "--wait-seconds",
        "15",
    ]
    if restore:
        args.append("--restore")
    with (
        patch("weaviate_cli.main.ConfigManager") as factory,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        factory.return_value.get_async_client.return_value = client
        result = cli_runner.invoke(main, args)
    assert result.exit_code == 0, result.stdout
    payload = json.loads(result.stdout)
    if server == "1.42.0":
        [warning] = payload["metadata"]["warnings"]
        assert "newer weaviatectl" in warning
        assert result.stderr == f"Warning: {warning}\n"
    else:
        assert result.stderr == ""
    assert payload["data"]["status"] == "SUCCESS"
    assert lookup.await_count == 2
    for call in lookup.await_args_list:
        assert call.kwargs["backup_id"] == "job"
        assert call.kwargs["backend"] == "filesystem"
        assert call.kwargs["backup_location"].path == "base"
    client.close.assert_awaited_once()
    client.backup.create.assert_not_called()
    client.backup.restore.assert_not_called()


@pytest.mark.parametrize(
    "state,exit_code", [("SUCCESS", 0), ("FAILED", 1), ("CANCELED", 1)]
)
@pytest.mark.parametrize("close_error", [None, RuntimeError("cleanup failed")])
def test_export_wait_reports_observed_terminal_state(state, exit_code, close_error):
    client = MagicMock(connect=AsyncMock(), close=AsyncMock(side_effect=close_error))
    client.export.get_status = AsyncMock(
        return_value=SimpleNamespace(
            export_id="job",
            backend="s3",
            path="exports",
            status=SimpleNamespace(value=state),
            collections=[],
            started_at=None,
            error="remote failure" if state == "FAILED" else None,
            took_in_ms=None,
            shard_status=None,
        )
    )
    with patch("weaviate_cli.main.ConfigManager") as factory:
        factory.return_value.get_async_client.return_value = client
        result = CliRunner(mix_stderr=False).invoke(
            main,
            [
                "--json",
                "export",
                "get",
                "job",
                "--backend",
                "s3",
                "--wait-seconds",
                "2",
            ],
        )
    assert result.exit_code == exit_code, result.output
    payload = json.loads(result.stdout)
    warning = "Could not close the Weaviate client."
    assert payload["metadata"].get("warnings", []) == ([warning] if close_error else [])
    assert result.stderr == (f"Warning: {warning}\n" if close_error else "")
    if exit_code:
        assert payload["error"]["code"] == "JOB_UNSUCCESSFUL"
        assert payload["error"]["details"]["status"] == state
    else:
        assert payload["data"]["status"] == state
    client.export.create.assert_not_called()
    client.export.cancel.assert_not_called()
    client.close.assert_awaited_once()


@pytest.mark.parametrize("status", ["SUCCESS", "TRANSFERRING"])
def test_cleanup_deadline_preserves_poll_result(monkeypatch, status):
    async def slow_close():
        await asyncio.sleep(0.05)

    monkeypatch.setattr(job_wait, "_CLOSE_TIMEOUT_SECONDS", 0)
    client = MagicMock(connect=AsyncMock(), close=AsyncMock(side_effect=slow_close))
    warnings = []
    wait = job_wait.wait_for_job(
        client,
        AsyncMock(return_value={"status": status}),
        job={"operation": "backup create", "id": "job", "backend": "s3"},
        seconds=1 if status == "SUCCESS" else 0,
        on_warning=warnings.append,
    )
    if status == "SUCCESS":
        assert asyncio.run(wait) == {"status": "SUCCESS"}
    else:
        with pytest.raises(CLIError) as error:
            asyncio.run(wait)
        assert error.value.code == "WAIT_TIMEOUT"
        assert error.value.details is not None
        assert error.value.details["last_status"] == "TRANSFERRING"
    assert warnings == ["Could not close the Weaviate client."]
    client.close.assert_awaited_once()


@pytest.mark.parametrize("close_error", [None, RuntimeError("cleanup failed")])
def test_deadline_interrupts_stalled_read_and_preserves_last_status(
    monkeypatch, close_error
):
    client = MagicMock(connect=AsyncMock(), close=AsyncMock(side_effect=close_error))

    async def read(*args, **kwargs):
        if client.backup.get_create_status.await_count == 1:
            return BackupStatusReturn(
                id="job", path="base", status=BackupStatus.TRANSFERRING
            )
        loop = asyncio.get_running_loop()
        now = loop.time()
        monkeypatch.setattr(loop, "time", lambda: now + 61)
        loop.call_soon(lambda: None)
        # Only the overall deadline can interrupt this in-flight SDK read.
        await loop.create_future()

    client.backup.get_create_status = AsyncMock(side_effect=read)
    with (
        patch("weaviate_cli.main.ConfigManager") as factory,
        patch("asyncio.sleep", new_callable=AsyncMock),
    ):
        factory.return_value.get_async_client.return_value = client
        result = CliRunner(mix_stderr=False).invoke(
            main, ["--json", "backup", "get", "job", "--wait-seconds", "60"]
        )
    assert result.exit_code == 1, result.output
    payload = json.loads(result.stdout)
    if close_error:
        assert payload["metadata"]["warnings"] == [
            "Could not close the Weaviate client."
        ]
    error = payload["error"]
    assert error["code"] == "WAIT_TIMEOUT"
    assert error["details"]["id"] == "job"
    assert error["details"]["backend"] == "s3"
    assert error["details"]["last_status"] == "TRANSFERRING"
    client.backup.create.assert_not_called()
    client.backup.cancel.assert_not_called()
    client.close.assert_awaited_once()
