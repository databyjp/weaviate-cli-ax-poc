from types import SimpleNamespace

import pytest

from test.unittests.conftest import parse_envelope
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.export_manager import ExportManager


@pytest.fixture
def export_manager(mock_client):
    return ExportManager(mock_client)


@pytest.fixture
def export_api(mock_target):
    api = mock_target.client.export
    fields = dict(
        export_id="my-export",
        backend="filesystem",
        path="/exports/my-export",
        started_at=None,
        error=None,
        shard_status=None,
        took_in_ms=1234,
    )
    api.create.return_value = SimpleNamespace(
        **fields,
        status=SimpleNamespace(value="STARTED"),
        collections=["Movies", "Books"],
    )
    api.get_status.return_value = SimpleNamespace(
        **fields, status=SimpleNamespace(value="SUCCESS"), collections=["Movies"]
    )
    api.cancel.return_value = True
    return api


@pytest.mark.parametrize(
    "method,kwargs,code",
    [
        ("create_export", {"include": []}, "INVALID_INPUT"),
        (
            "create_export",
            {"include": ["Movies"], "exclude": ["Books"]},
            "CONFLICTING_OPTIONS",
        ),
        ("create_export", {"file_format": "csv"}, "INVALID_FILE_FORMAT"),
        *(
            (op, {"backend": "bogus"}, "INVALID_BACKEND")
            for op in ("create_export", "get_export_status", "cancel_export")
        ),
    ],
)
def test_invalid_export_options(export_manager, mock_client, method, kwargs, code):
    with pytest.raises(CLIError) as exc:
        getattr(export_manager, method)(export_id="test", **kwargs)
    assert (exc.value.code, exc.value.exit_code) == (code, 2)
    assert not mock_client.export.method_calls


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_create_export_output(export_api, invoke_cli, mode):
    result = invoke_cli(
        f"{mode} export create my-export --backend filesystem --file-format parquet"
    )
    assert result.exit_code == 0 and not result.stderr
    if mode == "--json":
        data = parse_envelope(result)["data"]
        assert (data["export_id"], data["status"], data["collections"]) == (
            "my-export",
            "STARTED",
            ["Movies", "Books"],
        )
        assert "export_status" not in data
    else:
        assert "my-export" in result.stdout and "filesystem: STARTED" in result.stdout


@pytest.mark.parametrize("selector", ["include", "exclude", None])
def test_export_forwards_filters_without_waiting(export_api, invoke_json, selector):
    args = ["export", "create", "my-export", "--backend", "s3"]
    if selector:
        args.extend([f"--{selector}", "Movies, Books"])
    invoke_json(args)
    kwargs = export_api.create.call_args.kwargs
    assert kwargs["export_id"] == "my-export" and kwargs["wait_for_completion"] is False
    for key in ("include", "exclude"):
        assert kwargs[key + "_collections"] == (
            ["Movies", "Books"] if selector == key else None
        )


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_export_status_output(export_api, invoke_cli, mode):
    result = invoke_cli(f"{mode} export get my-export --backend filesystem")
    assert result.exit_code == 0 and not result.stderr
    if mode == "--json":
        data = parse_envelope(result)["data"]
        assert (data["export_id"], data["status"], data["took_in_ms"]) == (
            "my-export",
            "SUCCESS",
            1234,
        )
    else:
        assert all(token in result.stdout for token in ("my-export", "SUCCESS", "1234"))


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_cancel_export_output(export_api, invoke_cli, mode):
    result = invoke_cli(f"{mode} export cancel my-export --backend filesystem")
    export_api.get_status.assert_not_called()
    assert result.exit_code == 0 and not result.stderr
    if mode == "--json":
        data = parse_envelope(result)["data"]
        assert data["status"] == "success" and "my-export" in data["message"]
    else:
        assert "my-export" in result.stdout and "canceled successfully" in result.stdout


def test_export_nested_shard_progress(export_api, invoke_json):
    export_api.get_status.return_value.shard_status = {
        "Movies": {
            "shard1": SimpleNamespace(
                status=SimpleNamespace(value="SUCCESS"),
                objects_exported=500,
                error=None,
                skip_reason=None,
            )
        }
    }
    _, payload = invoke_json("export get my-export --backend filesystem")
    shard = payload["data"]["shard_status"]["Movies"]["shard1"]
    assert (shard["status"], shard["objects_exported"]) == ("SUCCESS", 500)


def test_failed_export_status(export_api, invoke_json):
    status = export_api.get_status.return_value
    status.status.value = "FAILED"
    status.error = "Something went wrong"
    _, payload = invoke_json("export get my-export --backend filesystem")
    assert (payload["data"]["status"], payload["data"]["error"]) == (
        "FAILED",
        "Something went wrong",
    )


@pytest.mark.parametrize(
    "method", ["create_export", "get_export_status", "cancel_export"]
)
def test_missing_export_id(export_manager, method):
    with pytest.raises(CLIError) as exc:
        getattr(export_manager, method)(export_id=None)
    assert exc.value.code == "MISSING_EXPORT_ID"
    assert exc.value.exit_code == ExitCode.USAGE


def test_create_export_without_server_result(export_manager, export_api):
    export_api.create.return_value = None
    with pytest.raises(CLIError) as exc:
        export_manager.create_export(export_id="my-export")
    assert exc.value.code == "EXPORT_FAILED"
    assert exc.value.exit_code == ExitCode.RUNTIME


def test_create_export_reports_immediately_failed_submission(
    export_manager: ExportManager, export_api
) -> None:
    export_api.create.return_value.status = SimpleNamespace(value="FAILED")

    with pytest.raises(CLIError) as exc_info:
        export_manager.create_export(
            export_id="my-export",
            backend="filesystem",
            file_format="parquet",
        )

    assert exc_info.value.code == "EXPORT_FAILED"
    assert exc_info.value.exit_code == ExitCode.RUNTIME
    assert "FAILED" in str(exc_info.value)
    assert "my-export" in str(exc_info.value)


@pytest.mark.parametrize("lookup_fails", [False, True])
def test_cancel_export_failure_raises(export_manager, export_api, lookup_fails):
    export_api.cancel.return_value = False
    if lookup_fails:
        export_api.get_status.side_effect = RuntimeError("unavailable")

    with pytest.raises(CLIError) as exc_info:
        export_manager.cancel_export(
            export_id="my-export",
            backend="filesystem",
        )

    assert "my-export" in str(exc_info.value)
    export_api.get_status.assert_called_once_with(
        export_id="my-export", backend="filesystem"
    )
    assert ("Current status: SUCCESS" in str(exc_info.value)) is not lookup_fails
    assert "could not be canceled" in str(exc_info.value)
    assert exc_info.value.code == "EXPORT_CANCEL_FAILED"
    assert exc_info.value.exit_code == ExitCode.RUNTIME
