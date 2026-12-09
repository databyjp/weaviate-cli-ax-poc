"""Read role definitions without dropping permissions unknown to the pinned SDK."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Literal, cast, overload
from urllib.parse import quote

from weaviate import WeaviateClient
from weaviate.connect import executor
from weaviate.connect.v4 import _ExpectedStatusCodes

from weaviate_cli.errors import CLIError, ExitCode

if TYPE_CHECKING:
    # Do not require a newer typing_extensions at runtime for extra_items.
    from typing_extensions import TypedDict

    class _NativePermission(TypedDict, extra_items=object):
        action: str

    class NativeRole(TypedDict, extra_items=object):
        name: str
        permissions: list[_NativePermission] | None

    class _OwnInfo(TypedDict):
        roles: list[NativeRole]

    class GroupedPermission(TypedDict, extra_items=object):
        """Keep CLI-grouped actions alongside arbitrary server scope fields."""

        actions: list[str]

    class GroupedRole(TypedDict):
        name: str
        permissions: dict[str, list[GroupedPermission]]


def _project(role: NativeRole) -> GroupedRole:
    # Keep the CLI's grouped actions, but group only identical server scopes.
    groups: dict[str, dict[str, GroupedPermission]] = {}
    seen: set[str] = set()
    for permission in role["permissions"] or []:
        # Built-in roles can repeat exact permission objects in the REST response.
        identity = json.dumps(permission, sort_keys=True)
        if identity in seen:
            continue
        seen.add(identity)
        action = permission["action"]
        family = action.rsplit("_", 1)[-1]
        scope = {key: value for key, value in permission.items() if key != "action"}
        fields = (
            dict(cast("dict[str, object]", scope[family]))
            if set(scope) == {family} and isinstance(scope[family], dict)
            else scope
        )
        if family == "groups" and "groupType" in fields:
            fields["group_type"] = fields.pop("groupType")
        key = json.dumps(fields, sort_keys=True)
        entries = groups.setdefault(family, {})
        if key not in entries:
            actions: list[str] = []
            # Dynamic unpacking obscures the required key to the type checker.
            grouped = cast("object", {**fields, "actions": actions})
            entries[key] = cast("GroupedPermission", grouped)
        entries[key]["actions"].append(action)
    return {
        "name": role["name"],
        "permissions": {
            family: list(entries.values()) for family, entries in groups.items()
        },
    }


@overload
def get_role(
    client: WeaviateClient, name: str, *, raw: Literal[False] = False
) -> GroupedRole: ...


@overload
def get_role(
    client: WeaviateClient, name: str, *, raw: Literal[True]
) -> NativeRole: ...


@overload
def get_role(
    client: WeaviateClient, name: str, *, raw: bool
) -> GroupedRole | NativeRole: ...


def get_role(
    client: WeaviateClient, name: str, *, raw: bool = False
) -> GroupedRole | NativeRole:
    """Return a native role definition or grouped scopes; raise ROLE_NOT_FOUND on absence."""
    res = executor.result(
        client._connection.get(
            path=f"/authz/roles/{quote(name, safe='')}",
            status_codes=_ExpectedStatusCodes(ok_in=[200, 404], error="Get role"),
        )
    )
    if res.status_code == 404:
        raise CLIError(
            "ROLE_NOT_FOUND",
            f"Role '{name}' not found.",
            exit_code=ExitCode.NOT_FOUND,
            hint="Run 'weaviatectl role list' to see existing roles.",
        )
    definition = cast("NativeRole", res.json())
    return definition if raw else _project(definition)


def _read_role_list(
    client: WeaviateClient,
    path: str,
    *,
    full_roles: bool = False,
    own_info: bool = False,
) -> list[GroupedRole]:
    res = executor.result(
        client._connection.get(
            path=path,
            params={"includeFullRoles": True} if full_roles else {},
            status_codes=_ExpectedStatusCodes(ok_in=[200], error="List roles"),
        )
    )
    roles = (
        cast("_OwnInfo", res.json())["roles"]
        if own_info
        else cast("list[NativeRole]", res.json())
    )
    return [_project(role) for role in roles]


def group_role_inventory(client: WeaviateClient, group_id: str) -> list[GroupedRole]:
    """Read full definitions visible via the OIDC group's assignment endpoint."""
    return _read_role_list(
        client, f"/authz/groups/{quote(group_id, safe='')}/roles/oidc", full_roles=True
    )


def list_roles(
    client: WeaviateClient, *, mine: bool, user_name: str | None, user_type: str
) -> list[GroupedRole]:
    """Read visible role definitions from the selected inventory without separate role lookups."""
    if mine:
        return _read_role_list(client, "/users/own-info", own_info=True)
    if user_name is None:
        return _read_role_list(client, "/authz/roles")
    path = f"/authz/users/{quote(user_name, safe='')}/roles/{user_type}"
    return _read_role_list(client, path, full_roles=True)
