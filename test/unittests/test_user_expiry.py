"""DB-user expiry contracts at the CLI and SDK boundary."""

import json
from datetime import datetime, timezone
from unittest.mock import call, patch

import httpx
import pytest
from click.testing import CliRunner
from weaviate.exceptions import InsufficientPermissionsError
from weaviate.rbac.models import UserTypes
from weaviate.users.users import OwnUser, UserDB

from cli import main


@pytest.fixture
def config():
    with patch("cli.ConfigManager") as factory:
        yield factory.return_value


def invoke(*args, mode="--json"):
    return CliRunner(mix_stderr=False).invoke(main, [mode, "user", *args])


@pytest.mark.parametrize("denied", [False, True])
def test_create_requests_expiry_in_the_key_issuing_call(config, denied):
    db = config.get_client.return_value.users.db
    if denied:
        db.create.side_effect = InsufficientPermissionsError(
            httpx.Response(403, json={"error": [{"message": "license required"}]})
        )
    else:
        db.create.return_value = "issued-key"

    result = invoke(
        "create", "agent", "--expires-at", "2030-01-31T12:00:00Z", "--include-key"
    )

    assert db.method_calls == [
        call.create(
            user_id="agent",
            user_expires_at=datetime(2030, 1, 31, 12, tzinfo=timezone.utc),
        )
    ]
    payload = json.loads(result.stdout)
    if denied:
        assert result.exit_code == 3
        assert payload["error"]["code"] == "FORBIDDEN"
        assert payload["data"] is None
    else:
        assert result.exit_code == 0
        assert payload["data"]["api_key"] == "issued-key"
        assert "issued-key" not in result.stderr


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        (["--expires-at", "2000-01-01T12:34:56"], datetime(2000, 1, 1, 12, 34, 56)),
        (
            ["--expires-at", "2030-01-31T12:00:00.123+02:00"],
            datetime.fromisoformat("2030-01-31T12:00:00.123+02:00"),
        ),
        (["--clear-expiry"], None),
    ],
)
def test_expiry_update_only_calls_expiration_endpoint(config, flags, expected):
    result = invoke("update", "agent", *flags)
    assert result.exit_code == 0, result.output
    assert config.get_client.return_value.users.db.method_calls == [
        call.update_user_expiration(user_id="agent", user_expires_at=expected)
    ]
    assert json.loads(result.stdout)["data"]["user_name"] == "agent"


def test_unrelated_update_leaves_expiry_untouched(config):
    result = invoke("update", "agent", "--activate")
    assert result.exit_code == 0, result.output
    assert config.get_client.return_value.users.db.method_calls == [
        call.activate(user_id="agent")
    ]


@pytest.mark.parametrize(
    "args",
    [
        ["create", "agent", "--expires-at", "2030-01-31T12:00:00Z"],
        ["create", "agent", "--expires-at", "not-a-date", "--include-key"],
        ["update", "agent", "--expires-at", "not-a-date"],
        ["update", "agent", "--expires-at", "2030-01-31T12:00:00Z", "--clear-expiry"],
        ["update", "agent", "--clear-expiry", "--rotate-api-key", "--include-key"],
        ["update", "agent", "--clear-expiry", "--deactivate"],
        ["update", "agent", "--clear-expiry", "--store"],
        ["update", "agent", "--clear-expiry", "--revoke-key"],
    ],
)
def test_invalid_expiry_invocations_do_not_connect(config, args):
    result = invoke(*args)
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["error"]
    config.get_client.assert_not_called()


@pytest.mark.parametrize("args", [["get", "agent"], ["get"], ["list"]])
@pytest.mark.parametrize(
    "expires_at", [None, datetime(2000, 1, 1, tzinfo=timezone.utc)]
)
def test_read_expiry_if_supplied_without_reinterpreting_active(
    config, args, expires_at
):
    db_user = UserDB(
        user_id="agent",
        role_names=[],
        user_type=UserTypes.DB_DYNAMIC,
        active=True,
        user_expires_at=expires_at,
    )
    users = config.get_client.return_value.users
    users.db.get.return_value = db_user
    users.db.list_all.return_value = [db_user]
    users.get_my_user.return_value = OwnUser(
        user_id="agent", roles={}, groups=[], user_expires_at=expires_at
    )

    result = invoke(*args)
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)["data"]
    if args == ["list"]:
        data = data["users"][0]
    text = invoke(*args, mode="--no-json")
    assert text.exit_code == 0, text.output
    if expires_at is None:
        assert "user_expires_at" not in data and "Expires At:" not in text.stdout
    else:
        assert data["user_expires_at"] == expires_at.isoformat()
        assert f"Expires At: {expires_at.isoformat()}" in text.stdout
    if args != ["get"]:
        assert data["active"] is True and "Active: Yes" in text.stdout
