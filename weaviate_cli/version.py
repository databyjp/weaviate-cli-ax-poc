import json
from functools import cache
from importlib.resources import files

import semver

from weaviate_cli.errors import CLIError, ExitCode

MIN_WEAVIATE_VERSION = "1.41.0"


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


def newer_server_warning(version: object) -> str | None:
    """Warn only when the server is from a newer minor series than the CI pin."""
    if not isinstance(version, str) or not semver.Version.is_valid(version):
        return None
    tested = semver.Version.parse(tested_server_versions()[-1])
    if semver.Version.parse(version).to_tuple()[:2] <= (tested.major, tested.minor):
        return None
    return (
        f"This CLI is tested against Weaviate {tested.major}.{tested.minor}.x; "
        f"the cluster is running {version}. Check for a newer weaviatectl release."
    )


def ensure_supported_server_version(client: object) -> str:
    """Verify the SDK handshake version meets MIN_WEAVIATE_VERSION without another request."""
    version = getattr(getattr(client, "_connection", None), "server_version", None)
    if not isinstance(version, str) or not semver.Version.is_valid(version):
        raise CLIError(
            "UNKNOWN_SERVER_VERSION",
            f"This CLI requires Weaviate {MIN_WEAVIATE_VERSION} or later. "
            "Could not determine the server version.",
            exit_code=ExitCode.RUNTIME,
            hint="Check that the cluster's /v1/meta endpoint reports a valid version.",
        )
    if semver.Version.parse(version) < semver.Version.parse(MIN_WEAVIATE_VERSION):
        raise CLIError(
            "UNSUPPORTED_SERVER_VERSION",
            f"This CLI requires Weaviate {MIN_WEAVIATE_VERSION} or later. "
            f"The server reports {version}.",
            exit_code=ExitCode.USAGE,
            hint=f"Upgrade Weaviate to {MIN_WEAVIATE_VERSION} or later.",
        )
    return version
