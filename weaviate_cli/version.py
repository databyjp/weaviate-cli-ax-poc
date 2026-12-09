import json
import re
from functools import cache
from importlib.resources import files

import semver

from weaviate_cli.error_types import CLIError, ExitCode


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


def minimum_server_version() -> str:
    """Return the oldest supported minor series in major.minor.0 form."""
    pin = semver.Version.parse(tested_server_versions()[0])
    return f"{pin.major}.{pin.minor}.0"


def unsupported_server_error(version: str | None) -> CLIError:
    minimum = minimum_server_version()
    details = {"minimum_server_version": minimum}
    if version is not None:
        details["server_version"] = version
    server = f"Weaviate {version}" if version is not None else "This Weaviate server"
    return CLIError(
        "UNSUPPORTED_SERVER_VERSION",
        f"{server} is not supported. weaviatectl requires Weaviate {minimum} or later.",
        exit_code=ExitCode.CONNECTIVITY,
        hint=f"Upgrade your Weaviate cluster to {minimum} or later.",
        details=details,
    )


_SDK_UNSUPPORTED_VERSION = re.compile(
    r"Weaviate version (\S+) is not supported", re.IGNORECASE
)


def unsupported_startup_error(exc: Exception) -> CLIError | None:
    """Map the SDK's startup refusal of an old server to the CLI's own floor."""
    match = _SDK_UNSUPPORTED_VERSION.search(str(exc))
    if match is None:
        return None
    return unsupported_server_error(match.group(1).rstrip(".,"))


def check_server_version(version: object) -> str | None:
    """Refuse servers below the supported minor; warn on newer, untested minors.

    Prereleases belong to their major.minor series, just as they do in the
    SDK's cached handshake version, which omits prerelease suffixes.
    An unknown or unparsable version is not treated as an old one. The SDK
    reports an empty server version as "0.0.0".
    """
    if (
        not isinstance(version, str)
        or version == "0.0.0"
        or not semver.Version.is_valid(version)
    ):
        return None
    parsed = semver.Version.parse(version)
    pins = tested_server_versions()
    low = semver.Version.parse(pins[0])
    high = semver.Version.parse(pins[-1])
    series = (parsed.major, parsed.minor)
    if series < (low.major, low.minor):
        raise unsupported_server_error(version)
    if series > (high.major, high.minor):
        return (
            f"This CLI is tested against Weaviate {high.major}.{high.minor}.x. "
            f"This cluster is running {version}, so some commands may behave "
            "differently. Check for a newer weaviatectl release."
        )
    return None


def check_connected_server_version(client: object) -> str | None:
    """Use the SDK handshake's cached version without another metadata request."""
    return check_server_version(
        getattr(getattr(client, "_connection", None), "server_version", None)
    )
