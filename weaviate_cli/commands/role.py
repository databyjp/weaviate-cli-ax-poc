"""Click commands for the 'role' resource group."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING

import click

from weaviate_cli.completion.complete import role_name_complete
from weaviate_cli.defaults import PERMISSION_HELP_STRING
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.identifiers import ROLE
from weaviate_cli.runtime import (
    DEFAULT_CONTEXT_SETTINGS,
    AXGroup,
    RuntimeContext,
    emit_success,
    emit_success_message,
    get_runtime,
    handle_command_error,
    require_confirmation,
    sdk_client,
)
from weaviate_cli.utils import parse_permissions

if TYPE_CHECKING:
    from weaviate import WeaviateClient
    from weaviate.rbac.models import PermissionsCreateType, Role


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
    "groups": (
        "Groups Permissions",
        "Group: {group} ({group_type}), Action: {actions}",
    ),
}


def _render_role(role: dict) -> None:
    click.echo(f"\n{'-' * 50}\nRole: {role['name']}")
    for family, permissions in role["permissions"].items():
        heading, row = _PERMISSION_TEXT[family]
        click.echo(f"\n{heading}:")
        for permission in permissions:
            fields = {**permission, "actions": ", ".join(permission["actions"])}
            click.echo("  - " + row.format_map(fields))


@contextmanager
def _role_permission_batch(
    ctx: click.Context,
    runtime: RuntimeContext,
    expressions: tuple[str, ...],
    *,
    error_context: str,
) -> Generator[tuple[WeaviateClient, PermissionsCreateType], None, None]:
    """Prepare every permission before connecting. Keep connection errors distinct from role errors."""
    try:
        permissions = parse_permissions(expressions)
    except Exception as exc:
        raise Exception(f"{error_context}: {exc}") from exc

    with sdk_client(ctx, runtime) as client:
        try:
            yield client, permissions
        except Exception as exc:
            raise Exception(f"{error_context}: {exc}") from exc


@click.group("role", cls=AXGroup)
def role_group() -> None:
    """Manage RBAC roles and permissions in Weaviate."""


@role_group.command(
    "create",
    context_settings=DEFAULT_CONTEXT_SETTINGS,
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviate-cli role create reader -p 'read_collections:*' -p 'read_data:*'\n"
        "  weaviate-cli role create mcp-agent -p read_mcp -p 'read_collections:Articles' -p 'read_data:Articles:tenant-a'\n"
        "  weaviate-cli role create ops-backup -p 'read_backups:*' -p 'crud_replicate:Articles:*'"
    ),
)
@click.argument("role_name", shell_complete=role_name_complete)
@click.option(
    "-p",
    "--permission",
    multiple=True,
    required=True,
    help=PERMISSION_HELP_STRING,
)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def create_role_cli(
    ctx: click.Context,
    role_name: str,
    permission: tuple[str, ...],
    json_output: bool | None,
) -> None:
    """Create an RBAC role with permissions."""
    runtime = get_runtime(ctx, json_override=json_output)
    command = "role create"
    try:
        with _role_permission_batch(
            ctx, runtime, permission, error_context=f"Error creating role '{role_name}'"
        ) as (client, permissions):
            client.roles.create(role_name=role_name, permissions=permissions)
        emit_success_message(
            runtime, command, f"Role '{role_name}' created successfully in Weaviate."
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@role_group.command("list", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.option(
    "--user",
    "user_name",
    default=None,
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
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def list_roles_cli(
    ctx: click.Context,
    user_name: str | None,
    user_type: str,
    mine: bool,
    json_output: bool | None,
) -> None:
    """List all roles, roles for a specific user, or current user's roles."""
    from weaviate_cli.managers.role_manager import RoleManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "role list"
    try:
        if mine and user_name:
            raise CLIError(
                code="CONFLICTING_OPTIONS",
                message="Cannot specify both --mine and --user.",
                exit_code=ExitCode.USAGE,
            )

        with sdk_client(ctx, runtime) as client:
            role_man = RoleManager(client)
            roles: list[Role]
            if mine:
                roles = list(role_man.role_of_current_user().values())
            elif user_name:
                roles = list(
                    role_man.get_roles_from_user(
                        user_name=user_name, user_type=user_type
                    ).values()
                )
            else:
                roles = list(role_man.get_all_roles().values())

            roles_data = [RoleManager.role_to_dict(role) for role in roles]

        def _render_text() -> None:
            if not roles_data:
                click.echo("No roles found.")
                return
            for role_data in roles_data:
                _render_role(role_data)

        emit_success(
            runtime,
            {"roles": roles_data},
            command=command,
            text_renderer=_render_text,
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@role_group.command("get", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("role_name", shell_complete=role_name_complete)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def get_role_cli(ctx: click.Context, role_name: str, json_output: bool | None) -> None:
    """Get details for a specific role."""
    from weaviate_cli.managers.role_manager import RoleManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "role get"
    try:
        with sdk_client(ctx, runtime) as client:
            role_man = RoleManager(client)
            role = role_man.get_role(role_name=role_name)
            if role is None:
                raise CLIError(
                    code="ROLE_NOT_FOUND",
                    message=f"Role '{role_name}' not found.",
                    exit_code=ExitCode.NOT_FOUND,
                    hint="Run 'weaviate-cli role list' to see existing roles.",
                )
            role_data = RoleManager.role_to_dict(role)
        emit_success(
            runtime,
            role_data,
            command=command,
            text_renderer=lambda: _render_role(role_data),
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@role_group.command("delete", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("role_name", type=ROLE, shell_complete=role_name_complete)
@click.option(
    "-y",
    "--yes",
    is_flag=True,
    default=False,
    help="Confirm deleting the RBAC role.",
)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def delete_role_cli(
    ctx: click.Context, role_name: str, yes: bool, json_output: bool | None
) -> None:
    """Delete an RBAC role (requires --yes)."""
    from weaviate_cli.managers.role_manager import RoleManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "role delete"
    require_confirmation(
        runtime,
        yes=yes,
        command=command,
        message=f"Deleting RBAC role '{role_name}' is destructive and requires --yes.",
        hint=f"Re-run with 'weaviate-cli role delete {role_name} --yes' after confirming.",
    )

    try:
        with sdk_client(ctx, runtime) as client:
            RoleManager(client).delete_role(role_name=role_name)

        emit_success_message(
            runtime, command, f"Role '{role_name}' deleted successfully."
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@role_group.command("assign", context_settings=DEFAULT_CONTEXT_SETTINGS)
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
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def assign_role_cli(
    ctx: click.Context,
    role_names: tuple[str, ...],
    user_name: str | None,
    group_id: str | None,
    user_type: str,
    json_output: bool | None,
) -> None:
    """Assign one or more roles to a user or OIDC group."""
    from weaviate_cli.managers.group_manager import GroupManager
    from weaviate_cli.managers.user_manager import UserManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "role assign"
    try:
        if bool(user_name) == bool(group_id):
            raise CLIError(
                code="INVALID_OPTIONS",
                message="Specify exactly one of --user or --group.",
                exit_code=ExitCode.USAGE,
            )
        if group_id is not None:
            GroupManager.validate_grant_subject(group_id)
        with sdk_client(ctx, runtime) as client:
            if group_id:
                result = GroupManager(client).assign_roles(group_id, role_names)
            else:
                assert user_name is not None
                result = UserManager(client).add_role(
                    role_name=role_names, user_name=user_name, user_type=user_type
                )
        emit_success(
            runtime,
            result,
            command=command,
            text_renderer=lambda: click.echo(result["message"]),
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@role_group.command("revoke", context_settings=DEFAULT_CONTEXT_SETTINGS)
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
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def revoke_role_cli(
    ctx: click.Context,
    role_names: tuple[str, ...],
    user_name: str | None,
    group_id: str | None,
    user_type: str,
    json_output: bool | None,
) -> None:
    """Revoke one or more roles from a user or OIDC group.

    Revoking from a user requires weaviate-client 4.25.0+ and Weaviate 1.30.0+
    so the request identifies the selected DB or OIDC user type.
    """
    from weaviate_cli.managers.group_manager import GroupManager
    from weaviate_cli.managers.user_manager import UserManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "role revoke"
    try:
        if bool(user_name) == bool(group_id):
            raise CLIError(
                code="INVALID_OPTIONS",
                message="Specify exactly one of --user or --group.",
                exit_code=ExitCode.USAGE,
            )
        with sdk_client(ctx, runtime) as client:
            if group_id:
                result = GroupManager(client).revoke_roles(group_id, role_names)
            else:
                assert user_name is not None
                result = UserManager(client).revoke_role(
                    role_name=role_names, user_name=user_name, user_type=user_type
                )
        emit_success(
            runtime,
            result,
            command=command,
            text_renderer=lambda: click.echo(result["message"]),
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


_SHORT_PERMISSION_HELP = (
    "Permission in format action[:target[:subtarget]] (repeatable; "
    "see 'weaviate-cli role create -h' or 'weaviate-cli guide role' for all permissions and shorthands)."
)


@role_group.command("add-permission", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("role_name", shell_complete=role_name_complete)
@click.option(
    "-p",
    "--permission",
    multiple=True,
    required=True,
    help=_SHORT_PERMISSION_HELP,
)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def add_permission_cli(
    ctx: click.Context,
    role_name: str,
    permission: tuple[str, ...],
    json_output: bool | None,
) -> None:
    """Add one or more permissions to a role."""
    runtime = get_runtime(ctx, json_override=json_output)
    command = "role add-permission"
    try:
        with _role_permission_batch(
            ctx,
            runtime,
            permission,
            error_context=f"Error adding permission '{permission}' to role '{role_name}'",
        ) as (client, permissions):
            client.roles.add_permissions(permissions=permissions, role_name=role_name)
        emit_success_message(
            runtime, command, f"Permission(s) added to role '{role_name}' successfully."
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@role_group.command("revoke-permission", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("role_name", shell_complete=role_name_complete)
@click.option(
    "-p",
    "--permission",
    multiple=True,
    required=True,
    help=_SHORT_PERMISSION_HELP,
)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def revoke_permission_cli(
    ctx: click.Context,
    role_name: str,
    permission: tuple[str, ...],
    json_output: bool | None,
) -> None:
    """Revoke one or more permissions from a role."""
    runtime = get_runtime(ctx, json_override=json_output)
    command = "role revoke-permission"
    try:
        with _role_permission_batch(
            ctx,
            runtime,
            permission,
            error_context=f"Error revoking permission '{permission}' from role '{role_name}'",
        ) as (client, permissions):
            client.roles.remove_permissions(
                permissions=permissions, role_name=role_name
            )
        emit_success_message(
            runtime,
            command,
            f"Permission(s) revoked from role '{role_name}' successfully.",
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@role_group.command(
    "check-permission",
    context_settings=DEFAULT_CONTEXT_SETTINGS,
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviate-cli role check-permission viewer -p 'read_collections:Articles'\n"
        "  weaviate-cli role check-permission mcp-agent -p read_mcp -p 'read_data:Articles'"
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
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def check_permission_cli(
    ctx: click.Context,
    role_name: str,
    permission: tuple[str, ...],
    json_output: bool | None,
) -> None:
    """Check whether a role includes one or more permissions."""
    runtime = get_runtime(ctx, json_override=json_output)
    command = "role check-permission"
    try:
        with _role_permission_batch(
            ctx,
            runtime,
            permission,
            error_context=f"Error checking permission '{permission}' on role '{role_name}'",
        ) as (client, permissions):
            allowed = bool(
                client.roles.has_permissions(permissions=permissions, role=role_name)
            )
        emit_success(
            runtime,
            {
                "role": role_name,
                "permissions": list(permission),
                "has_permissions": allowed,
            },
            command=command,
            text_renderer=lambda: click.echo(
                f"Role '{role_name}' {'has' if allowed else 'does NOT have'} the requested permission(s)."
            ),
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)
