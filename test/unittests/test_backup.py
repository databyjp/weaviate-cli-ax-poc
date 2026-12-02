import json
from types import SimpleNamespace
from unittest.mock import call

import pytest
from weaviate.backup.backup import BackupStatus

from test.unittests.conftest import parse_envelope
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.backup_manager import BackupManager


@pytest.fixture
def backup_manager(mock_client):
    mock_client.get_meta.return_value = {"version": "1.26.0"}
    return BackupManager(mock_client)


@pytest.mark.parametrize(
    "selector,names",
    [
        ("include", ["Missing"]),
        ("exclude", ["Missing"]),
        ("include", ["Books", "Missing"]),
    ],
)
def test_backup_checks_collections_before_submission(
    backup_manager, mock_client, selector, names
):
    mock_client.collections.exists.side_effect = lambda name: name != "Missing"
    with pytest.raises(CLIError) as exc:
        backup_manager.create_backup(backup_id="bk", backend="s3", **{selector: names})
    assert (exc.value.code, exc.value.exit_code) == ("COLLECTION_NOT_FOUND", 4)
    assert "Missing" in str(exc.value) and selector in str(exc.value)
    mock_client.backup.create.assert_not_called()


@pytest.mark.parametrize(
    "mode,action,extra,server_status,cli_status,phrase",
    [
        ("--json", "create", "", "STARTED", "submitted", None),
        ("--no-json", "create", "", "STARTED", "submitted", "Submitted backup create"),
        ("--no-json", "create", "", "SUCCESS", "success", "created successfully"),
        ("--json", "restore", "--yes", "STARTED", "submitted", None),
        (
            "--no-json",
            "restore",
            "--yes",
            "STARTED",
            "submitted",
            "Submitted backup restore",
        ),
        (
            "--no-json",
            "restore",
            "--yes",
            "SUCCESS",
            "success",
            "restored successfully",
        ),
    ],
)
def test_backup_job_defaults_and_submission(
    mock_target, invoke_cli, mode, action, extra, server_status, cli_status, phrase
):
    mock_target.client.get_meta.return_value = {"version": "1.26.0"}
    submit = getattr(mock_target.client.backup, action)
    submit.return_value = SimpleNamespace(status=BackupStatus(server_status))
    result = invoke_cli(f"{mode} backup {action} bk-2026 {extra}")
    assert result.exit_code == 0 and not result.stderr
    kwargs = submit.call_args.kwargs
    assert kwargs["backup_id"] == "bk-2026" and kwargs["backend"] == "s3"
    assert kwargs["wait_for_completion"] is False
    assert kwargs["include_collections"] is kwargs["exclude_collections"] is None
    if action == "create":
        assert kwargs["config"].CPUPercentage == 40
    if phrase:
        assert (
            phrase in result.stdout
            and "bk-2026" in result.stdout
            and server_status in result.stdout
        )
    else:
        data = parse_envelope(result)["data"]
        assert (data["backup_id"], data["status"], data["job_status"]) == (
            "bk-2026",
            cli_status,
            server_status,
        )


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
        ("create", None),
        ("restore", "exclude"),
    ],
)
def test_backup_passes_collection_filters(mock_target, invoke_json, action, selector):
    client = mock_target.client
    client.get_meta.return_value = {"version": "1.26.0"}
    submit = getattr(client.backup, action)
    submit.return_value = SimpleNamespace(status=BackupStatus.STARTED)
    args = ["backup", action, "bk", "--backend", "gcs"]
    if action == "restore":
        args.append("--yes")
    if selector:
        args.extend([f"--{selector}", "Articles, Books"])
    invoke_json(args)
    kwargs = submit.call_args.kwargs
    assert client.collections.exists.call_args_list == (
        [call("Articles"), call("Books")] if selector and action == "create" else []
    )
    assert kwargs["backend"] == "gcs" and not kwargs["wait_for_completion"]
    for key in ("include", "exclude"):
        assert kwargs[key + "_collections"] == (
            ["Articles", "Books"] if selector == key else None
        )


@pytest.mark.parametrize(
    "mode,restore", [("--json", False), ("--no-json", False), ("--json", True)]
)
def test_cancel_backup(mock_target, invoke_cli, mode, restore):
    cancel = mock_target.client.backup.cancel
    cancel.return_value = True
    result = invoke_cli(
        f"{mode} backup cancel bk --backend s3" + (" --restore" if restore else "")
    )
    assert result.exit_code == 0 and not result.stderr
    cancel.assert_called_once_with(
        backend="s3", backup_id="bk", **({"operation": "restore"} if restore else {})
    )
    if mode == "--json":
        data = parse_envelope(result)["data"]
        assert data["status"] == "success" and "bk" in data["message"]
        if restore:
            assert "Backup restore" in data["message"]
    else:
        assert "bk" in result.stdout and "cancelled successfully" in result.stdout


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize(
    "options, expected_method, other_method",
    [
        ("", "get_create_status", "get_restore_status"),
        ("--restore", "get_restore_status", "get_create_status"),
    ],
    ids=["create-status", "restore-status"],
)
def test_backup_get_routes_and_renders_status(
    mock_client, mock_target, invoke_cli, mode, options, expected_method, other_method
):
    backup = mock_client.backup
    lookup = getattr(backup, expected_method)
    lookup.return_value = SimpleNamespace(
        backup_id="my-backup",
        path="/snapshots/latest",
        status=BackupStatus.SUCCESS,
        error=None,
    )

    stdout = invoke_cli(f"{mode} backup get my-backup {options}").stdout

    lookup.assert_called_once_with(backup_id="my-backup", backend="s3")
    getattr(backup, other_method).assert_not_called()
    if mode == "--json":
        assert json.loads(stdout)["data"] == {
            "backup_id": "my-backup",
            "path": "/snapshots/latest",
            "status": "SUCCESS",
        }
    else:
        assert (
            "my-backup" in stdout
            and "/snapshots/latest" in stdout
            and "SUCCESS" in stdout
        )


@pytest.mark.parametrize("restore", [False, True])
def test_get_backup_requires_id(backup_manager: BackupManager, restore: bool) -> None:
    with pytest.raises(CLIError) as exc_info:
        backup_manager.get_backup(backend="s3", backup_id=None, restore=restore)
    assert exc_info.value.code == "MISSING_BACKUP_ID"
    assert exc_info.value.exit_code == ExitCode.USAGE


def test_cancel_backup_returns_false_raises(
    backup_manager: BackupManager, mock_client
) -> None:
    """
    cancel_backup when client.backup.cancel() returns False raises an exception with current status.
    """
    mock_client.backup.cancel.return_value = False
    mock_status = SimpleNamespace(status="STARTED")
    mock_client.backup.get_create_status.return_value = mock_status

    with pytest.raises(CLIError) as exc_info:
        backup_manager.cancel_backup(
            backend="s3",
            backup_id="my-backup",
        )

    assert "my-backup" in str(exc_info.value)
    mock_client.backup.get_create_status.assert_called_once_with(
        backend="s3", backup_id="my-backup"
    )
    assert "STARTED" in str(exc_info.value)
    assert "could not be cancelled" in str(exc_info.value)
    assert exc_info.value.code == "BACKUP_CANCEL_FAILED"
    assert exc_info.value.exit_code == ExitCode.RUNTIME


def test_list_backups_json_and_text(mock_target, invoke_cli) -> None:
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

    stdout = invoke_cli("--json backup list --backend azure --sort-asc").stdout
    out = json.loads(stdout)["data"]
    assert out["backend"] == "azure"
    assert out["total"] == 1
    assert out["backups"][0]["backup_id"] == "bk-1"
    assert out["backups"][0]["status"] == "SUCCESS"
    assert out["backups"][0]["size_gb"] == 0.125
    mock_client.backup.list_backups.assert_called_once()

    stdout = invoke_cli("--no-json backup list --backend azure").stdout
    text = stdout
    assert "bk-1" in text
    assert "Total: 1 backup(s)" in text


def test_create_backup_compression_location_and_rbac(
    backup_manager: BackupManager, mock_client
) -> None:
    from weaviate.backup.backup import BackupCompressionLevel, BackupStorage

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


def test_backup_location_validation(backup_manager: BackupManager) -> None:
    with pytest.raises(CLIError) as exc_fs:
        backup_manager.create_backup(
            backup_id="bk-1", backend="filesystem", bucket="bad", path="/tmp"
        )
    assert exc_fs.value.code == "INVALID_BACKUP_LOCATION"
    assert exc_fs.value.exit_code == ExitCode.USAGE

    with pytest.raises(CLIError) as exc_s3:
        backup_manager.create_backup(
            backup_id="bk-1", backend="s3", bucket="only-bucket"
        )
    assert exc_s3.value.code == "INVALID_BACKUP_LOCATION"
