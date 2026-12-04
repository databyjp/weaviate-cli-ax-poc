"""Unit tests for weaviate_cli.errors and weaviate_cli.runtime."""

import json

import click
import httpx
import pytest
from weaviate.exceptions import (
    AuthenticationFailedError,
    InsufficientPermissionsError,
    UnexpectedStatusCodeError,
    WeaviateConnectionError,
)

from weaviate_cli.errors import (
    CLIError,
    ExitCode,
    ValidationIssue,
    classify_exception,
)
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
    RuntimeContext,
    emit_error,
    emit_success,
    emit_warning,
)
from weaviate_cli.version import (
    compatibility_warning,
)
from weaviate_cli.version import (
    tested_server_versions as _tested_server_versions,
)


@pytest.mark.parametrize("leaf_json", [True, False])
def test_frame_resolves_output_mode_before_dispatch(cli_runner, leaf_json):
    @click.group(cls=AXGroup)
    @click.option("--json/--no-json", "json_output")
    @click.pass_context
    def group(ctx, json_output):
        ctx.obj = {"runtime": RuntimeContext(json_output, explicit_json=json_output)}

    @group.command()
    def leaf(app: CommandContext):
        assert app.explicit_json is leaf_json
        app.ok("json", text_renderer=lambda: click.echo("text"))

    root_flag, leaf_flag = (
        ("--no-json", "--json") if leaf_json else ("--json", "--no-json")
    )
    result = cli_runner.invoke(group, [root_flag, "leaf", leaf_flag])
    assert result.stderr == ""
    assert result.exit_code == 0, result.exception
    if leaf_json:
        assert json.loads(result.stdout)["data"] == "json"
    else:
        assert result.stdout == "text\n"


@pytest.mark.parametrize(
    ("exception", "code", "exit_code"),
    [
        (
            CLIError("ROLE_NOT_FOUND", "missing", exit_code=ExitCode.NOT_FOUND),
            "ROLE_NOT_FOUND",
            4,
        ),
        (WeaviateConnectionError("offline"), "CONNECTION_FAILED", 5),
    ],
)
def test_frame_classifies_uncaught_callback_errors(
    cli_runner, exception, code, exit_code
):
    @click.group(cls=AXGroup)
    def root():
        pass

    @root.group(cls=AXGroup)
    def resource():
        pass

    @resource.command()
    def lookup(app: CommandContext):
        raise exception

    result = cli_runner.invoke(root, ["resource", "lookup", "--json"])
    assert result.exit_code == exit_code
    assert result.stderr == ""
    envelope = json.loads(result.stdout)
    assert envelope["error"]["code"] == code
    assert envelope["metadata"] == {
        "command": "resource lookup",
        "exit_code": exit_code,
    }


def _http_error(status, message="server message", *, permission=False):
    response = httpx.Response(status, json={"error": [{"message": message}]})
    return (
        InsufficientPermissionsError(response)
        if permission
        else UnexpectedStatusCodeError("request", response)
    )


def _blocked_connection():
    exc = WeaviateConnectionError("offline")
    exc.__cause__ = PermissionError(1, "Operation not permitted")
    return exc


_CLOUD = "https://demo.c0.eu-central-1.aws.weaviate.cloud"


@pytest.mark.parametrize(
    "exception,target,code,exit_code,hints",
    [
        (
            AuthenticationFailedError("bad key"),
            None,
            "AUTH_FAILED",
            3,
            ("WEAVIATE_API_KEY",),
        ),
        (
            _http_error(403, "user update denied", permission=True),
            None,
            "FORBIDDEN",
            3,
            ("RBAC",),
        ),
        (
            _http_error(
                403,
                "the db user expiration feature needs a well-formed Weaviate license key on this node; set exactly one of LICENSE_KEY or LICENSE_KEY_FILE to a well-formed key and restart the node",
                permission=True,
            ),
            None,
            "FORBIDDEN",
            3,
            ("LICENSE_KEY",),
        ),
        (
            _http_error(403, "forbidden backup create", permission=True),
            _CLOUD,
            "FORBIDDEN",
            3,
            ("free-tier",),
        ),
        (
            WeaviateConnectionError("refused"),
            "localhost:8080",
            "CONNECTION_FAILED",
            5,
            ("WEAVIATE_URL", "localhost:8080"),
        ),
        (
            WeaviateConnectionError("dns failed"),
            _CLOUD,
            "CONNECTION_FAILED",
            5,
            (_CLOUD,),
        ),
        (
            _blocked_connection(),
            "localhost:8080",
            "CONNECTION_FAILED",
            5,
            ("Operation not permitted", "sandbox"),
        ),
        *(
            (_http_error(status), None, code, rc, ())
            for status, code, rc in [
                (401, "AUTH_FAILED", 3),
                (403, "FORBIDDEN", 3),
                (404, "NOT_FOUND", 4),
                (409, "CONFLICT", 4),
                (422, "SERVER_VALIDATION_ERROR", 2),
                (500, "SERVER_ERROR", 1),
                (501, "NOT_IMPLEMENTED", 1),
            ]
        ),
        (
            _http_error(
                422, "can't offload tenants, because offload-s3 module is not enabled"
            ),
            None,
            "MODULE_NOT_ENABLED",
            1,
            ("status",),
        ),
        (
            _http_error(429, "USAGE_LIMIT_EXCEEDED: max collections"),
            _CLOUD,
            "USAGE_LIMIT_EXCEEDED",
            1,
            ("1 collection",),
        ),
        (
            _http_error(429, "too many requests"),
            _CLOUD,
            "RATE_LIMITED",
            1,
            ("rate-limited",),
        ),
    ],
)
def test_classify_exception(exception, target, code, exit_code, hints):
    err = classify_exception(
        exception,
        target=target,
        config_source="default_localhost" if target == "localhost:8080" else "env",
    )
    assert (err.code, err.exit_code) == (code, exit_code)
    for token in hints:
        assert token in (err.hint or "")
    if code == "RATE_LIMITED":
        assert "1 collection" not in (err.hint or "")
    if code == "NOT_IMPLEMENTED":
        assert err.details == {"status_code": 501}


@pytest.mark.parametrize("failure", [None, "operation", "acquire"])
def test_sdk_client_close_warning_preserves_command_outcome(
    mock_target, invoke_json, failure
):
    client = mock_target.client
    client._connection.get.return_value.json.return_value = []
    client.close.side_effect = RuntimeError("private close details")
    if failure == "acquire":
        mock_target.config.get_client.side_effect = WeaviateConnectionError("offline")
    elif failure == "operation":
        client._connection.get.side_effect = WeaviateConnectionError("offline")
    result, payload = invoke_json(
        "role list", expect_exit=5 if failure else 0, allow_stderr=True
    )
    if failure:
        assert (
            payload["data"] is None and payload["error"]["code"] == "CONNECTION_FAILED"
        )
    if failure == "acquire":
        client.close.assert_not_called()
        assert not result.stderr and "warnings" not in payload["metadata"]
    else:
        client.close.assert_called_once_with()
        [warning] = payload["metadata"]["warnings"]
        assert "close" in warning and result.stderr == f"Warning: {warning}\n"
        assert "private close details" not in result.stdout + result.stderr


def test_emit_success_json_envelope_and_stderr_warnings(capsys):
    runtime = RuntimeContext(json_output=True)
    emit_warning(runtime, "deprecated option")
    emit_success(runtime, {"collection": "Articles"}, command="collection create")

    captured = capsys.readouterr()
    assert "Warning: deprecated option" in captured.err
    payload = json.loads(captured.out)
    assert payload["data"] == {"collection": "Articles"}
    assert payload["error"] is None
    assert payload["metadata"]["command"] == "collection create"
    assert payload["metadata"]["exit_code"] == 0
    assert payload["metadata"]["warnings"] == ["deprecated option"]


@pytest.mark.parametrize("json_output", [True, False])
def test_emit_error_keeps_diagnostics_on_selected_stream(capsys, json_output):
    runtime = RuntimeContext(json_output=json_output)
    err = CLIError(
        code="INVALID_COLLECTION_SPEC",
        message="Schema failed",
        exit_code=ExitCode.USAGE,
        issues=[
            ValidationIssue(
                path="properties[0].dataType",
                code="INVALID_TYPE",
                message="Expected list",
                hint='Use ["text"]',
            )
        ],
        hint="Run --template",
    )
    with pytest.raises(SystemExit) as exc_info:
        emit_error(runtime, err, command="collection create")

    assert exc_info.value.code == int(ExitCode.USAGE)
    captured = capsys.readouterr()
    if not json_output:
        assert captured.out == ""
        assert "INVALID_COLLECTION_SPEC" in captured.err
        assert "properties[0].dataType" in captured.err
        assert "Run --template" in captured.err
        return
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["data"] is None
    assert payload["error"]["code"] == "INVALID_COLLECTION_SPEC"
    assert payload["error"]["issues"][0]["path"] == "properties[0].dataType"
    assert payload["error"]["hint"] == "Run --template"
    assert payload["metadata"]["exit_code"] == 2


def _version_offset(pin: str, minor_delta: int, patch: int) -> str:
    major, minor, *_ = (int(part) for part in pin.split("."))
    return f"{major}.{minor + minor_delta}.{patch}"


@pytest.mark.parametrize(
    ("version", "expects_warning"),
    [
        (_version_offset(_tested_server_versions()[0], -1, 17), True),
        (_version_offset(_tested_server_versions()[0], 0, 0), False),
        (_version_offset(_tested_server_versions()[-1], 0, 99), False),
        (_version_offset(_tested_server_versions()[-1], 1, 0), True),
        (None, False),
        ("not-a-version", False),
    ],
)
def test_compatibility_warning_uses_tested_minor_window(version, expects_warning):
    warning = compatibility_warning(version)
    if expects_warning:
        assert warning is not None and version in warning
    else:
        assert warning is None


@pytest.mark.parametrize("status", [200, 404])
def test_server_version_warning_preserves_exit_code(mock_target, invoke_json, status):
    version = _version_offset(_tested_server_versions()[-1], 1, 0)
    client = mock_target.client
    client._connection.server_version = version
    response = client._connection.get.return_value
    response.status_code = status
    response.json.return_value = {"name": "role1", "permissions": []}
    result, envelope = invoke_json(
        "role get role1", expect_exit=0 if status == 200 else 4, allow_stderr=True
    )
    [warning] = envelope["metadata"]["warnings"]
    assert version in warning
    assert result.stderr == f"Warning: {warning}\n"
    client.get_meta.assert_not_called()


def test_rbac001_user_warning_is_filtered():
    import warnings

    from weaviate.warnings import _Warnings

    from weaviate_cli.sdk_warnings import configure_warning_filters

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        configure_warning_filters()
        _Warnings.unknown_permission_encountered({"action": "manage_namespaces"})
    assert caught == []
