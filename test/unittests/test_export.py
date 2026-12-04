from types import SimpleNamespace

import pytest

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
    "kwargs,code",
    [
        ({"include": []}, "INVALID_INPUT"),
        ({"include": ["Movies"], "exclude": ["Books"]}, "CONFLICTING_OPTIONS"),
    ],
)
def test_invalid_export_options(export_manager, mock_client, kwargs, code):
    with pytest.raises(CLIError) as exc:
        export_manager.create_export(export_id="test", **kwargs)
    assert (exc.value.code, exc.value.exit_code) == (code, 2)
    assert not mock_client.export.method_calls


@pytest.mark.parametrize("selector", ["include", "exclude", None])
def test_create_export_forwards_filters_and_renders_output(
    export_api, invoke_cli, invoke_json, selector
):
    args = ["export", "create", "my-export", "--backend", "s3"]
    if selector:
        args.extend([f"--{selector}", "Movies, Books"])
    _, payload = invoke_json(args)
    kwargs = export_api.create.call_args.kwargs
    assert kwargs["export_id"] == "my-export" and kwargs["wait_for_completion"] is False
    for key in ("include", "exclude"):
        assert kwargs[key + "_collections"] == (
            ["Movies", "Books"] if selector == key else None
        )
    data = payload["data"]
    assert (data["export_id"], data["status"], data["collections"]) == (
        "my-export",
        "STARTED",
        ["Movies", "Books"],
    )
    assert "export_status" not in data
    if selector is None:
        text = invoke_cli(["--no-json", *args])
        assert text.exit_code == 0 and not text.stderr
        assert "my-export" in text.stdout and "STARTED" in text.stdout


def test_export_status_json_and_text(export_api, invoke_cli, invoke_json):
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
    data = payload["data"]
    assert (data["export_id"], data["status"], data["took_in_ms"]) == (
        "my-export",
        "SUCCESS",
        1234,
    )
    shard = data["shard_status"]["Movies"]["shard1"]
    assert (shard["status"], shard["objects_exported"]) == ("SUCCESS", 500)

    text = invoke_cli("--no-json export get my-export --backend filesystem")
    assert text.exit_code == 0 and not text.stderr
    assert all(
        token in text.stdout for token in ("my-export", "SUCCESS", "1234", "shard1")
    )


def test_failed_export_status(export_api, invoke_json):
    status = export_api.get_status.return_value
    status.status.value = "FAILED"
    status.error = "Something went wrong"
    _, payload = invoke_json("export get my-export --backend filesystem")
    assert (payload["data"]["status"], payload["data"]["error"]) == (
        "FAILED",
        "Something went wrong",
    )


def test_cancel_export_output(export_api, invoke_cli, invoke_json):
    _, payload = invoke_json("export cancel my-export --backend filesystem")
    export_api.get_status.assert_not_called()
    data = payload["data"]
    assert data["status"] == "success" and "my-export" in data["message"]

    text = invoke_cli("--no-json export cancel my-export --backend filesystem")
    assert text.exit_code == 0 and not text.stderr
    assert "my-export" in text.stdout


@pytest.mark.parametrize(
    "server_result,expected_token",
    [
        (None, "my-export"),
        (SimpleNamespace(status=SimpleNamespace(value="FAILED")), "FAILED"),
    ],
    ids=["none-result", "failed-status"],
)
def test_create_export_failure_results(
    export_manager: ExportManager, export_api, server_result, expected_token
) -> None:
    export_api.create.return_value = server_result
    with pytest.raises(CLIError) as exc_info:
        export_manager.create_export(export_id="my-export")
    assert (exc_info.value.code, exc_info.value.exit_code) == (
        "EXPORT_FAILED",
        ExitCode.RUNTIME,
    )
    assert "my-export" in str(exc_info.value) and expected_token in str(exc_info.value)


@pytest.mark.parametrize("lookup_fails", [False, True])
def test_cancel_export_failure_raises(export_manager, export_api, lookup_fails):
    export_api.cancel.return_value = False
    if lookup_fails:
        export_api.get_status.side_effect = RuntimeError("unavailable")

    with pytest.raises(CLIError) as exc_info:
        export_manager.cancel_export(export_id="my-export", backend="filesystem")

    assert "my-export" in str(exc_info.value)
    export_api.get_status.assert_called_once_with(
        export_id="my-export", backend="filesystem"
    )
    assert ("SUCCESS" in str(exc_info.value)) is not lookup_fails
    assert (exc_info.value.code, exc_info.value.exit_code) == (
        "EXPORT_CANCEL_FAILED",
        ExitCode.RUNTIME,
    )
