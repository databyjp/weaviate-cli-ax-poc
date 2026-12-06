import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from weaviate.backup.backup import BackupStatus, BackupStatusReturn

from weaviate_cli.errors import CLIError
from weaviate_cli.managers import job_wait


def _async_client(close_error=None) -> MagicMock:
    client = MagicMock(connect=AsyncMock(), close=AsyncMock(side_effect=close_error))
    client._connection.server_version = "1.41.0"
    return client


@pytest.mark.parametrize(
    "group,action,option",
    [
        ("backup", "create", "--wait"),
        ("backup", "restore", "--wait"),
        ("export", "create", "--wait"),
        ("backup", "get", "--wait-seconds 0"),
        ("export", "get", "--wait-seconds -3"),
    ],
)
def test_invalid_job_options_do_not_connect(
    mock_target, invoke_json, group, action, option
):
    result, payload = invoke_json(
        ["--json", group, action, "job", *option.split()], expect_exit=2
    )
    assert result.stderr == ""
    assert payload["error"]
    mock_target.config.get_client.assert_not_called()
    mock_target.config.get_async_client.assert_not_called()


@pytest.mark.parametrize("restore,server", [(False, "1.41.0"), (True, "1.42.0")])
def test_wait_for_existing_backup_at_selected_location(
    mock_target, invoke_json, restore, server
):
    client = _async_client()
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
    mock_target.config.get_async_client.return_value = client
    with patch("asyncio.sleep", new_callable=AsyncMock):
        _, payload = invoke_json(args)
    assert "warnings" not in payload["metadata"]
    assert payload["data"]["status"] == "SUCCESS"
    assert lookup.await_count == 2
    for call in lookup.await_args_list:
        assert call.kwargs["backup_id"] == "job"
        assert call.kwargs["backend"] == "filesystem"
        assert call.kwargs["backup_location"].path == "base"
    client.close.assert_awaited_once()
    client.backup.create.assert_not_called()
    client.backup.restore.assert_not_called()


def test_wait_for_job_rejects_unsupported_server_before_polling():
    client = _async_client()
    client._connection.server_version = "1.40.7"
    read_status = AsyncMock(return_value={"status": "SUCCESS"})

    with pytest.raises(CLIError) as error:
        asyncio.run(
            job_wait.wait_for_job(
                client,
                read_status,
                job={"operation": "backup create", "id": "job", "backend": "s3"},
                seconds=1,
                on_warning=pytest.fail,
            )
        )

    assert (error.value.code, error.value.exit_code) == (
        "UNSUPPORTED_SERVER_VERSION",
        2,
    )
    read_status.assert_not_called()
    client.connect.assert_awaited_once_with()
    client.close.assert_awaited_once_with()


@pytest.mark.parametrize(
    "state,exit_code,close_error",
    [
        ("SUCCESS", 0, None),
        ("FAILED", 1, None),
        ("CANCELED", 1, None),
        ("FAILED", 1, RuntimeError("cleanup failed")),
    ],
)
def test_export_wait_reports_observed_terminal_state(
    mock_target, invoke_json, state, exit_code, close_error
):
    client = _async_client(close_error=close_error)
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
    mock_target.config.get_async_client.return_value = client
    result, payload = invoke_json(
        "--json export get job --backend s3 --wait-seconds 2", expect_exit=exit_code
    )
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
        await asyncio.Event().wait()

    monkeypatch.setattr(job_wait, "_CLOSE_TIMEOUT_SECONDS", 0)
    client = _async_client(close_error=slow_close)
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


def test_deadline_interrupts_stalled_read_and_preserves_last_status(
    monkeypatch, mock_target, invoke_json
):
    client = _async_client()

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
    mock_target.config.get_async_client.return_value = client
    with patch("asyncio.sleep", new_callable=AsyncMock):
        _, payload = invoke_json(
            "--json backup get job --wait-seconds 60", expect_exit=1
        )
    error = payload["error"]
    assert error["code"] == "WAIT_TIMEOUT"
    assert error["details"]["id"] == "job"
    assert error["details"]["backend"] == "s3"
    assert error["details"]["last_status"] == "TRANSFERRING"
    client.backup.create.assert_not_called()
    client.backup.cancel.assert_not_called()
    client.close.assert_awaited_once()
