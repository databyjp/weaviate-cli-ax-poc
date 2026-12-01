from __future__ import annotations

from datetime import datetime
from importlib.metadata import version
from typing import Any

from packaging.version import Version
from weaviate import WeaviateClient
from weaviate.users.users import OwnUser, UserDB

from weaviate_cli.defaults import (
    GetUserDefaults,
)
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.utils import older_than_version


def _format_optional_timestamp(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    return str(value)


def own_user_to_dict(user: OwnUser) -> dict[str, Any]:
    """Serialize the authenticated user's assignments and expiry when supplied."""
    data = {
        "user_id": user.user_id,
        "roles": list(user.roles),
        "groups": list(user.groups or []),
    }
    if user.user_expires_at is not None:
        data["user_expires_at"] = user.user_expires_at.isoformat()
    return data


def db_user_to_dict(user: UserDB) -> dict[str, Any]:
    """Serialize a UserDB object including lifecycle audit metadata."""
    data: dict[str, Any] = {
        "user_id": user.user_id,
        "active": user.active,
        "user_type": user.user_type.name,
        "roles": list(user.role_names),
    }
    created_at = _format_optional_timestamp(getattr(user, "created_at", None))
    last_used = _format_optional_timestamp(getattr(user, "last_used_time", None))
    key_prefix = getattr(user, "api_key_first_letters", None)
    if created_at is not None:
        data["created_at"] = created_at
    if last_used is not None:
        data["last_used_time"] = last_used
    expires_at = _format_optional_timestamp(getattr(user, "user_expires_at", None))
    if expires_at is not None:
        data["user_expires_at"] = expires_at
    if key_prefix is not None:
        data["api_key_first_letters"] = key_prefix
    return data


class UserManager:
    def __init__(self, client: WeaviateClient):
        self.client = client

    def get_user_assignments_from_role(
        self, role_name: str | None = GetUserDefaults.role_name
    ) -> list[dict[str, str]]:
        """Get user assignments (user_id + user_type) for a role."""
        if role_name is None:
            raise CLIError(
                "MISSING_ROLE_NAME", "Role name is required.", exit_code=ExitCode.USAGE
            )
        assignments = self.client.roles.get_user_assignments(role_name=role_name)
        return [
            {
                "user_id": str(a.user_id),
                "user_type": str(getattr(a.user_type, "value", a.user_type)),
            }
            for a in assignments
        ]

    def get_user(
        self,
        user_name: str | None = None,
        *,
        include_last_used_time: bool = False,
    ) -> OwnUser | UserDB | None:
        """Get a user in Weaviate. If no user name is provided, the current user is returned."""
        if user_name is None:
            return self.client.users.get_my_user()
        if include_last_used_time:
            return self.client.users.db.get(
                user_id=user_name, include_last_used_time=True
            )
        return self.client.users.db.get(user_id=user_name)

    def get_all_users(self, *, include_last_used_time: bool = False) -> list[UserDB]:
        """Get all users in Weaviate."""
        if include_last_used_time:
            return self.client.users.db.list_all(include_last_used_time=True)
        return self.client.users.db.list_all()

    def create_user(
        self,
        user_name: str | None = None,
        *,
        user_expires_at: datetime | None = None,
    ) -> str:
        """Create a DB user with optional expiry and return its one-time API key."""
        if user_name is None:
            raise CLIError(
                "MISSING_USER_NAME", "User name is required.", exit_code=ExitCode.USAGE
            )
        return self.client.users.db.create(
            user_id=user_name, user_expires_at=user_expires_at
        )

    def update_user(
        self,
        user_name: str | None = None,
        rotate_api_key: bool = False,
        activate: bool = False,
        deactivate: bool = False,
        revoke_key: bool = False,
    ) -> str | bool | None:
        """Update a user in Weaviate.
        Returns the api key for the user if the api key was rotated, otherwise a bool or None.
        """
        if user_name is None:
            raise CLIError(
                "MISSING_USER_NAME", "User name is required.", exit_code=ExitCode.USAGE
            )
        if rotate_api_key and (activate or deactivate):
            raise CLIError(
                "CONFLICTING_OPTIONS",
                "Cannot rotate api key and activate or deactivate user at the same time.",
                exit_code=ExitCode.USAGE,
            )
        if activate and deactivate:
            raise CLIError(
                "CONFLICTING_OPTIONS",
                "Cannot activate and deactivate user at the same time.",
                exit_code=ExitCode.USAGE,
            )
        if revoke_key and not deactivate:
            raise CLIError(
                "INVALID_OPTIONS",
                "--revoke-key can only be used together with --deactivate.",
                exit_code=ExitCode.USAGE,
            )
        if rotate_api_key:
            return self.client.users.db.rotate_key(user_id=user_name)
        if activate:
            return self.client.users.db.activate(user_id=user_name)
        if deactivate:
            if revoke_key:
                return self.client.users.db.deactivate(
                    user_id=user_name, revoke_key=True
                )
            return self.client.users.db.deactivate(user_id=user_name)
        return None

    def delete_user(
        self,
        user_name: str | None = None,
    ) -> None:
        """Delete a user in Weaviate."""
        if user_name is None:
            raise CLIError(
                "MISSING_USER_NAME", "User name is required.", exit_code=ExitCode.USAGE
            )
        deleted = self.client.users.db.delete(user_id=user_name)
        if not deleted:
            raise CLIError(
                "USER_NOT_FOUND",
                f"User '{user_name}' does not exist.",
                exit_code=ExitCode.NOT_FOUND,
            )

    def add_role(
        self,
        role_name: tuple[str, ...],
        user_name: str,
        user_type: str = "db",
    ) -> dict[str, str]:
        """Assign roles to a user and return the success status and message."""
        if user_type not in {"db", "oidc"}:
            raise CLIError(
                "INVALID_USER_TYPE",
                f"Unsupported user type: {user_type}",
                exit_code=ExitCode.USAGE,
            )
        if older_than_version(self.client, "1.30.0"):
            self.client.users.assign_roles(
                user_id=user_name, role_names=list(role_name)
            )
        elif user_type == "db":
            self.client.users.db.assign_roles(
                user_id=user_name, role_names=list(role_name)
            )
        elif user_type == "oidc":
            self.client.users.oidc.assign_roles(
                user_id=user_name, role_names=list(role_name)
            )
        return {
            "status": "success",
            "message": f"Role(s) {list(role_name)} assigned to {user_type} user '{user_name}' successfully.",
        }

    def revoke_role(
        self,
        role_name: tuple[str, ...],
        user_name: str,
        user_type: str = "db",
    ) -> dict[str, str]:
        """Revoke roles only from the selected identity type and return the success status and message."""
        if user_type not in {"db", "oidc"}:
            raise CLIError(
                "INVALID_USER_TYPE",
                f"Unsupported user type: {user_type}",
                exit_code=ExitCode.USAGE,
            )
        if Version(version("weaviate-client")) < Version("4.25.0"):
            raise CLIError(
                "UNSUPPORTED_CLIENT",
                "Typed role revocation requires weaviate-client 4.25.0 or later.",
                exit_code=ExitCode.CONNECTIVITY,
            )
        if older_than_version(self.client, "1.30.0"):
            raise CLIError(
                "UNSUPPORTED_SERVER",
                "Typed role revocation requires Weaviate 1.30.0 or later.",
                exit_code=ExitCode.USAGE,
            )
        if user_type == "db":
            self.client.users.db.revoke_roles(
                user_id=user_name, role_names=list(role_name)
            )
        elif user_type == "oidc":
            self.client.users.oidc.revoke_roles(
                user_id=user_name, role_names=list(role_name)
            )
        return {
            "status": "success",
            "message": f"Role(s) {list(role_name)} revoked from {user_type} user '{user_name}' successfully.",
        }
