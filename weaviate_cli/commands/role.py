"""Click commands for the 'role' resource group."""

from __future__ import annotations

import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import click

from weaviate_cli.completion.complete import role_name_complete
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.identifiers import ROLE, nonblank_selector
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
    validate_option,
    yes_option,
)
from weaviate_cli.sdk_warnings import prepare_sdk
from weaviate_cli.specs.role import (
    load_permissions,
    load_role_definition,
    permission_action,
)

if TYPE_CHECKING:
    from weaviate import WeaviateClient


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


@click.group("role", cls=AXGroup)
def role_group() -> None:
    """Manage RBAC roles and permissions in Weaviate."""


_allow_unknown_fields = click.option(
    "--allow-unknown-fields",
    is_flag=True,
    help="Warn and pass unknown RBAC JSON fields through unchanged. An ignored scope field may broaden a grant.",
)


@contextmanager
def _role_client(
    app: CommandContext, permissions: list[dict[str, Any]]
) -> Generator[WeaviateClient, None, None]:
    prepare_sdk()
    from weaviate_cli.version import require_server_version

    with app.sdk_client() as client:
        if any(permission_action(perm) == "manage_namespaces" for perm in permissions):
            require_server_version(client, "1.40.0", "The manage_namespaces permission")
        yield client


@role_group.command(
    "create",
    requires_sdk=False,
    loads_config=False,
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl role create --definition-file reader.json --validate\n"
        '  weaviatectl role create --definition-json \'{"name":"reader","permissions":[{"action":"read_collections","collections":{"collection":"Articles"}}]}\''
    ),
)
@click.option(
    "--definition-file",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Read the native role definition JSON object from a file.",
)
@click.option(
    "--definition-json", help="Native role JSON object with name and permissions."
)
@_allow_unknown_fields
@validate_option
def create_role_cli(
    app: CommandContext,
    definition_file: Path | None,
    definition_json: str | None,
    allow_unknown_fields: bool,
    validate: bool,
) -> None:
    """Create a role from a native Weaviate REST definition."""
    definition, name, permissions, warnings = load_role_definition(
        definition_file, definition_json, allow_unknown_fields=allow_unknown_fields
    )
    for warning in warnings:
        app.warn(warning)
    if validate:
        app.valid_input(role=name, permission_count=len(permissions))
        return
    with _role_client(app, permissions) as client:
        from weaviate_cli.managers.role_permissions import create_role

        create_role(client, definition)
    app.ok_message(f"Role '{name}' created successfully in Weaviate.")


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
    """List visible roles or roles assigned to a specific user or to yourself."""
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
            click.echo("No roles returned for this request.")
            return
        for role_data in roles_data:
            _render_role(role_data)

    app.ok({"roles": roles_data}, text_renderer=_render_text)


@role_group.command("get", loads_config=False)
@click.argument("role_name", shell_complete=role_name_complete)
@click.option(
    "--raw",
    is_flag=True,
    help="Emit the native role definition as bare JSON (incompatible with --json).",
)
def get_role_cli(app: CommandContext, role_name: str, raw: bool) -> None:
    """Get details for a specific role, or export its native definition."""
    from weaviate_cli.managers.role_inventory import get_role

    root_json = app.click_ctx.find_root().params.get("json_output") is True
    if raw and (app.explicit_json is True or root_json):
        raise CLIError(
            "CONFLICTING_OPTIONS",
            "--raw cannot be combined with --json.",
            exit_code=ExitCode.USAGE,
        )
    with app.sdk_client() as client:
        role_data = get_role(client, role_name, raw=raw)
    if raw:
        click.echo(json.dumps(role_data, indent=2))
    else:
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

    Use --user-type to select the DB or OIDC identity.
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


def _permission_options(callback):
    callback = validate_option(_allow_unknown_fields(callback))
    callback = click.option(
        "--permissions-json", help="Native REST array of permission objects."
    )(callback)
    callback = click.option(
        "--permissions-file",
        type=click.Path(dir_okay=False, path_type=Path),
        help="Read the native REST permission array from a JSON file.",
    )(callback)
    return click.argument("role_name", shell_complete=role_name_complete)(callback)


def _apply_permissions(
    app: CommandContext,
    role_name: str,
    permissions_file: Path | None,
    permissions_json: str | None,
    *,
    allow_unknown_fields: bool,
    validate: bool,
    operation: Literal["add", "remove", "check"],
) -> None:
    if (
        not role_name.strip()
        or role_name in (".", "..")
        or any(c in role_name for c in "/\\?#%")
    ):
        raise CLIError(
            "INVALID_ROLE_INPUT",
            "Supply a literal role name, not a URL path.",
            exit_code=ExitCode.USAGE,
        )
    permissions, warnings = load_permissions(
        permissions_file, permissions_json, allow_unknown_fields=allow_unknown_fields
    )
    for warning in warnings:
        app.warn(warning)
    if validate:
        app.valid_input(role=role_name, permission_count=len(permissions))
        return

    with _role_client(app, permissions) as client:
        from weaviate_cli.managers.role_permissions import (
            change_permissions,
            has_permissions,
        )

        if operation == "check":
            allowed = has_permissions(client, role_name, permissions)
        else:
            change_permissions(client, role_name, permissions, operation=operation)
            allowed = None

    if allowed is not None:
        app.ok(
            {"role": role_name, "permissions": permissions, "has_permissions": allowed},
            text_renderer=lambda: click.echo(
                f"Role '{role_name}' {'has' if allowed else 'does NOT have'} the requested permission(s)."
            ),
        )
    else:
        verb = "added to" if operation == "add" else "revoked from"
        app.ok_message(f"Permission(s) {verb} role '{role_name}' successfully.")


@role_group.command("add-permission", requires_sdk=False, loads_config=False)
@_permission_options
def add_permission_cli(
    app: CommandContext,
    role_name: str,
    permissions_file: Path | None,
    permissions_json: str | None,
    allow_unknown_fields: bool,
    validate: bool,
) -> None:
    """Add a native REST permission array to a role."""
    _apply_permissions(
        app,
        role_name,
        permissions_file,
        permissions_json,
        allow_unknown_fields=allow_unknown_fields,
        validate=validate,
        operation="add",
    )


@role_group.command("revoke-permission", requires_sdk=False, loads_config=False)
@_permission_options
def revoke_permission_cli(
    app: CommandContext,
    role_name: str,
    permissions_file: Path | None,
    permissions_json: str | None,
    allow_unknown_fields: bool,
    validate: bool,
) -> None:
    """Revoke a native REST permission array from a role."""
    _apply_permissions(
        app,
        role_name,
        permissions_file,
        permissions_json,
        allow_unknown_fields=allow_unknown_fields,
        validate=validate,
        operation="remove",
    )


@role_group.command("check-permission", requires_sdk=False, loads_config=False)
@_permission_options
def check_permission_cli(
    app: CommandContext,
    role_name: str,
    permissions_file: Path | None,
    permissions_json: str | None,
    allow_unknown_fields: bool,
    validate: bool,
) -> None:
    """Check whether a role includes every permission in a native REST array.

    Exit 0 means the check completed. Use --json and read data.has_permissions
    for the answer. False can also mean the named role does not exist.
    """
    _apply_permissions(
        app,
        role_name,
        permissions_file,
        permissions_json,
        allow_unknown_fields=allow_unknown_fields,
        validate=validate,
        operation="check",
    )
