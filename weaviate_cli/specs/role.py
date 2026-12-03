"""Read native RBAC JSON without translating permission actions or scopes."""

import json
from pathlib import Path
from typing import Any

from weaviate_cli.errors import CLIError, ExitCode

# Check field placement, not the server's permission values or patterns. Weaviate
# can ignore a misspelled scope key and apply a wildcard instead.
_SCOPE_FIELDS = {
    "aliases": {"alias", "collection"},
    "backups": {"collection"},
    "collections": {"collection"},
    "data": {"collection", "tenant", "object"},
    "groups": {"group", "grouptype"},
    "namespaces": {"namespace"},
    "nodes": {"collection", "verbosity"},
    "replicate": {"collection", "shard"},
    "roles": {"role", "scope"},
    "tenants": {"collection", "tenant"},
    "users": {"users"},
}
_UNSCOPED_FAMILIES = {"cluster", "mcp"}
_ROLE_FIELDS = {"name", "permissions"}
_PERMISSION_FIELDS = {*_SCOPE_FIELDS, "action"}
_RESOURCE_SELECTORS = {
    "alias",
    "collection",
    "group",
    "namespace",
    "role",
    "shard",
    "tenant",
    "users",
}


def _invalid(message: str) -> CLIError:
    return CLIError("INVALID_ROLE_INPUT", message, exit_code=ExitCode.USAGE)


def _read_json(path: Path | None, raw: str | None, option: str) -> Any:
    if (path is None) == (raw is None):
        raise CLIError(
            "INVALID_OPTIONS",
            f"Specify exactly one of --{option}-file or --{option}-json.",
            exit_code=ExitCode.USAGE,
        )
    if path is not None:
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise _invalid(f"Could not read '{path}': {exc}") from exc
    assert raw is not None

    def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        # Exact duplicate keys cannot survive decoding and re-encoding.
        document: dict[str, Any] = {}
        for key, value in pairs:
            if key in document:
                raise _invalid(f"JSON field {key!r} is specified more than once.")
            document[key] = value
        return document

    def invalid_constant(token: str) -> None:
        raise _invalid(f"Invalid JSON number {token}.")

    try:
        return json.loads(
            raw, object_pairs_hook=unique_keys, parse_constant=invalid_constant
        )
    except json.JSONDecodeError as exc:
        raise _invalid(
            f"Invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}."
        ) from exc


def _field(document: dict[str, Any], field: str) -> Any:
    return next(
        (value for key, value in document.items() if key.casefold() == field), None
    )


def _inspect_field_names(
    document: dict[str, Any], fields: set[str], *, prefix: str, unknown: list[str]
) -> None:
    # Go binds recognized REST fields case-insensitively. Unknown extension
    # objects have no known decoding rules, so their contents stay opaque.
    seen = set()
    for key in document:
        matched = key.casefold()
        path = f"{prefix}{key}"
        if matched not in fields:
            unknown.append(path)
        elif matched in seen:
            raise _invalid(f"JSON field {path!r} is specified more than once.")
        else:
            seen.add(matched)


def _unknown_field_warnings(paths: list[str], allow_unknown_fields: bool) -> list[str]:
    if not paths:
        return []
    fields = ", ".join(repr(path) for path in paths)
    if not allow_unknown_fields:
        raise CLIError(
            "UNKNOWN_ROLE_FIELDS",
            f"Unknown RBAC fields: {fields}.",
            exit_code=ExitCode.USAGE,
            hint="Correct the fields or pass --allow-unknown-fields if your server supports them.",
        )
    return [
        f"Allowing unknown RBAC fields: {fields}. If Weaviate ignores a scope field, it may apply a broader scope."
    ]


def permission_action(permission: dict[str, Any]) -> str:
    """Read the action from a locally validated permission object."""
    action = _field(permission, "action")
    if not isinstance(action, str) or not action.strip():
        raise _invalid("Permission 'action' must be a non-empty string.")
    return action


def _inspect_scope(
    path: str, block: str, scope: Any, fields: set[str], *, unknown: list[str]
) -> None:
    if scope is None:
        return
    if not isinstance(scope, dict):
        raise _invalid(f"{path} must be a JSON object or null.")
    _inspect_field_names(scope, fields, prefix=f"{path}.", unknown=unknown)
    selectors = fields & _RESOURCE_SELECTORS
    for key, value in scope.items():
        if key.casefold() in selectors and value == "":
            raise _invalid(f"{path}.{key} cannot be empty; use '*' explicitly for all.")

    # Weaviate reads roles.scope only when roles.role is present.
    if (
        block == "roles"
        and _field(scope, "scope") is not None
        and _field(scope, "role") is None
    ):
        raise _invalid(
            f"{path}.role is required when specifying scope; use '*' explicitly for all roles."
        )

    # These known fields do not narrow the grant on supported servers. Accept
    # the unrestricted forms, including the legacy object wildcard in exports.
    if block == "data" and _field(scope, "object") not in (None, "*"):
        raise _invalid(f"{path}.object cannot restrict a data permission.")
    if (
        block == "nodes"
        and _field(scope, "verbosity") in (None, "minimal")
        and _field(scope, "collection") not in (None, "*")
    ):
        raise _invalid(f"{path}.collection cannot restrict minimal node permissions.")


def _inspect_permissions(value: Any, *, unknown: list[str]) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise _invalid("Permissions must be a JSON array of objects.")
    for index, permission in enumerate(value):
        path = f"permissions[{index}]"
        if not isinstance(permission, dict):
            raise _invalid(f"{path} must be a JSON object.")
        _inspect_field_names(
            permission, _PERMISSION_FIELDS, prefix=f"{path}.", unknown=unknown
        )
        action = permission_action(permission)
        family = action.rsplit("_", 1)[-1]
        for key, scope in permission.items():
            block = key.casefold()
            fields = _SCOPE_FIELDS.get(block)
            if fields is None:
                continue
            if (
                family in _SCOPE_FIELDS or family in _UNSCOPED_FAMILIES
            ) and block != family:
                raise _invalid(f"{path}.{key} does not scope action {action!r}.")
            _inspect_scope(f"{path}.{key}", block, scope, fields, unknown=unknown)
        if action == "manage_namespaces":
            scope = _field(permission, "namespaces")
            namespace = _field(scope, "namespace") if isinstance(scope, dict) else None
            if not isinstance(namespace, str) or not namespace.strip():
                raise _invalid(
                    f"{path}.namespaces.namespace must name a namespace; use '*' explicitly for all."
                )
    return value


def load_role_definition(
    definition_file: Path | None,
    definition_json: str | None,
    *,
    allow_unknown_fields: bool,
) -> tuple[dict[str, Any], str, list[dict[str, Any]], list[str]]:
    """Return the unchanged role definition, its name and permissions, and admission warnings."""
    definition = _read_json(definition_file, definition_json, "definition")
    if not isinstance(definition, dict):
        raise _invalid("Role definition must be a JSON object.")
    unknown: list[str] = []
    _inspect_field_names(definition, _ROLE_FIELDS, prefix="", unknown=unknown)
    name = _field(definition, "name")
    if not isinstance(name, str) or not name.strip():
        raise _invalid("Role definition 'name' must be a non-empty string.")
    permissions = _inspect_permissions(
        _field(definition, "permissions"), unknown=unknown
    )
    return (
        definition,
        name,
        permissions,
        _unknown_field_warnings(unknown, allow_unknown_fields),
    )


def load_permissions(
    permissions_file: Path | None,
    permissions_json: str | None,
    *,
    allow_unknown_fields: bool,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return a nonempty native permission array and any admission warnings."""
    unknown: list[str] = []
    permissions = _inspect_permissions(
        _read_json(permissions_file, permissions_json, "permissions"), unknown=unknown
    )
    if not permissions:
        raise _invalid("Supply at least one permission.")
    return permissions, _unknown_field_warnings(unknown, allow_unknown_fields)
