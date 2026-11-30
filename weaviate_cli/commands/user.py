"""Click commands for the 'user' resource group."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import click

from weaviate_cli.completion.complete import role_name_complete
from weaviate_cli.credentials import (
    KeyDestination,
    require_key_destination,
    reserve_key_file,
)
from weaviate_cli.defaults import UpdateUserDefaults
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.identifiers import DB_USER
from weaviate_cli.runtime import (
    DEFAULT_CONTEXT_SETTINGS,
    AXGroup,
    RuntimeContext,
    emit_error,
    emit_success,
    emit_warning,
    get_runtime,
    handle_command_error,
    require_confirmation,
    sdk_client,
)


def _parse_expiry(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise click.BadParameter(
            "Expected an ISO 8601 timestamp, e.g. 2030-01-31T12:00:00Z."
        ) from None


expires_at_option = click.option(
    "--expires-at",
    type=_parse_expiry,
    metavar="TIMESTAMP",
    help="Set DB-user expiry to an ISO 8601 timestamp (e.g. 2030-01-31T12:00:00Z). Requires licensed Weaviate 1.41+.",
)


def _reserve_user_destination(
    ctx: click.Context, user_name: str, store: bool, include_key: bool
) -> KeyDestination | None:
    require_key_destination(store or include_key, "--store or --include-key")
    if not store:
        return None
    return ctx.with_resource(
        reserve_key_file(ctx.obj["config"].config_path, "user", user=user_name)
    )


def _deliver_user_key(
    runtime: RuntimeContext,
    command: str,
    user_name: str,
    key: str,
    destination: KeyDestination | None,
    include_key: bool,
) -> None:
    message = (
        f"User '{user_name}' created."
        if command == "user create"
        else f"API key for user '{user_name}' rotated successfully."
    )
    data: dict[str, Any] = {
        "user_name": user_name,
        "status": "success",
        "message": message,
    }
    if destination:
        try:
            destination.save(key)
        except Exception:
            # Never lose an issued key because a local writer failed unexpectedly.
            data.update(api_key=key, credential_save_failures=[str(destination.path)])
            error = CLIError(
                "CREDENTIAL_SAVE_FAILED",
                f"{message} Could not save to '{destination.path}'. Save the key from stdout; do not repeat the operation.",
            )
            if destination.retained_original:
                emit_warning(
                    runtime,
                    f"Previous config retained at '{destination.retained_original}'.",
                )
            if runtime.json_output:
                click.echo(error.message, err=True)
            else:
                click.echo(f"{message}\n{key}")
            emit_error(runtime, error, command=command, data=data)
        if destination.retained_original:
            emit_warning(
                runtime,
                f"Previous config retained at '{destination.retained_original}'.",
            )
        data["stored_at"] = str(destination.path)
        message += f" Saved to: {destination.path}"
    if include_key:
        data["api_key"] = key
        message += f"\n{key}"
    emit_success(
        runtime, data, command=command, text_renderer=lambda: click.echo(message)
    )


@click.group("user", cls=AXGroup)
def user_group() -> None:
    """Manage dynamic RBAC users in Weaviate."""


@user_group.command("create", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("user_name", type=DB_USER)
@expires_at_option
@click.option(
    "--store",
    is_flag=True,
    help="Store the API key in an unused slot in the config file (requires auth type 'user').",
)
@click.option(
    "--include-key", is_flag=True, help="Include the plaintext API key in stdout."
)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def create_user_cli(
    ctx: click.Context,
    user_name: str,
    expires_at: datetime | None,
    store: bool,
    include_key: bool,
    json_output: bool | None,
) -> None:
    """Create a user; choose --store or --include-key before issuance.

    If storage fails after creation, recover the key from stdout even on exit 1.
    """
    from weaviate_cli.managers.user_manager import UserManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "user create"
    try:
        destination = _reserve_user_destination(ctx, user_name, store, include_key)
        with sdk_client(ctx, runtime) as client:
            api_key = UserManager(client).create_user(
                user_name=user_name, user_expires_at=expires_at
            )
        _deliver_user_key(
            runtime, command, user_name, api_key, destination, include_key
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@user_group.command("list", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.option(
    "--role",
    "role_name",
    default=None,
    help="Filter users assigned to a specific role (shows user type via get_user_assignments).",
    shell_complete=role_name_complete,
)
@click.option(
    "--include-last-used/--no-include-last-used",
    default=True,
    help="Include last_used_time audit timestamps for DB users (default: enabled).",
)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def list_users_cli(
    ctx: click.Context,
    role_name: str | None,
    include_last_used: bool,
    json_output: bool | None,
) -> None:
    """List all users, or users assigned to a specific role."""
    from weaviate_cli.managers.user_manager import UserManager, db_user_to_dict

    runtime = get_runtime(ctx, json_override=json_output)
    command = "user list"
    try:
        if role_name:
            with sdk_client(ctx, runtime) as client:
                assignments = UserManager(client).get_user_assignments_from_role(
                    role_name=role_name
                )
                payload: dict[str, Any] = {
                    "role": role_name,
                    "users": [a["user_id"] for a in assignments],
                    "user_assignments": assignments,
                }

            def _render_role_users() -> None:
                click.echo(f"Users of role '{role_name}':")
                separator = "-" * 50
                click.echo(f"\n{separator}")
                if not assignments:
                    click.echo(f"No users found for role '{role_name}'.")
                else:
                    for item in assignments:
                        click.echo(f"User: {item['user_id']} ({item['user_type']})")

            emit_success(
                runtime, payload, command=command, text_renderer=_render_role_users
            )
        else:
            with sdk_client(ctx, runtime) as client:
                user_man = UserManager(client)
                db_users = user_man.get_all_users(
                    include_last_used_time=include_last_used
                )
                users_data = [db_user_to_dict(u) for u in db_users]

            def _render_all_users() -> None:
                click.echo("Users:")
                for user in db_users:
                    click.echo("-" * 50)
                    user_man.print_db_user(user)

            emit_success(
                runtime,
                {"users": users_data},
                command=command,
                text_renderer=_render_all_users,
            )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@user_group.command("get", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("user_name", required=False, default=None)
@click.option(
    "--include-last-used/--no-include-last-used",
    default=True,
    help="Include last_used_time audit timestamp for DB users (default: enabled).",
)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def get_user_cli(
    ctx: click.Context,
    user_name: str | None,
    include_last_used: bool,
    json_output: bool | None,
) -> None:
    """Get a named DB user or the current user. Expiry prevents authentication without changing active status."""
    from weaviate.users.users import OwnUser, UserDB

    from weaviate_cli.managers.user_manager import (
        UserManager,
        db_user_to_dict,
        own_user_to_dict,
    )

    runtime = get_runtime(ctx, json_override=json_output)
    command = "user get"
    try:
        if user_name:
            with sdk_client(ctx, runtime) as client:
                user_man = UserManager(client)
                user = user_man.get_user(
                    user_name=user_name, include_last_used_time=include_last_used
                )
                if user is None:
                    raise CLIError(
                        code="USER_NOT_FOUND",
                        message=f"User '{user_name}' not found.",
                        exit_code=ExitCode.NOT_FOUND,
                        hint="Run 'weaviate-cli user list' to see existing users.",
                    )
                assert isinstance(user, UserDB)
                data = db_user_to_dict(user)
            emit_success(
                runtime,
                data,
                command=command,
                text_renderer=lambda: user_man.print_db_user(user, json_output=False),
            )
        else:
            with sdk_client(ctx, runtime) as client:
                user_man = UserManager(client)
                own_user = user_man.get_user()
                assert isinstance(own_user, OwnUser)
                data = own_user_to_dict(own_user)
            emit_success(
                runtime,
                data,
                command=command,
                text_renderer=lambda: user_man.print_own_user(
                    own_user, json_output=False
                ),
            )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@user_group.command("update", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("user_name")
@expires_at_option
@click.option(
    "--clear-expiry",
    is_flag=True,
    help="Remove DB-user expiry. Requires licensed Weaviate 1.41+.",
)
@click.option(
    "--rotate-api-key",
    is_flag=True,
    default=UpdateUserDefaults.rotate_api_key,
    help="Rotate the API key for the user.",
)
@click.option(
    "--activate",
    is_flag=True,
    default=UpdateUserDefaults.activate,
    help="Activate the user.",
)
@click.option(
    "--deactivate",
    is_flag=True,
    default=UpdateUserDefaults.deactivate,
    help="Deactivate the user.",
)
@click.option(
    "--revoke-key",
    is_flag=True,
    default=False,
    help="Also revoke the user's API key when used with --deactivate.",
)
@click.option(
    "--store",
    is_flag=True,
    help="Store the rotated key in an unused user slot in the config file.",
)
@click.option(
    "--include-key",
    is_flag=True,
    help="Include the rotated plaintext API key in stdout.",
)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def update_user_cli(
    ctx: click.Context,
    user_name: str,
    expires_at: datetime | None,
    clear_expiry: bool,
    rotate_api_key: bool,
    activate: bool,
    deactivate: bool,
    revoke_key: bool,
    store: bool,
    include_key: bool,
    json_output: bool | None,
) -> None:
    """Set or clear expiry, rotate a key, activate a user, or deactivate a user. Choose one action.

    Rotation requires --store or --include-key. If storage fails after rotation,
    recover the replacement key from stdout even on exit 1.
    """
    from weaviate_cli.managers.user_manager import UserManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "user update"
    try:
        change_expiry = expires_at is not None or clear_expiry
        if change_expiry and (
            (expires_at is not None and clear_expiry)
            or rotate_api_key
            or activate
            or deactivate
        ):
            raise CLIError(
                code="CONFLICTING_OPTIONS",
                message="Use --expires-at or --clear-expiry on its own, not with another update action.",
                exit_code=ExitCode.USAGE,
            )
        if not (rotate_api_key or activate or deactivate or change_expiry):
            raise CLIError(
                code="MISSING_ACTION",
                message="Specify one of --expires-at, --clear-expiry, --rotate-api-key, --activate, or --deactivate.",
                exit_code=ExitCode.USAGE,
            )

        if revoke_key and not deactivate:
            raise CLIError(
                code="INVALID_OPTIONS",
                message="--revoke-key can only be used together with --deactivate.",
                exit_code=ExitCode.USAGE,
            )

        if not rotate_api_key and (store or include_key):
            raise CLIError(
                "USAGE_ERROR",
                "Key destination options require --rotate-api-key.",
                exit_code=ExitCode.USAGE,
            )
        if change_expiry:
            with sdk_client(ctx, runtime) as client:
                client.users.db.update_user_expiration(
                    user_id=user_name, user_expires_at=expires_at
                )
            msg = (
                f"Expiry {'cleared' if clear_expiry else 'set'} for user '{user_name}'."
            )
            emit_success(
                runtime,
                {"status": "success", "user_name": user_name, "message": msg},
                command=command,
                text_renderer=lambda: click.echo(msg),
            )
            return

        destination = (
            _reserve_user_destination(ctx, user_name, store, include_key)
            if rotate_api_key
            else None
        )
        with sdk_client(ctx, runtime) as client:
            user_man = UserManager(client)
            result = user_man.update_user(
                user_name=user_name,
                rotate_api_key=rotate_api_key,
                activate=activate,
                deactivate=deactivate,
                revoke_key=revoke_key,
            )

            if result is False and (activate or deactivate):
                raise CLIError(
                    "CONFLICT",
                    f"User '{user_name}' was not changed.",
                    exit_code=ExitCode.NOT_FOUND,
                )
        if rotate_api_key and isinstance(result, str):
            _deliver_user_key(
                runtime, command, user_name, result, destination, include_key
            )
        elif activate:
            msg = f"User '{user_name}' activated successfully."
            emit_success(
                runtime,
                {
                    "status": "success",
                    "user_name": user_name,
                    "active": True,
                    "message": msg,
                },
                command=command,
                text_renderer=lambda: click.echo(msg),
            )
        elif deactivate:
            msg = (
                f"User '{user_name}' deactivated and API key revoked successfully."
                if revoke_key
                else f"User '{user_name}' deactivated successfully."
            )
            emit_success(
                runtime,
                {
                    "status": "success",
                    "user_name": user_name,
                    "active": False,
                    "key_revoked": revoke_key,
                    "message": msg,
                },
                command=command,
                text_renderer=lambda: click.echo(msg),
            )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)


@user_group.command("delete", context_settings=DEFAULT_CONTEXT_SETTINGS)
@click.argument("user_name", type=DB_USER)
@click.option(
    "-y",
    "--yes",
    is_flag=True,
    default=False,
    help="Confirm deleting the dynamic user.",
)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.pass_context
def delete_user_cli(
    ctx: click.Context, user_name: str, yes: bool, json_output: bool | None
) -> None:
    """Delete a dynamic user in Weaviate (requires --yes)."""
    from weaviate_cli.managers.user_manager import UserManager

    runtime = get_runtime(ctx, json_override=json_output)
    command = "user delete"
    require_confirmation(
        runtime,
        yes=yes,
        command=command,
        message=f"Deleting dynamic user '{user_name}' is destructive and requires --yes.",
        hint=f"Re-run with 'weaviate-cli user delete {user_name} --yes' after confirming.",
    )

    try:
        with sdk_client(ctx, runtime) as client:
            user_manager = UserManager(client)
            user_manager.delete_user(user_name=user_name)
            msg = f"User '{user_name}' deleted successfully."
        emit_success(
            runtime,
            {"status": "success", "user_name": user_name, "message": msg},
            command=command,
            text_renderer=lambda: click.echo(msg),
        )
    except Exception as exc:
        handle_command_error(ctx, runtime, exc, command=command)
