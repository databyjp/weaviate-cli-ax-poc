from types import SimpleNamespace
from unittest.mock import call

import pytest
from weaviate.backup.backup import BackupCompressionLevel, BackupStatus, BackupStorage

from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.backup_manager import BackupManager


@pytest.fixture
def backup_manager(mock_client):
    return BackupManager(mock_client)


def test_backup_rejects_unknown_exclusion_before_submission(
    backup_manager, mock_client
):
    mock_client.collections.exists.side_effect = lambda name: name != "Missing"
    with pytest.raises(CLIError) as exc:
        backup_manager.create_backup(
            backup_id="bk", backend="s3", exclude=["Books", "Missing"]
        )
    assert (exc.value.code, exc.value.exit_code) == ("COLLECTION_NOT_FOUND", 4)
    assert "Missing" in str(exc.value)
    mock_client.backup.create.assert_not_called()


@pytest.mark.parametrize("pattern", ["Books*", "Book?"])
def test_backup_create_rejects_wildcard_includes_before_connecting(
    mock_target, invoke_json, pattern
):
    invoke_json(["backup", "create", "bk", "--include", pattern], expect_exit=2)
    mock_target.factory.assert_not_called()


@pytest.mark.parametrize(
    "action,extra,server_status,cli_status",
    [
        ("create", "", "STARTED", "submitted"),
        ("create", "", "SUCCESS", "success"),
        ("restore", "--yes", "STARTED", "submitted"),
        ("restore", "--yes", "SUCCESS", "success"),
    ],
)
def test_backup_job_defaults_and_submission(
    mock_target, invoke_cli, invoke_json, action, extra, server_status, cli_status
):
    submit = getattr(mock_target.client.backup, action)
    submit.return_value = SimpleNamespace(status=BackupStatus(server_status))
    _, payload = invoke_json(f"backup {action} bk-2026 {extra}")
    kwargs = submit.call_args.kwargs
    assert kwargs["backup_id"] == "bk-2026" and kwargs["backend"] == "s3"
    assert kwargs["wait_for_completion"] is False
    assert kwargs["include_collections"] is kwargs["exclude_collections"] is None
    if action == "create":
        assert kwargs["config"].CPUPercentage == 40
    data = payload["data"]
    assert (data["backup_id"], data["status"], data["job_status"]) == (
        "bk-2026",
        cli_status,
        server_status,
    )
    if action == "create" and server_status == "STARTED":
        text = invoke_cli("--no-json backup create bk-2026")
        assert text.exit_code == 0 and not text.stderr
        assert "bk-2026" in text.stdout and "STARTED" in text.stdout


@pytest.mark.parametrize(
    "action,status",
    [("create", "FAILED"), ("create", "CANCELED"), ("restore", "FAILED")],
)
def test_unsuccessful_backup_submission(backup_manager, mock_client, action, status):
    getattr(mock_client.backup, action).return_value = SimpleNamespace(
        backup_id="bk", status=SimpleNamespace(value=status)
    )
    with pytest.raises(CLIError) as exc:
        getattr(backup_manager, f"{action}_backup")(backup_id="bk", backend="s3")
    assert exc.value.code == "BACKUP_JOB_UNSUCCESSFUL"
    assert status in str(exc.value) and "bk" in str(exc.value)


@pytest.mark.parametrize(
    "action,selector",
    [
        ("create", "include"),
        ("create", "exclude"),
        ("restore", "exclude"),
    ],
)
def test_backup_passes_collection_filters(mock_target, invoke_json, action, selector):
    client = mock_target.client
    submit = getattr(client.backup, action)
    submit.return_value = SimpleNamespace(status=BackupStatus.STARTED)
    args = ["backup", action, "bk", "--backend", "gcs"]
    if action == "restore":
        args.append("--yes")
    args.extend([f"--{selector}", "Articles, Books"])
    invoke_json(args)
    kwargs = submit.call_args.kwargs
    assert client.collections.exists.call_args_list == (
        [call("Articles"), call("Books")]
        if selector == "exclude" and action == "create"
        else []
    )
    assert kwargs["backend"] == "gcs" and not kwargs["wait_for_completion"]
    for key in ("include", "exclude"):
        assert kwargs[key + "_collections"] == (
            ["Articles", "Books"] if selector == key else None
        )


@pytest.mark.parametrize("restore", [False, True])
def test_cancel_backup(mock_target, invoke_cli, invoke_json, restore):
    cancel = mock_target.client.backup.cancel
    cancel.return_value = True
    cmd = "backup cancel bk --backend s3" + (" --restore" if restore else "")
    _, payload = invoke_json(cmd)
    cancel.assert_called_once_with(
        backend="s3", backup_id="bk", **({"operation": "restore"} if restore else {})
    )
    data = payload["data"]
    assert data["status"] == "success" and "bk" in data["message"]
    if not restore:
        text = invoke_cli(f"--no-json {cmd}")
        assert text.exit_code == 0 and not text.stderr and "bk" in text.stdout


@pytest.mark.parametrize(
    "options, expected_method, other_method",
    [
        ("", "get_create_status", "get_restore_status"),
        ("--restore", "get_restore_status", "get_create_status"),
    ],
    ids=["create-status", "restore-status"],
)
def test_backup_get_routes_and_renders_status(
    mock_target, invoke_cli, invoke_json, options, expected_method, other_method
):
    backup = mock_target.client.backup
    lookup = getattr(backup, expected_method)
    lookup.return_value = SimpleNamespace(
        backup_id="my-backup",
        path="/snapshots/latest",
        status=BackupStatus.SUCCESS,
        error=None,
    )

    _, payload = invoke_json(f"backup get my-backup {options}")
    lookup.assert_called_once_with(backup_id="my-backup", backend="s3")
    getattr(backup, other_method).assert_not_called()
    assert payload["data"] == {
        "backup_id": "my-backup",
        "path": "/snapshots/latest",
        "status": "SUCCESS",
    }
    if not options:
        text = invoke_cli("--no-json backup get my-backup")
        assert text.exit_code == 0 and not text.stderr
        assert all(
            token in text.stdout
            for token in ("my-backup", "/snapshots/latest", "SUCCESS")
        )


def test_cancel_backup_returns_false_raises(
    backup_manager: BackupManager, mock_client
) -> None:
    """cancel_backup raises with current status when client.backup.cancel() returns False."""
    mock_client.backup.cancel.return_value = False
    mock_client.backup.get_create_status.return_value = SimpleNamespace(
        status="STARTED"
    )

    with pytest.raises(CLIError) as exc_info:
        backup_manager.cancel_backup(backend="s3", backup_id="my-backup")

    assert "my-backup" in str(exc_info.value)
    mock_client.backup.get_create_status.assert_called_once_with(
        backend="s3", backup_id="my-backup"
    )
    assert "STARTED" in str(exc_info.value)
    assert exc_info.value.code == "BACKUP_CANCEL_FAILED"
    assert exc_info.value.exit_code == ExitCode.RUNTIME


def test_list_backups_json_and_text(mock_target, invoke_cli, invoke_json) -> None:
    mock_client = mock_target.client
    mock_client.backup.list_backups.return_value = [
        SimpleNamespace(
            backup_id="bk-1",
            status=BackupStatus.SUCCESS,
            collections=["Articles"],
            started_at="2026-11-27T10:00:00Z",
            completed_at="2026-11-27T10:01:00Z",
            size=0.125,
            incremental_base_backup_id=None,
        )
    ]

    _, payload = invoke_json("backup list --backend azure --sort-asc")
    out = payload["data"]
    assert out["backend"] == "azure"
    assert out["total"] == 1
    assert out["backups"][0]["backup_id"] == "bk-1"
    assert out["backups"][0]["status"] == "SUCCESS"
    assert out["backups"][0]["size_gb"] == 0.125
    mock_client.backup.list_backups.assert_called_once_with(
        backend=BackupStorage.AZURE, sort_by_starting_time_asc=True
    )

    text = invoke_cli("--no-json backup list --backend azure")
    assert text.exit_code == 0 and not text.stderr
    assert "bk-1" in text.stdout


def test_create_backup_compression_location_and_rbac(
    backup_manager: BackupManager, mock_client
) -> None:
    backup_manager.create_backup(
        backup_id="bk-full",
        backend="azure",
        compression_level="zstd-default",
        bucket="my-container",
        path="prod/2026",
        include_roles=["Admin", "Reader"],
        include_users=["alice", "bob"],
    )

    kwargs = mock_client.backup.create.call_args.kwargs
    assert kwargs["backend"] == BackupStorage.AZURE
    assert kwargs["config"].CompressionLevel == BackupCompressionLevel.ZSTD_DEFAULT
    assert kwargs["backup_location"].bucket == "my-container"
    assert kwargs["backup_location"].path == "prod/2026"
    assert kwargs["include_roles"] == ["Admin", "Reader"]
    assert kwargs["include_users"] == ["alice", "bob"]


def test_restore_backup_rbac_cpu_and_location(
    backup_manager: BackupManager, mock_client
) -> None:
    backup_manager.restore_backup(
        backup_id="bk-full",
        backend="filesystem",
        roles_restore="all",
        users_restore="none",
        cpu_for_restore=75,
        path="/var/backups",
    )
    kwargs = mock_client.backup.restore.call_args.kwargs
    assert kwargs["roles_restore"] == "all"
    assert kwargs["users_restore"] == "noRestore"
    assert kwargs["config"].CPUPercentage == 75
    assert kwargs["backup_location"].path == "/var/backups"


@pytest.mark.parametrize(
    "backend,bucket,path",
    [
        ("filesystem", "bad", "/tmp"),
        ("s3", "only-bucket", None),
    ],
)
def test_backup_location_validation(
    backup_manager: BackupManager,
    backend: str,
    bucket: str | None,
    path: str | None,
) -> None:
    with pytest.raises(CLIError) as exc:
        backup_manager.create_backup(
            backup_id="bk-1", backend=backend, bucket=bucket, path=path
        )
    assert (exc.value.code, exc.value.exit_code) == (
        "INVALID_BACKUP_LOCATION",
        ExitCode.USAGE,
    )
