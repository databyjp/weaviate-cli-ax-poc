"""Read role definitions without dropping permissions unknown to the pinned SDK."""

import json
from typing import Any
from urllib.parse import quote

from weaviate import WeaviateClient
from weaviate.connect import executor
from weaviate.connect.v4 import _ExpectedStatusCodes

from weaviate_cli.errors import CLIError, ExitCode


def _project(role: dict[str, Any]) -> dict:
    # Keep the CLI's grouped actions, but group only identical server scopes.
    groups: dict[str, dict[str, dict]] = {}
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
            dict(scope[family])
            if set(scope) == {family} and isinstance(scope[family], dict)
            else scope
        )
        if family == "groups" and "groupType" in fields:
            fields["group_type"] = fields.pop("groupType")
        key = json.dumps(fields, sort_keys=True)
        entries = groups.setdefault(family, {})
        entries.setdefault(key, {**fields, "actions": []})["actions"].append(action)
    return {
        "name": role["name"],
        "permissions": {
            family: list(entries.values()) for family, entries in groups.items()
        },
    }


def get_role(client: WeaviateClient, name: str, *, raw: bool = False) -> dict:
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
    definition = res.json()
    return definition if raw else _project(definition)


def _read_role_list(
    client: WeaviateClient,
    path: str,
    *,
    full_roles: bool = False,
    own_info: bool = False,
) -> list[dict]:
    res = executor.result(
        client._connection.get(
            path=path,
            params={"includeFullRoles": True} if full_roles else {},
            status_codes=_ExpectedStatusCodes(ok_in=[200], error="List roles"),
        )
    )
    data = res.json()
    return [_project(role) for role in (data["roles"] if own_info else data)]


def group_role_inventory(client: WeaviateClient, group_id: str) -> list[dict]:
    """Read full definitions visible via the OIDC group's assignment endpoint."""
    return _read_role_list(
        client, f"/authz/groups/{quote(group_id, safe='')}/roles/oidc", full_roles=True
    )


def list_roles(
    client: WeaviateClient, *, mine: bool, user_name: str | None, user_type: str
) -> list[dict]:
    """Read visible role definitions from the selected inventory without separate role lookups."""
    if mine:
        return _read_role_list(client, "/users/own-info", own_info=True)
    if user_name is None:
        return _read_role_list(client, "/authz/roles")
    path = f"/authz/users/{quote(user_name, safe='')}/roles/{user_type}"
    return _read_role_list(client, path, full_roles=True)
