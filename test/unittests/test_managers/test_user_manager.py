from datetime import UTC
from unittest.mock import Mock

import pytest

from weaviate_cli.errors import CLIError
from weaviate_cli.managers.user_manager import UserManager


@pytest.fixture
def mock_client():
    client = Mock()
    return client


@pytest.fixture
def user_manager(mock_client, monkeypatch):
    monkeypatch.setattr(
        "weaviate_cli.managers.user_manager.version", lambda _: "4.25.0"
    )
    return UserManager(mock_client)


def test_create_user_success(user_manager):
    # Arrange
    user_name = "test_user"
    expected_api_key = "test_api_key"
    user_manager.client.users.db.create.return_value = expected_api_key

    # Act
    result = user_manager.create_user(user_name)

    # Assert
    assert result == expected_api_key
    user_manager.client.users.db.create.assert_called_once_with(
        user_id=user_name, user_expires_at=None
    )


def test_create_user_no_name(user_manager):
    # Act & Assert
    with pytest.raises(CLIError) as exc_info:
        user_manager.create_user(None)
    assert str(exc_info.value) == "User name is required."
    assert (exc_info.value.code, exc_info.value.exit_code) == ("MISSING_USER_NAME", 2)


def test_create_user_error(user_manager):
    # Arrange
    user_name = "test_user"
    error = RuntimeError("Test error")
    user_manager.client.users.db.create.side_effect = error

    # Act & Assert
    with pytest.raises(RuntimeError) as exc_info:
        user_manager.create_user(user_name)
    assert exc_info.value is error


def test_update_user_rotate_key_success(user_manager):
    # Arrange
    user_name = "test_user"
    expected_api_key = "new_api_key"
    user_manager.client.users.db.rotate_key.return_value = expected_api_key

    # Act
    result = user_manager.update_user(user_name=user_name, rotate_api_key=True)

    # Assert
    assert result == expected_api_key
    user_manager.client.users.db.rotate_key.assert_called_once_with(user_id=user_name)


def test_update_user_activate_success(user_manager):
    # Arrange
    user_name = "test_user"
    user_manager.client.users.db.activate.return_value = None

    # Act
    result = user_manager.update_user(user_name=user_name, activate=True)

    # Assert
    assert result is None
    user_manager.client.users.db.activate.assert_called_once_with(user_id=user_name)


def test_update_user_deactivate_success(user_manager):
    # Arrange
    user_name = "test_user"
    user_manager.client.users.db.deactivate.return_value = None

    # Act
    result = user_manager.update_user(user_name=user_name, deactivate=True)

    # Assert
    assert result is None
    user_manager.client.users.db.deactivate.assert_called_once_with(user_id=user_name)


def test_update_user_invalid_combination(user_manager):
    # Arrange
    user_name = "test_user"

    # Act & Assert
    with pytest.raises(CLIError) as exc_info:
        user_manager.update_user(
            user_name=user_name, rotate_api_key=True, activate=True
        )
    assert (
        str(exc_info.value)
        == "Cannot rotate api key and activate or deactivate user at the same time."
    )
    assert (exc_info.value.code, exc_info.value.exit_code) == ("CONFLICTING_OPTIONS", 2)


def test_update_user_activate_deactivate(user_manager):
    # Arrange
    user_name = "test_user"

    # Act & Assert
    with pytest.raises(CLIError) as exc_info:
        user_manager.update_user(user_name=user_name, activate=True, deactivate=True)
    assert (
        str(exc_info.value) == "Cannot activate and deactivate user at the same time."
    )
    assert (exc_info.value.code, exc_info.value.exit_code) == ("CONFLICTING_OPTIONS", 2)


def test_update_user_no_name(user_manager):
    # Act & Assert
    with pytest.raises(CLIError) as exc_info:
        user_manager.update_user(None)
    assert str(exc_info.value) == "User name is required."
    assert (exc_info.value.code, exc_info.value.exit_code) == ("MISSING_USER_NAME", 2)


def test_update_user_error(user_manager):
    # Arrange
    user_name = "test_user"
    error = RuntimeError("Test error")
    user_manager.client.users.db.rotate_key.side_effect = error

    # Act & Assert
    with pytest.raises(RuntimeError) as exc_info:
        user_manager.update_user(user_name=user_name, rotate_api_key=True)
    assert exc_info.value is error


def test_delete_user_no_name(user_manager):
    # Act & Assert
    with pytest.raises(CLIError) as exc_info:
        user_manager.delete_user(None)
    assert str(exc_info.value) == "User name is required."
    assert (exc_info.value.code, exc_info.value.exit_code) == ("MISSING_USER_NAME", 2)


def test_delete_user_error(user_manager):
    # Arrange
    user_name = "test_user"
    error = RuntimeError("Test error")
    user_manager.client.users.db.delete.side_effect = error

    # Act & Assert
    with pytest.raises(RuntimeError) as exc_info:
        user_manager.delete_user(user_name)
    assert exc_info.value is error


def test_add_role_db_success(user_manager):
    # Arrange
    role_name = ("test_role",)
    user_name = "test_user"
    user_manager.client.get_meta.return_value = {"version": "1.30.0"}

    # Act
    user_manager.add_role(role_name, user_name, "db")

    # Assert
    user_manager.client.users.db.assign_roles.assert_called_once_with(
        user_id=user_name, role_names=list(role_name)
    )


def test_add_role_db_success_pre_130(user_manager):
    # Arrange
    role_name = ("test_role",)
    user_name = "test_user"
    user_manager.client.get_meta.return_value = {"version": "1.29.0"}

    # Act
    user_manager.add_role(role_name, user_name, "db")

    # Assert
    user_manager.client.users.assign_roles.assert_called_once_with(
        user_id=user_name, role_names=list(role_name)
    )


def test_add_role_oidc_success(user_manager):
    # Arrange
    role_name = ("test_role",)
    user_name = "test_user"
    user_manager.client.get_meta.return_value = {"version": "1.30.0"}

    # Act
    user_manager.add_role(role_name, user_name, "oidc")

    # Assert
    user_manager.client.users.oidc.assign_roles.assert_called_once_with(
        user_id=user_name, role_names=list(role_name)
    )


def test_add_role_error(user_manager):
    # Arrange
    role_name = ("test_role",)
    user_name = "test_user"
    user_manager.client.get_meta.return_value = {"version": "1.30.0"}
    error = RuntimeError("Test error")
    user_manager.client.users.db.assign_roles.side_effect = error

    # Act & Assert
    with pytest.raises(RuntimeError) as exc_info:
        user_manager.add_role(role_name, user_name, "db")
    assert exc_info.value is error


def test_revoke_role_db_success(user_manager):
    # Arrange
    role_name = ("test_role",)
    user_name = "test_user"
    user_manager.client.get_meta.return_value = {"version": "1.30.0"}

    # Act
    user_manager.revoke_role(role_name, user_name, "db")

    # Assert
    user_manager.client.users.db.revoke_roles.assert_called_once_with(
        user_id=user_name, role_names=list(role_name)
    )


def test_revoke_role_rejects_affected_sdk(user_manager, monkeypatch):
    monkeypatch.setattr(
        "weaviate_cli.managers.user_manager.version", lambda _: "4.24.1"
    )
    with pytest.raises(Exception, match=r"4\.25\.0"):
        user_manager.revoke_role(("reader",), "alex")
    assert not user_manager.client.method_calls


def test_revoke_role_rejects_pre_130(user_manager):
    # Arrange
    role_name = ("test_role",)
    user_name = "test_user"
    user_manager.client.get_meta.return_value = {"version": "1.29.0"}

    # Act
    with pytest.raises(Exception, match=r"1\.30\.0"):
        user_manager.revoke_role(role_name, user_name, "db")
    user_manager.client.users.revoke_roles.assert_not_called()


def test_revoke_role_oidc_success(user_manager):
    # Arrange
    role_name = ("test_role",)
    user_name = "test_user"
    user_manager.client.get_meta.return_value = {"version": "1.30.0"}
    # Act
    user_manager.revoke_role(role_name, user_name, "oidc")

    # Assert
    user_manager.client.users.oidc.revoke_roles.assert_called_once_with(
        user_id=user_name, role_names=list(role_name)
    )


def test_revoke_role_error(user_manager):
    # Arrange
    role_name = ("test_role",)
    user_name = "test_user"
    error = RuntimeError("Test error")
    user_manager.client.users.db.revoke_roles.side_effect = error
    user_manager.client.get_meta.return_value = {"version": "1.30.0"}

    # Act & Assert
    with pytest.raises(RuntimeError) as exc_info:
        user_manager.revoke_role(role_name, user_name, "db")
    assert exc_info.value is error


def test_update_user_deactivate_with_revoke_key(user_manager):
    user_manager.update_user(user_name="alice", deactivate=True, revoke_key=True)
    user_manager.client.users.db.deactivate.assert_called_once_with(
        user_id="alice", revoke_key=True
    )

    with pytest.raises(CLIError, match="--revoke-key") as exc:
        user_manager.update_user(user_name="alice", activate=True, revoke_key=True)
    assert (exc.value.code, exc.value.exit_code) == ("INVALID_OPTIONS", 2)


def test_db_user_audit_metadata_and_own_user_groups(capsys):
    from datetime import datetime
    from types import SimpleNamespace

    from weaviate.rbac.models import UserTypes
    from weaviate.users.users import OwnUser

    from weaviate_cli.commands.user import _render_db_user, _render_own_user
    from weaviate_cli.managers.user_manager import db_user_to_dict, own_user_to_dict

    db_user = SimpleNamespace(
        user_id="svc-bot",
        active=True,
        user_type=UserTypes.DB_DYNAMIC,
        role_names=["reader"],
        created_at=datetime(2026, 11, 1, 12, 0, tzinfo=UTC),
        last_used_time=datetime(2026, 11, 27, 8, 30, tzinfo=UTC),
        api_key_first_letters="wv_abc",
    )
    serialized = db_user_to_dict(db_user)  # type: ignore[arg-type]
    assert serialized["created_at"] == "2026-11-01T12:00:00+00:00"
    assert serialized["last_used_time"] == "2026-11-27T08:30:00+00:00"
    assert serialized["api_key_first_letters"] == "wv_abc"

    _render_db_user(serialized)
    db_out = capsys.readouterr().out
    assert "API Key Prefix: wv_abc" in db_out
    assert "Created At: 2026-11-01T12:00:00+00:00" in db_out
    assert "Last Used: 2026-11-27T08:30:00+00:00" in db_out

    own = OwnUser(user_id="oidc-alice", roles={"viewer": Mock()}, groups=["eng", "ml"])
    _render_own_user(own_user_to_dict(own))
    own_out = capsys.readouterr().out
    assert "Groups:" in own_out
    assert " - Group: eng" in own_out
    assert " - Group: ml" in own_out


def test_get_user_assignments_from_role(user_manager):
    from types import SimpleNamespace

    user_manager.client.roles.get_user_assignments.return_value = [
        SimpleNamespace(user_id="alice", user_type=SimpleNamespace(value="db_user")),
        SimpleNamespace(user_id="bob", user_type=SimpleNamespace(value="oidc")),
    ]
    res = user_manager.get_user_assignments_from_role("viewer")
    assert res == [
        {"user_id": "alice", "user_type": "db_user"},
        {"user_id": "bob", "user_type": "oidc"},
    ]


def test_missing_role_name(user_manager):
    with pytest.raises(CLIError) as exc:
        user_manager.get_user_assignments_from_role(None)
    assert (exc.value.code, exc.value.exit_code) == ("MISSING_ROLE_NAME", 2)


@pytest.mark.parametrize("operation", ["add_role", "revoke_role"])
def test_unsupported_user_type_never_mutates(user_manager, operation):
    with pytest.raises(CLIError) as exc:
        getattr(user_manager, operation)(("reader",), "alice", "unknown")
    assert (exc.value.code, exc.value.exit_code) == ("INVALID_USER_TYPE", 2)
    assert not user_manager.client.method_calls
