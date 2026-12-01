"""Translate collection update flags and validated JSON patches to SDK object TTL updates."""

from typing import Any

from weaviate.classes.config import ObjectTTLConfigUpdate

from weaviate_cli.errors import CLIError, ExitCode


def _sdk_ttl_update(
    delete_on: str | None,
    *,
    seconds: int | None = None,
    filter_expired: bool | None = None,
) -> ObjectTTLConfigUpdate:
    if delete_on is None:
        return ObjectTTLConfigUpdate(enabled=False)
    return ObjectTTLConfigUpdate(
        enabled=True,
        deleteOn=delete_on,
        defaultTtl=seconds,
        filterExpiredObjects=filter_expired,
    )


def ttl_patch_from_flags(
    mode: str,
    *,
    seconds: int | None,
    property_name: str | None,
    filter_expired: bool | None,
) -> dict[str, Any] | None:
    """Without a duration, leave TTL unchanged unless the mode is 'disable'."""
    if mode not in ("property", "disable") and property_name is not None:
        raise CLIError(
            code="INVALID_TTL_CONFIG",
            message="--object-ttl-property-name is only valid when --object-ttl-type is 'property'.",
            exit_code=ExitCode.USAGE,
        )
    if mode == "disable":
        return {"enabled": False}
    if seconds is None:
        return None

    if mode == "property":
        if not property_name:
            raise CLIError(
                code="INVALID_TTL_CONFIG",
                message="--object-ttl-property-name is required when --object-ttl-type is 'property'.",
                exit_code=ExitCode.USAGE,
            )
        delete_on = property_name
    elif mode == "create":
        delete_on = "_creationTimeUnix"
    elif mode == "update":
        delete_on = "_lastUpdateTimeUnix"
    else:
        return None
    patch: dict[str, Any] = {
        "enabled": True,
        "deleteOn": delete_on,
        "defaultTtl": seconds,
    }
    if filter_expired is not None:
        patch["filterExpiredObjects"] = filter_expired
    return patch


def ttl_from_patch(patch: dict[str, Any]) -> ObjectTTLConfigUpdate:
    """Preserve the patch's deleteOn verbatim: even 'create' can be a date property name."""
    if patch.get("enabled") is False:
        return _sdk_ttl_update(None)
    delete_on = patch.get("deleteOn")
    if not isinstance(delete_on, str) or not delete_on:
        raise CLIError(
            code="INVALID_TTL_CONFIG",
            message="objectTtlConfig requires 'enabled: false' or a valid 'deleteOn' target ('_creationTimeUnix', '_lastUpdateTimeUnix', or a date property name).",
            exit_code=ExitCode.USAGE,
        )
    return _sdk_ttl_update(
        delete_on,
        seconds=patch.get("defaultTtl"),
        filter_expired=patch.get("filterExpiredObjects"),
    )
