"""DB-user expiry contracts at the CLI and SDK boundary."""

from datetime import UTC, datetime
from unittest.mock import call

import httpx
import pytest
from weaviate.exceptions import InsufficientPermissionsError, UnexpectedStatusCodeError
from weaviate.users.users import OwnUser

from test.unittests.fakes import make_db_user


@pytest.mark.parametrize("denied", [False, True])
def test_create_requests_expiry_in_the_key_issuing_call(
    mock_target, invoke_json, denied
):
    db = mock_target.client.users.db
    if denied:
        db.create.side_effect = InsufficientPermissionsError(
            httpx.Response(403, json={"error": [{"message": "license required"}]})
        )
    else:
        db.create.return_value = "issued-key"

    result, payload = invoke_json(
        "user create agent --expires-at 2030-01-31T12:00:00Z --include-key",
        expect_exit=3 if denied else 0,
    )
    assert db.method_calls == [
        call.create(
            user_id="agent", user_expires_at=datetime(2030, 1, 31, 12, tzinfo=UTC)
        )
    ]
    assert "issued-key" not in result.stderr
    if denied:
        assert payload["error"]["code"] == "FORBIDDEN" and payload["data"] is None
    else:
        assert payload["data"]["api_key"] == "issued-key"


@pytest.mark.parametrize(
    "flags,expected",
    [
        ("--expires-at 2000-01-01T12:34:56", datetime(2000, 1, 1, 12, 34, 56)),
        (
            "--expires-at 2030-01-31T12:00:00.123+02:00",
            datetime.fromisoformat("2030-01-31T12:00:00.123+02:00"),
        ),
        ("--clear-expiry", None),
    ],
)
def test_expiry_update_only_calls_expiration_endpoint(
    mock_target, invoke_json, flags, expected
):
    _, payload = invoke_json(f"user update agent {flags}")
    assert mock_target.client.users.db.method_calls == [
        call.update_user_expiration(user_id="agent", user_expires_at=expected)
    ]
    assert payload["data"]["user_name"] == "agent"


@pytest.mark.parametrize(
    "status,message,code,hint_token",
    [
        (
            403,
            "the db user expiration feature needs a well-formed Weaviate license key on this node; set exactly one of LICENSE_KEY or LICENSE_KEY_FILE to a well-formed key and restart the node",
            "FORBIDDEN",
            "LICENSE_KEY",
        ),
        (403, "user update denied", "FORBIDDEN", "RBAC"),
        (401, "invalid credential", "AUTH_FAILED", "WEAVIATE_API_KEY"),
    ],
)
def test_expiry_update_denial_points_to_the_right_remediation(
    mock_target, invoke_json, status, message, code, hint_token
):
    response = httpx.Response(status, json={"error": [{"message": message}]})
    mock_target.client.users.db.update_user_expiration.side_effect = (
        InsufficientPermissionsError(response)
        if status == 403
        else UnexpectedStatusCodeError("set user expiration", response)
    )
    _, envelope = invoke_json(
        "user update agent --expires-at 2030-01-31T12:00:00Z", expect_exit=3
    )
    error = envelope["error"]
    assert error["code"] == code
    assert message in error["message"]
    assert hint_token in error["hint"]


@pytest.mark.parametrize(
    "options",
    [
        "--expires-at 2030-01-31T12:00:00Z",
        "--rotate-api-key --include-key",
        "--deactivate",
        "--revoke-key",
    ],
)
def test_invalid_expiry_invocations_do_not_connect(mock_target, invoke_json, options):
    _, payload = invoke_json(
        f"user update agent --clear-expiry {options}", expect_exit=2
    )
    assert payload["error"]
    mock_target.config.get_client.assert_not_called()


def test_malformed_expiry_does_not_issue_key(mock_target, invoke_json):
    _, payload = invoke_json(
        "user create agent --expires-at not-a-date --include-key", expect_exit=2
    )
    assert payload["error"] and payload["data"] is None
    mock_target.config.get_client.assert_not_called()


def _check_expiry(data, text, expires_at):
    if expires_at is None:
        assert "user_expires_at" not in data and "Expires At:" not in text
    else:
        assert data["user_expires_at"] == expires_at.isoformat()
        assert f"Expires At: {expires_at.isoformat()}" in text


@pytest.mark.parametrize("expires_at", [None, datetime(2000, 1, 1, tzinfo=UTC)])
@pytest.mark.parametrize(
    "command,select",
    [("get agent", lambda data: data), ("list", lambda data: data["users"][0])],
)
def test_db_user_expiry_independent_of_active(
    mock_target, invoke_json, invoke_cli, expires_at, command, select
):
    user = make_db_user("agent", active=True, user_expires_at=expires_at)
    db = mock_target.client.users.db
    db.get.return_value = user
    db.list_all.return_value = [user]
    _, payload = invoke_json(f"user {command}")
    result = invoke_cli(f"user {command} --no-json")
    data = select(payload["data"])
    assert (
        result.exit_code == 0
        and data["active"] is True
        and "Active: Yes" in result.stdout
    )
    _check_expiry(data, result.stdout, expires_at)


@pytest.mark.parametrize("expires_at", [None, datetime(2000, 1, 1, tzinfo=UTC)])
def test_optional_own_user_expiry(mock_target, invoke_json, invoke_cli, expires_at):
    mock_target.client.users.get_my_user.return_value = OwnUser(
        user_id="agent", roles={}, groups=[], user_expires_at=expires_at
    )
    _, payload = invoke_json("user get")
    result = invoke_cli("user get --no-json")
    assert result.exit_code == 0
    _check_expiry(payload["data"], result.stdout, expires_at)
