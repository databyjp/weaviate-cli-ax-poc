"""Click commands for the 'role' resource group."""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING

import click

from weaviate_cli.completion.complete import role_name_complete
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.identifiers import ROLE, nonblank_selector
from weaviate_cli.rbac_permissions import PERMISSION_HELP_STRING, parse_permissions
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
    validate_option,
    yes_option,
)

if TYPE_CHECKING:
    from weaviate import WeaviateClient
    from weaviate.rbac.models import PermissionsCreateType


_PERMISSION_TEXT = {
    "cluster": ("Cluster Actions", "{actions}"),
    "nodes": (
        "Nodes Permissions",
        "Verbosity: {verbosity}, Collection: {collection}, Action: {actions}",
    ),
    "backups": ("Backups Permissions", "Collection: {collection}, Action: {actions}"),
    "roles": ("Roles Permissions", "Role: {role}, Action: {actions}, Scope: {scope}"),
    "users": ("Users Permissions", "User: {users}, Action: {actions}"),
    "collections": (
        "Collections (schema) Permissions",
        "Collection: {collection}, Action: {actions}",
    ),
    "tenants": (
        "Tenants Permissions",
        "Collection: {collection}, Tenant: {tenant}, Action: {actions}",
    ),
    "data": (
        "Data Permissions",
        "Collection: {collection}, Tenant: {tenant}, Action: {actions}",
    ),
    "replicate": (
        "Replicate Permissions",
        "Collection: {collection}, Shard: {shard}, Action: {actions}",
    ),
    "aliases": (
        "Aliases Permissions",
        "Collection: {collection}, Alias: {alias}, Action: {actions}",
    ),
    "mcp": ("MCP Permissions", "Action: {actions}"),
    "namespaces": (
        "Namespace Permissions",
        "Namespace: {namespace}, Action: {actions}",
    ),
    "groups": (
        "Groups Permissions",
        "Group: {group} ({group_type}), Action: {actions}",
    ),
}


def _render_role(role: dict) -> None:
    click.echo(f"\n{'-' * 50}\nRole: {role['name']}")
    for family, permissions in role["permissions"].items():
        heading, row = _PERMISSION_TEXT.get(family, (f"{family} Permissions", ""))
        click.echo(f"\n{heading}:")
        for permission in permissions:
            fields = {**permission, "actions": ", ".join(permission["actions"])}
            try:
                rendered = row.format_map(fields) if row else json.dumps(permission)
                if row:
                    extra = {
                        k: v for k, v in permission.items() if "{" + k + "}" not in row
                    }
                    if extra:
                        rendered += f", Scope: {json.dumps(extra, sort_keys=True)}"
            except KeyError:
                rendered = json.dumps(permission)
            click.echo("  - " + rendered)


def _validate_role_permissions(
    app: CommandContext, role: str, expressions: tuple[str, ...]
) -> None:
    permissions = parse_permissions(expressions)
    app.valid_input(
        role=role,
        permissions=expressions,
        expanded_count=len(permissions),
    )


@contextmanager
def _role_permission_batch(
    app: CommandContext,
    expressions: tuple[str, ...],
    *,
    error_context: str,
) -> Generator[tuple[WeaviateClient, PermissionsCreateType], None, None]:
    """Prepare every permission before connecting. Keep connection errors distinct from role errors."""
    try:
        permissions = parse_permissions(expressions)
    except Exception as exc:
        raise Exception(f"{error_context}: {exc}") from exc

    with app.sdk_client() as client:
        from weaviate_cli.managers.namespace_permission import NamespacePermission
        from weaviate_cli.version import require_server_version

        if any(
            isinstance(permission, NamespacePermission) for permission in permissions
        ):
            require_server_version(client, "1.40.0", "The manage_namespaces permission")
        try:
            yield client, permissions
        except Exception as exc:
            raise Exception(f"{error_context}: {exc}") from exc


@click.group("role", cls=AXGroup)
def role_group() -> None:
    """Manage RBAC roles and permissions in Weaviate."""


@role_group.command(
    "create",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl role create reader -p 'read_collections:*' -p 'read_data:*'\n"
        "  weaviatectl role create mcp-agent -p read_mcp -p 'read_collections:Articles' -p 'read_data:Articles:tenant-a'\n"
        "  weaviatectl role create ops-backup -p 'read_backups:*' -p 'crud_replicate:Articles:*'"
    ),
)
@click.argument("role_name")
@click.option(
    "-p",
    "--permission",
    multiple=True,
    required=True,
    help=PERMISSION_HELP_STRING,
)
@validate_option
def create_role_cli(
    app: CommandContext,
    validate: bool,
    role_name: str,
    permission: tuple[str, ...],
) -> None:
    """Create an RBAC role with permissions."""
    if validate:
        _validate_role_permissions(app, role_name, permission)
        return
    with _role_permission_batch(
        app,
        permission,
        error_context=f"Error creating role '{role_name}'",
    ) as (client, permissions):
        client.roles.create(role_name=role_name, permissions=permissions)
    app.ok_message(f"Role '{role_name}' created successfully in Weaviate.")


@role_group.command("list")
@click.option(
    "--user",
    "user_name",
    default=None,
    callback=nonblank_selector,
    help="List roles assigned to a specific user.",
)
@click.option(
    "--user-type",
    type=click.Choice(["db", "oidc"]),
    default="db",
    help="Type of user when --user is specified (default: 'db').",
)
@click.option(
    "--mine",
    is_flag=True,
    help="List roles assigned to the current authenticated user.",
)
def list_roles_cli(
    app: CommandContext,
    user_name: str | None,
    user_type: str,
    mine: bool,
) -> None:
    """List all roles, roles for a specific user, or current user's roles."""
    from weaviate_cli.managers.role_inventory import list_roles

    if mine and user_name:
        raise CLIError(
            code="CONFLICTING_OPTIONS",
            message="Cannot specify both --mine and --user.",
            exit_code=ExitCode.USAGE,
        )

    with app.sdk_client() as client:
        roles_data = list_roles(
            client, mine=mine, user_name=user_name, user_type=user_type
        )

    def _render_text() -> None:
        if not roles_data:
            click.echo("No roles found.")
            return
        for role_data in roles_data:
            _render_role(role_data)

    app.ok({"roles": roles_data}, text_renderer=_render_text)


@role_group.command("get")
@click.argument("role_name", shell_complete=role_name_complete)
def get_role_cli(app: CommandContext, role_name: str) -> None:
    """Get details for a specific role."""
    from weaviate_cli.managers.role_inventory import get_role

    with app.sdk_client() as client:
        role_data = get_role(client, role_name)
    app.ok(role_data, text_renderer=lambda: _render_role(role_data))


@role_group.command("delete")
@click.argument("role_name", type=ROLE, shell_complete=role_name_complete)
@yes_option("Confirm deleting the RBAC role.")
def delete_role_cli(app: CommandContext, role_name: str, yes: bool) -> None:
    """Delete an RBAC role (requires --yes)."""
    from weaviate_cli.managers.role_manager import RoleManager

    app.require_confirmation(
        yes=yes,
        message=f"Deleting RBAC role '{role_name}' is destructive and requires --yes.",
        hint=f"Re-run with 'weaviatectl role delete {role_name} --yes' after confirming.",
    )

    with app.sdk_client() as client:
        RoleManager(client).delete_role(role_name=role_name)

    app.ok_message(f"Role '{role_name}' deleted successfully.")


@role_group.command("assign")
@click.option(
    "--role",
    "role_names",
    multiple=True,
    required=True,
    help="Role name to assign (repeatable).",
    shell_complete=role_name_complete,
)
@click.option(
    "--user",
    "user_name",
    default=None,
    help="User to assign the role(s) to (mutually exclusive with --group).",
)
@click.option(
    "--group",
    "group_id",
    default=None,
    help="OIDC group to assign the role(s) to (mutually exclusive with --user).",
)
@click.option(
    "--user-type",
    type=click.Choice(["db", "oidc"]),
    default="db",
    help="Type of user when --user is specified (default: 'db').",
)
def assign_role_cli(
    app: CommandContext,
    role_names: tuple[str, ...],
    user_name: str | None,
    group_id: str | None,
    user_type: str,
) -> None:
    """Assign one or more roles to a user or OIDC group."""
    from weaviate_cli.managers.group_manager import GroupManager
    from weaviate_cli.managers.user_manager import UserManager

    if bool(user_name) == bool(group_id):
        raise CLIError(
            code="INVALID_OPTIONS",
            message="Specify exactly one of --user or --group.",
            exit_code=ExitCode.USAGE,
        )
    if group_id is not None:
        GroupManager.validate_grant_subject(group_id)
    with app.sdk_client() as client:
        if group_id:
            result = GroupManager(client).assign_roles(group_id, role_names)
        else:
            assert user_name is not None
            result = UserManager(client).add_role(
                role_name=role_names, user_name=user_name, user_type=user_type
            )
    app.ok(result, text_renderer=lambda: click.echo(result["message"]))


@role_group.command("revoke")
@click.option(
    "--role",
    "role_names",
    multiple=True,
    required=True,
    help="Role name to revoke (repeatable).",
    shell_complete=role_name_complete,
)
@click.option(
    "--user",
    "user_name",
    default=None,
    help="User to revoke the role(s) from (mutually exclusive with --group).",
)
@click.option(
    "--group",
    "group_id",
    default=None,
    help="OIDC group to revoke the role(s) from (mutually exclusive with --user).",
)
@click.option(
    "--user-type",
    type=click.Choice(["db", "oidc"]),
    default="db",
    help="Type of user when --user is specified (default: 'db').",
)
def revoke_role_cli(
    app: CommandContext,
    role_names: tuple[str, ...],
    user_name: str | None,
    group_id: str | None,
    user_type: str,
) -> None:
    """Revoke one or more roles from a user or OIDC group.

    Revoking from a user requires weaviate-client 4.25.0+ and Weaviate 1.30.0+
    so the request identifies the selected DB or OIDC user type.
    """
    from weaviate_cli.managers.group_manager import GroupManager
    from weaviate_cli.managers.user_manager import UserManager

    if bool(user_name) == bool(group_id):
        raise CLIError(
            code="INVALID_OPTIONS",
            message="Specify exactly one of --user or --group.",
            exit_code=ExitCode.USAGE,
        )
    with app.sdk_client() as client:
        if group_id:
            result = GroupManager(client).revoke_roles(group_id, role_names)
        else:
            assert user_name is not None
            result = UserManager(client).revoke_role(
                role_name=role_names, user_name=user_name, user_type=user_type
            )
    app.ok(result, text_renderer=lambda: click.echo(result["message"]))


_SHORT_PERMISSION_HELP = (
    "Permission in format action[:target[:subtarget]] (repeatable; "
    "see 'weaviatectl role create -h' or 'weaviatectl guide role' for all permissions and shorthands)."
)


@role_group.command("add-permission")
@click.argument("role_name", shell_complete=role_name_complete)
@click.option(
    "-p",
    "--permission",
    multiple=True,
    required=True,
    help=_SHORT_PERMISSION_HELP,
)
@validate_option
def add_permission_cli(
    app: CommandContext,
    validate: bool,
    role_name: str,
    permission: tuple[str, ...],
) -> None:
    """Add one or more permissions to a role."""
    if validate:
        _validate_role_permissions(app, role_name, permission)
        return
    with _role_permission_batch(
        app,
        permission,
        error_context=f"Error adding permission '{permission}' to role '{role_name}'",
    ) as (client, permissions):
        client.roles.add_permissions(permissions=permissions, role_name=role_name)
    app.ok_message(f"Permission(s) added to role '{role_name}' successfully.")


@role_group.command("revoke-permission")
@click.argument("role_name", shell_complete=role_name_complete)
@click.option(
    "-p",
    "--permission",
    multiple=True,
    required=True,
    help=_SHORT_PERMISSION_HELP,
)
@validate_option
def revoke_permission_cli(
    app: CommandContext,
    validate: bool,
    role_name: str,
    permission: tuple[str, ...],
) -> None:
    """Revoke one or more permissions from a role."""
    if validate:
        _validate_role_permissions(app, role_name, permission)
        return
    with _role_permission_batch(
        app,
        permission,
        error_context=f"Error revoking permission '{permission}' from role '{role_name}'",
    ) as (client, permissions):
        client.roles.remove_permissions(permissions=permissions, role_name=role_name)
    app.ok_message(f"Permission(s) revoked from role '{role_name}' successfully.")


@role_group.command(
    "check-permission",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl role check-permission viewer -p 'read_collections:Articles'\n"
        "  weaviatectl role check-permission mcp-agent -p read_mcp -p 'read_data:Articles'"
    ),
)
@click.argument("role_name", shell_complete=role_name_complete)
@click.option(
    "-p",
    "--permission",
    multiple=True,
    required=True,
    help=_SHORT_PERMISSION_HELP,
)
def check_permission_cli(
    app: CommandContext,
    role_name: str,
    permission: tuple[str, ...],
) -> None:
    """Check whether a role includes one or more permissions."""
    with _role_permission_batch(
        app,
        permission,
        error_context=f"Error checking permission '{permission}' on role '{role_name}'",
    ) as (client, permissions):
        allowed = bool(
            client.roles.has_permissions(permissions=permissions, role=role_name)
        )
    app.ok(
        {
            "role": role_name,
            "permissions": list(permission),
            "has_permissions": allowed,
        },
        text_renderer=lambda: click.echo(
            f"Role '{role_name}' {'has' if allowed else 'does NOT have'} the requested permission(s)."
        ),
    )
