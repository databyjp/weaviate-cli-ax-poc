from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from weaviate import WeaviateClient
from weaviate.rbac.models import Role

from weaviate_cli.errors import CLIError, ExitCode

if TYPE_CHECKING:
    from weaviate_cli.managers.role_inventory import GroupedPermission, GroupedRole


class RoleManager:
    def __init__(self, client: WeaviateClient):
        self.client = client

    def get_roles_from_user(
        self, user_name: str, user_type: str = "db"
    ) -> Mapping[str, Role]:
        if user_type == "db":
            return self.client.users.db.get_assigned_roles(
                user_id=user_name, include_permissions=True
            )
        elif user_type == "oidc":
            return self.client.users.oidc.get_assigned_roles(
                user_id=user_name, include_permissions=True
            )
        raise CLIError(
            "INVALID_USER_TYPE",
            f"Unsupported user type: {user_type}",
            exit_code=ExitCode.USAGE,
        )

    def delete_role(self, role_name: str = "NewRole") -> None:
        """Delete an existing role by name."""
        if not self.client.roles.exists(role_name=role_name):
            raise CLIError(
                code="ROLE_NOT_FOUND",
                message=f"Role '{role_name}' does not exist.",
                exit_code=ExitCode.NOT_FOUND,
            )
        self.client.roles.delete(role_name=role_name)
        if self.client.roles.exists(role_name=role_name):
            raise CLIError(
                "ROLE_DELETE_UNVERIFIED",
                f"Role '{role_name}' still exists after delete.",
                exit_code=ExitCode.RUNTIME,
            )

    @staticmethod
    def role_to_dict(role: Role) -> GroupedRole:
        """Convert a Role to a JSON-serializable dict."""
        permissions: dict[str, list[GroupedPermission]] = {}
        if role.cluster_permissions:
            permissions["cluster"] = [
                {"actions": [a.value for a in p.actions]}
                for p in role.cluster_permissions
            ]
        if role.nodes_permissions:
            permissions["nodes"] = [
                {
                    "verbosity": str(p.verbosity),
                    "collection": p.collection if p.collection else "*",
                    "actions": [a.value for a in p.actions],
                }
                for p in role.nodes_permissions
            ]
        if role.backups_permissions:
            permissions["backups"] = [
                {
                    "collection": str(p.collection),
                    "actions": [a.value for a in p.actions],
                }
                for p in role.backups_permissions
            ]
        if role.roles_permissions:
            permissions["roles"] = [
                {
                    "role": str(p.role),
                    "actions": [a.value for a in p.actions],
                    "scope": str(p.scope),
                }
                for p in role.roles_permissions
            ]
        if role.users_permissions:
            permissions["users"] = [
                {"users": str(p.users), "actions": [a.value for a in p.actions]}
                for p in role.users_permissions
            ]
        if role.collections_permissions:
            permissions["collections"] = [
                {
                    "collection": str(p.collection),
                    "actions": [a.value for a in p.actions],
                }
                for p in role.collections_permissions
            ]
        if role.tenants_permissions:
            permissions["tenants"] = [
                {
                    "collection": str(p.collection),
                    "tenant": str(p.tenant),
                    "actions": [a.value for a in p.actions],
                }
                for p in role.tenants_permissions
            ]
        if role.data_permissions:
            permissions["data"] = [
                {
                    "collection": str(p.collection),
                    "tenant": str(p.tenant),
                    "actions": [a.value for a in p.actions],
                }
                for p in role.data_permissions
            ]
        if role.replicate_permissions:
            permissions["replicate"] = [
                {
                    "collection": str(p.collection),
                    "shard": str(p.shard),
                    "actions": [a.value for a in p.actions],
                }
                for p in role.replicate_permissions
            ]
        if role.alias_permissions:
            permissions["aliases"] = [
                {
                    "collection": str(p.collection),
                    "alias": str(p.alias),
                    "actions": [a.value for a in p.actions],
                }
                for p in role.alias_permissions
            ]
        if getattr(role, "mcp_permissions", None):
            permissions["mcp"] = [
                {"actions": sorted(a.value for a in p.actions)}
                for p in role.mcp_permissions
            ]
        if getattr(role, "groups_permissions", None):
            permissions["groups"] = [
                {
                    "group": str(p.group),
                    "group_type": str(p.group_type),
                    "actions": sorted(a.value for a in p.actions),
                }
                for p in role.groups_permissions
            ]
        return {"name": role.name, "permissions": permissions}
