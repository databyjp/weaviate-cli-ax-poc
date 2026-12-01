import json
from functools import cache
from importlib.resources import files

import semver

from weaviate_cli.errors import CLIError, ExitCode


@cache
def tested_server_versions() -> tuple[str, ...]:
    """Return the exact CI server pins, from oldest to newest."""
    try:
        return tuple(
            json.loads(
                files("weaviate_cli").joinpath("server_versions.json").read_text()
            )
        )
    except (OSError, ValueError) as exc:
        raise CLIError(
            "INVALID_INSTALLATION",
            "Cannot load the packaged server compatibility matrix.",
        ) from exc


def compatibility_warning(version: object) -> str | None:
    """Warn outside the tested minor window; an unknown version is not an old one."""
    if not isinstance(version, str) or not semver.Version.is_valid(version):
        return None
    pins = tested_server_versions()
    minor = semver.Version.parse(version).to_tuple()[:2]
    low, high = (
        semver.Version.parse(pin).to_tuple()[:2] for pin in (pins[0], pins[-1])
    )
    if low <= minor <= high:
        return None
    hint = (
        "Consider upgrading Weaviate."
        if minor < low
        else "Check for a newer weaviatectl release."
    )
    return (
        f"This CLI is tested against Weaviate {low[0]}.{low[1]}.x through {high[0]}.{high[1]}.x. "
        f"This cluster is running {version}, so some commands may behave differently. {hint}"
    )


def connected_server_warning(client) -> str | None:
    """Use the SDK handshake's cached version without another metadata request."""
    return compatibility_warning(
        getattr(getattr(client, "_connection", None), "server_version", None)
    )


def require_server_version(client, minimum: str, feature: str) -> None:
    """Reject a request when metadata cannot establish the required GA server version."""
    version = client.get_meta().get("version")
    if not isinstance(version, str) or not semver.Version.is_valid(version):
        raise CLIError(
            "UNKNOWN_SERVER_VERSION",
            f"Cannot verify that {feature} is supported: server version unavailable.",
        )
    if is_version_older_than(version, minimum):
        raise CLIError(
            "UNSUPPORTED_SERVER_VERSION",
            f"{feature} requires Weaviate {minimum} or later; the server reports {version}.",
            exit_code=ExitCode.USAGE,
        )


def older_than_version(client, minimum_version):
    client_version = client.get_meta()["version"]
    if "-" in client_version:
        client_version = client_version.split("-")[0]
    return is_version_older_than(client_version, minimum_version)


def is_version_older_than(version, check_version):
    return (
        semver.Version.compare(
            semver.Version.parse(version), semver.Version.parse(check_version)
        )
        < 0
    )
