from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from weaviate.rbac.models import PermissionsCreateType

PERMISSION_HELP_STRING = (
    "Permission in format action[:target[:subtarget]]. Can be specified multiple times.\n\n"
    "Available Permissions:\n\n"
    "  Role management: create_roles, read_roles, update_roles, delete_roles\n\n"
    "  Cluster management: read_cluster\n\n"
    "  Namespace management (Weaviate 1.40+): manage_namespaces:namespace[,...] (use * explicitly for all)\n\n"
    "  Backup management: manage_backups, read_backups\n\n"
    "  Collection management: create_collections, read_collections, update_collections, delete_collections\n\n"
    "  Tenant management: create_tenants, read_tenants, update_tenants, delete_tenants\n\n"
    "  Data management: create_data, read_data, update_data, delete_data\n\n"
    "  User management: create_users, read_users, update_users, delete_users, assign_and_revoke_users\n\n"
    "  Group (OIDC) management: read_groups, assign_and_revoke_groups\n\n"
    "  Node management: read_nodes\n\n"
    "  Alias management: create_aliases, read_aliases, update_aliases, delete_aliases\n\n"
    "  Replication management: create_replicate, read_replicate, update_replicate, delete_replicate\n\n"
    "  Native MCP (/v1/mcp): create_mcp, read_mcp, update_mcp (or c/r/u shorthands like cru_mcp)\n\n"
    "  CRUD shorthands for collections, roles, tenants, users, data, aliases, replicate:\n\n"
    "    crud_collections:collection, cud_data:collection:tenant, rd_collections,\n\n"
    "    crud_roles:role:scope, cud_tenants:collection:tenant, crud_users:user,\n\n"
    "    crud_aliases:collection:alias, crud_replicate:collection:shard\n\n"
    "Subfields:\n\n"
    "  - *_collections:collection[,...] (comma-separated)\n\n"
    "  - *_roles:role[,...][:all|match]\n\n"
    "  - *_users:user[,...]\n\n"
    "  - *_groups:group[,...][:oidc]\n\n"
    "  - *_tenants:collection[,...][:tenant[,...]]\n\n"
    "  - *_data:collection[,...][:tenant[,...]]\n\n"
    "  - *_aliases:collection[,...][:alias[,...]]\n\n"
    "  - *_replicate:collection[,...][:shard[,...]]\n\n"
    "  - *_backups:collection[,...]\n\n"
    "  - read_nodes:minimal (cluster-wide) or read_nodes:verbose[:collection[,...]]\n\n"
    "  - *_mcp (no target subfield)\n\n"
    "Examples:\n\n"
    "  --permission crud_collections:Articles\n\n"
    "  --permission read_data:Articles:tenant-a,tenant-b\n\n"
    "  --permission cru_mcp\n\n"
    "  --permission crud_replicate:Articles:shard-1\n\n"
    "  --permission read_groups:engineering\n\n"
    "  --permission assign_and_revoke_groups:engineering\n\n"
    "  --permission read_backups:Articles\n\n"
    "  --permission manage_backups:Articles\n\n"
    "  --permission assign_and_revoke_users:user-1,user-2\n\n"
    "  --permission crud_tenants:Articles,Books:MyTenant*\n\n"
    "  --permission crud_roles:Admin,Editor:all\n\n"
    "  --permission read_nodes:verbose:Articles\n\n"
    "  --permission read_nodes:minimal\n\n"
    "  --permission read_cluster\n\n"
    "  --permission crud_aliases:Articles,Books:Alias*\n\n"
)


def parse_permissions(expressions: tuple[str, ...]) -> PermissionsCreateType:
    """Expand repeated -p expressions into a single SDK permission list in input order."""
    return [item for expression in expressions for item in parse_permission(expression)]


# Keep the accepted permission grammar explicit for security review.
def parse_permission(perm: str) -> PermissionsCreateType:  # noqa: C901
    """
    Convert a permission string to RBAC permission object(s).
    Format: action[:target[:subtarget]]

    Supports:
    - CRUD shorthand: crud_collections:Articles, cr_data:Articles:tenant-a
    - Role permissions: create_roles, read_roles, update_roles, delete_roles[:role[:all|match]]
    - Cluster permissions: read_cluster
    - Backup permissions: manage_backups[:collection], read_backups[:collection]
    - Collections permissions: create_collections, read_collections, update_collections, delete_collections[:collection]
    - Tenants permissions: create_tenants, read_tenants, update_tenants, delete_tenants[:collection[:tenant]]
    - Data permissions: create_data, read_data, update_data, delete_data[:collection[:tenant]]
    - Users permissions: create_users, read_users, update_users, delete_users, assign_and_revoke_users[:user]
    - Groups (OIDC) permissions: read_groups, assign_and_revoke_groups[:group[:oidc]]
    - Nodes permissions: read_nodes[:minimal|verbose[:collection]]
    - Aliases permissions: create_aliases, read_aliases, update_aliases, delete_aliases[:collection[:alias]]
    - Replicate permissions: create_replicate, read_replicate, update_replicate, delete_replicate[:collection[:shard]]
    - MCP permissions: create_mcp, read_mcp, update_mcp (or c/r/u shorthands like cru_mcp)
    Args:
        perm (str): Permission string

    Returns:
        PermissionsCreateType: SDK permissions expanded from this expression.
    """
    crud_resources = [
        "collections",
        "data",
        "tenants",
        "roles",
        "users",
        "aliases",
        "replicate",
    ]
    three_part_resources = {
        "roles",
        "tenants",
        "aliases",
        "data",
        "replicate",
        "groups",
    }
    parts = perm.split(":")
    if any(not item.strip() for field in parts[1:] for item in field.split(",")):
        raise ValueError(
            "Permission selectors cannot contain empty items. Use '*' explicitly for unrestricted scope."
        )
    action = parts[0]
    action_resource = action.split("_")[-1]
    if action == "manage_namespaces":
        from weaviate_cli.managers.namespace_permission import (
            NamespaceAction,
            NamespacePermission,
        )

        if len(parts) != 2:
            raise ValueError(
                "Expected manage_namespaces:namespace. Use '*' explicitly for all namespaces."
            )
        return [
            NamespacePermission(actions={NamespaceAction.MANAGE}, namespace=name)
            for name in parts[1].split(",")
        ]

    if action_resource == "mcp" and len(parts) > 1:
        raise ValueError(
            f"Invalid permission format: {perm}. MCP permissions do not accept a target subfield; "
            "use e.g. 'read_mcp', 'create_mcp', 'update_mcp', or 'cru_mcp'."
        )
    if action == "read_cluster" and len(parts) > 1:
        raise ValueError(
            f"Invalid permission format: {perm}. 'read_cluster' does not accept a target subfield."
        )

    if len(parts) > 3 or (
        (action_resource not in three_part_resources and action != "read_nodes")
        and len(parts) > 2
    ):
        raise ValueError(
            f"Invalid permission format: {perm}. Expected format: "
            "action[:collection/role/user/group/verbosity[:scope/tenant/alias/shard]]. "
            "Examples: create_roles:custom:all, crud_collections:Articles, "
            "read_data:Articles:tenant1, crud_replicate:Articles:shard1, "
            "read_groups:admins, read_backups:Articles, cru_mcp, "
            "read_nodes:verbose:Articles, read_tenants:Articles:tenant1, "
            "read_aliases:Articles:alias1"
        )

    role = parts[1] if len(parts) > 1 and action_resource == "roles" else "*"
    role_scope = parts[2] if len(parts) > 2 and action_resource == "roles" else None
    tenant = (
        parts[2].split(",")
        if len(parts) > 2 and action_resource in {"tenants", "data"}
        else None
    )
    shard = (
        parts[2].split(",")
        if len(parts) > 2 and action_resource == "replicate"
        else None
    )
    alias = (
        parts[2].split(",") if len(parts) > 2 and action_resource == "aliases" else "*"
    )
    user = parts[1].split(",") if len(parts) > 1 and action_resource == "users" else "*"
    group = (
        parts[1].split(",") if len(parts) > 1 and action_resource == "groups" else "*"
    )
    group_type = parts[2] if len(parts) > 2 and action_resource == "groups" else "oidc"

    verbosity = "minimal"
    if action == "read_nodes":
        # Handle read_nodes format: read_nodes:verbosity:collection
        if len(parts) > 1:
            if parts[1] not in ["minimal", "verbose"]:
                raise ValueError("Input should be 'minimal' or 'verbose'")
            verbosity = parts[1] if parts[1] == "verbose" else "minimal"
        collection = parts[2] if len(parts) > 2 else "*"
    else:
        non_collection_resources = {"roles", "users", "groups", "cluster", "mcp"}
        collection = (
            parts[1]
            if len(parts) > 1 and action_resource not in non_collection_resources
            else "*"
        )

    # Split collections and roles by comma if they exist
    collection = collection.split(",") if collection != "*" else ["*"]
    role = role.split(",") if role != "*" else ["*"]

    # Handle standalone permissions first
    if action in [
        "read_cluster",
        "manage_backups",
        "read_backups",
        "read_nodes",
        "assign_and_revoke_users",
        "read_groups",
        "assign_and_revoke_groups",
    ]:
        if action in {"assign_and_revoke_users", "assign_and_revoke_groups"}:
            standalone_action = "assign_and_revoke"
        else:
            standalone_action = action.split("_")[0]
        return _create_permission(
            action=standalone_action,
            resource=action_resource,
            user=user,
            group=group,
            group_type=group_type,
            collection=collection,
            verbosity=verbosity,
        )

    # Handle MCP permissions (create, read, update; no delete)
    if "_" in action and action_resource == "mcp":
        prefix = action.rsplit("_", 1)[0]
        mcp_action_map = {"c": "create", "r": "read", "u": "update"}
        if prefix in ["create", "read", "update"]:
            mcp_actions = [prefix]
        elif prefix == "delete" or "d" in prefix:
            raise ValueError(
                f"Invalid MCP permission action: {action}. "
                "MCP permissions support only 'create', 'read', and 'update' (e.g. read_mcp, cru_mcp)."
            )
        elif prefix and all(c in mcp_action_map for c in prefix):
            mcp_actions = [mcp_action_map[c] for c in prefix]
        else:
            raise ValueError(f"Invalid MCP permission combination: {prefix}")
        return _create_permission(action=mcp_actions, resource="mcp")

    # Handle crud and partial crud cases
    if "_" in action:
        prefix, resource = action.split("_", 1)
        if resource in crud_resources:
            action_map = {"c": "create", "r": "read", "u": "update", "d": "delete"}

            if prefix in ["create", "read", "update", "delete"]:
                actions = [prefix]
            else:
                # Handle partial crud (curd, cr, ru, ud, etc)
                if not prefix or not all(c in action_map for c in prefix):
                    raise ValueError(f"Invalid crud combination: {prefix}")
                actions = [action_map[c] for c in prefix]

            return _create_permission(
                action=actions,
                resource=resource,
                collection=collection,
                tenant=tenant if tenant is not None else "*",
                shard=shard if shard is not None else "*",
                alias=alias,
                role=role,
                role_scope=role_scope,
                user=user,
            )

    raise ValueError(f"Invalid permission action: {action}")


# Keep resource scopes next to their SDK permission constructors.
def _create_permission(  # noqa: C901
    action: str | Sequence[str],
    resource: str,
    role: str | Sequence[str] = "*",
    role_scope: str | None = None,
    user: str | Sequence[str] = "*",
    group: str | Sequence[str] = "*",
    group_type: str = "oidc",
    collection: str | Sequence[str] = "*",
    tenant: str | Sequence[str] = "*",
    shard: str | Sequence[str] = "*",
    alias: str | Sequence[str] = "*",
    verbosity: str = "minimal",
) -> PermissionsCreateType:
    """Helper function to create individual RBAC permission objects."""
    from weaviate.rbac.models import Permissions, RoleScope

    action_set = {action} if isinstance(action, str) else set(action)

    # Handle standalone permissions
    if resource == "cluster":
        return Permissions.cluster(read=True)
    elif resource == "backups":
        return Permissions.backup(
            collection=collection,
            read=("read" in action_set),
            manage=("manage" in action_set),
        )
    elif resource == "mcp":
        return Permissions.mcp(
            create=("create" in action_set),
            read=("read" in action_set),
            update=("update" in action_set),
        )
    elif resource == "groups":
        if group_type != "oidc":
            raise ValueError(f"Unsupported group type '{group_type}'. Expected 'oidc'.")
        return Permissions.Groups.oidc(
            group=group,
            read=("read" in action_set),
            assign_and_revoke=("assign_and_revoke" in action_set),
        )
    elif resource == "nodes":
        if verbosity == "minimal":
            if collection not in ("*", ["*"]):
                raise ValueError(
                    "Minimal node permissions are cluster-wide. Use read_nodes:verbose:<collection> "
                    "for a collection selector, or read_nodes:minimal without one."
                )
            return Permissions.Nodes.minimal(read=True)
        else:
            return Permissions.Nodes.verbose(collection=collection, read=True)
    elif resource == "users":
        return Permissions.users(
            user=user,
            create=("create" in action_set),
            read=("read" in action_set),
            update=("update" in action_set),
            delete=("delete" in action_set),
            assign_and_revoke=("assign_and_revoke" in action_set),
        )
    # Handle roles permissions
    elif resource == "roles":
        roles_scope_map = {
            "all": RoleScope.ALL,
            "match": RoleScope.MATCH,
        }
        scope = None
        if role_scope:
            if role_scope not in roles_scope_map:
                raise ValueError(
                    f"Invalid role scope: {role_scope}, expected one of: {', '.join(roles_scope_map.keys())}"
                )
            scope = roles_scope_map[role_scope]

        return Permissions.roles(
            role=role,
            read=("read" in action_set),
            update=("update" in action_set),
            delete=("delete" in action_set),
            create=("create" in action_set),
            scope=scope,
        )

    # Handle schema permissions
    elif resource == "collections":
        return Permissions.collections(
            collection=collection,
            create_collection=("create" in action_set),
            read_config=("read" in action_set),
            update_config=("update" in action_set),
            delete_collection=("delete" in action_set),
        )

    # Handle data permissions
    elif resource == "data":
        return Permissions.data(
            collection=collection,
            tenant=tenant,
            create=("create" in action_set),
            read=("read" in action_set),
            update=("update" in action_set),
            delete=("delete" in action_set),
        )

    # Handle tenants permissions
    elif resource == "tenants":
        return Permissions.tenants(
            tenant=tenant,
            collection=collection,
            create=("create" in action_set),
            read=("read" in action_set),
            update=("update" in action_set),
            delete=("delete" in action_set),
        )
    # Handle aliases permissions
    elif resource == "aliases":
        return Permissions.alias(
            alias=alias,
            collection=collection,
            create=("create" in action_set),
            read=("read" in action_set),
            update=("update" in action_set),
            delete=("delete" in action_set),
        )
    # Handle replication permissions
    elif resource == "replicate":
        return Permissions.replicate(
            collection=collection,
            shard=shard,
            create=("create" in action_set),
            read=("read" in action_set),
            update=("update" in action_set),
            delete=("delete" in action_set),
        )
    raise ValueError(f"Invalid permission action: {action}.")
