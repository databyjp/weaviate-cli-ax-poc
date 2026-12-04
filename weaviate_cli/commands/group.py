"""Click commands for the 'group' (OIDC RBAC) resource group."""

from __future__ import annotations

import json
from typing import Any

import click

from weaviate_cli.completion.complete import role_name_complete
from weaviate_cli.identifiers import nonblank_selector
from weaviate_cli.runtime import (
    AXGroup,
    CommandContext,
)


@click.group("group", cls=AXGroup)
def group_group() -> None:
    """Manage OIDC group RBAC role assignments in Weaviate."""


@group_group.command(
    "list",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl group list\n"
        "  weaviatectl group list --role viewer"
    ),
)
@click.option(
    "--role",
    "role_name",
    default=None,
    callback=nonblank_selector,
    help="List groups assigned to a specific RBAC role.",
    shell_complete=role_name_complete,
)
def list_groups_cli(
    app: CommandContext,
    role_name: str | None,
) -> None:
    """List known OIDC groups, or groups assigned to a specific role.

    Use a cluster with RBAC enabled, not the default anonymous local stack.
    """
    from weaviate_cli.managers.group_manager import GroupManager

    if role_name:
        with app.sdk_client() as client:
            assignments = GroupManager(client).get_groups_for_role(role_name)
            payload: dict[str, Any] = {
                "role": role_name,
                "groups": assignments,
                "total": len(assignments),
            }

        def _render_role_groups() -> None:
            if not assignments:
                click.echo(f"No groups assigned to role '{role_name}'.")
                return
            click.echo(f"Groups assigned to role '{role_name}':")
            for item in assignments:
                click.echo(f"  - {item['group_id']} ({item['group_type']})")

        app.ok(payload, text_renderer=_render_role_groups)
    else:
        with app.sdk_client() as client:
            groups = GroupManager(client).list_known_groups()
            payload = {"groups": groups, "total": len(groups)}

        def _render_all_groups() -> None:
            if not groups:
                click.echo("No OIDC groups found.")
                return
            click.echo("OIDC Groups:")
            for gid in groups:
                click.echo(f"  - {gid}")

        app.ok(payload, text_renderer=_render_all_groups)


@group_group.command(
    "get",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl group get engineering\n"
        "  weaviatectl group get engineering --include-permissions"
    ),
)
@click.argument("group_id")
@click.option(
    "--include-permissions",
    is_flag=True,
    default=False,
    help="Include full permissions for each role assigned to the group.",
)
def get_group_cli(
    app: CommandContext,
    group_id: str,
    include_permissions: bool,
) -> None:
    """Get RBAC roles assigned to an OIDC group."""
    from weaviate_cli.managers.group_manager import GroupManager

    with app.sdk_client() as client:
        group_man = GroupManager(client)
        data = group_man.get_group_roles(
            group_id, include_permissions=include_permissions
        )

    def _render_group() -> None:
        click.echo(f"Group: {data['group_id']} ({data['group_type']})")
        roles = data["roles"]
        if not roles:
            click.echo("Roles: none")
        elif include_permissions:
            click.echo(json.dumps(roles, indent=2))
        else:
            click.echo("Roles:")
            for role in roles:
                click.echo(f"  - {role}")

    app.ok(data, text_renderer=_render_group)


@group_group.command(
    "assign-role",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl group assign-role engineering --role viewer --role mcp-agent"
    ),
)
@click.argument("group_id")
@click.option(
    "--role",
    "role_names",
    multiple=True,
    required=True,
    help="Role name to assign to the OIDC group (repeatable).",
    shell_complete=role_name_complete,
)
def assign_group_role_cli(
    app: CommandContext,
    group_id: str,
    role_names: tuple[str, ...],
) -> None:
    """Assign one or more RBAC roles to an OIDC group."""
    from weaviate_cli.managers.group_manager import GroupManager

    GroupManager.validate_grant_subject(group_id)
    with app.sdk_client() as client:
        result = GroupManager(client).assign_roles(group_id, role_names)
    app.ok(result, text_renderer=lambda: click.echo(result["message"]))


@group_group.command(
    "revoke-role",
    epilog=("\b\nExamples:\n  weaviatectl group revoke-role engineering --role viewer"),
)
@click.argument("group_id")
@click.option(
    "--role",
    "role_names",
    multiple=True,
    required=True,
    help="Role name to revoke from the OIDC group (repeatable).",
    shell_complete=role_name_complete,
)
def revoke_group_role_cli(
    app: CommandContext,
    group_id: str,
    role_names: tuple[str, ...],
) -> None:
    """Revoke one or more RBAC roles from an OIDC group."""
    from weaviate_cli.managers.group_manager import GroupManager

    with app.sdk_client() as client:
        result = GroupManager(client).revoke_roles(group_id, role_names)
    app.ok(result, text_renderer=lambda: click.echo(result["message"]))
