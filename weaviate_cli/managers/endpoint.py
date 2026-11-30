"""Parse CLI and profile connection endpoints without importing the SDK."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from weaviate_cli.errors import CLIError, ExitCode

_CLOUD_SUFFIXES = (".weaviate.cloud", ".weaviate.network")


@dataclass(frozen=True)
class Endpoint:
    """A validated connection target shared by CLI diagnostics and SDK connections."""

    host: str
    port: int
    secure: bool
    url: str
    path: str

    @property
    def origin(self) -> tuple[bool, str, int]:
        return self.secure, self.host, self.port

    @property
    def cloud(self) -> bool:
        return self.host.endswith(_CLOUD_SUFFIXES)


def _invalid(message: str) -> CLIError:
    # Endpoint strings can contain secrets. Diagnose the syntax, not the value.
    return CLIError(code="INVALID_ENDPOINT", message=message, exit_code=ExitCode.USAGE)


def _split_endpoint(value: object, *, grpc: bool) -> tuple[str, str, int | None, str]:
    invalid = _invalid(
        "Expected a host, host:port, or URL with a valid port. Bracket IPv6 addresses."
    )
    if (
        not isinstance(value, str)
        or not value
        or any(c.isspace() or ord(c) < 32 or c == "\\" for c in value)
    ):
        raise invalid
    if any(c in value for c in "@?#"):
        raise _invalid(
            "Connection endpoints cannot contain userinfo, queries, or fragments."
        )
    has_scheme = "://" in value
    try:
        parsed = urlsplit(value if has_scheme else "//" + value)
        host, inline_port = parsed.hostname, parsed.port
    except ValueError:
        raise invalid from None
    schemes = ("http", "https", "grpc", "grpcs") if grpc else ("http", "https")
    path = parsed.path.rstrip("/")
    if (
        not host
        or (parsed.netloc.startswith("[") and ":" not in host)
        or (has_scheme and parsed.scheme not in schemes)
        or ((not has_scheme or grpc) and path)
        or not re.fullmatch(r"(?:\[[^\]]+\]|[\w.-]+)(?::[0-9]+)?", parsed.netloc)
    ):
        raise invalid
    return parsed.scheme, host, inline_port, path


def _explicit_port(inline: int | None, configured: object) -> int | None:
    port = inline
    if configured is not None:
        if not isinstance(configured, (str, int)) or not re.fullmatch(
            r"[0-9]{1,5}", str(configured)
        ):
            raise _invalid("Connection ports must be integers from 1 to 65535.")
        port = int(configured)
        if inline is not None and inline != port:
            raise _invalid(
                "The port in the endpoint conflicts with the separate port field."
            )
    if port is not None and not 1 <= port <= 65535:
        raise _invalid("Connection ports must be integers from 1 to 65535.")
    return port


def parse_endpoint(
    value: object,
    *,
    configured_port: object = None,
    grpc: bool = False,
    default_secure: bool = False,
) -> Endpoint:
    """Resolve a host, host:port, or URL; two explicit ports must agree."""
    scheme, host, inline_port, path = _split_endpoint(value, grpc=grpc)
    port = _explicit_port(inline_port, configured_port)
    if scheme:
        secure = scheme in ("https", "grpcs")
    else:
        secure = port == 443 or default_secure or host.endswith(_CLOUD_SUFFIXES)
    if host.endswith(_CLOUD_SUFFIXES) and not secure:
        raise _invalid("Weaviate Cloud endpoints require TLS.")
    if port is None:
        if scheme:
            port = {"http": 80, "https": 443, "grpc": 50051, "grpcs": 443}[scheme]
        else:
            port = 443 if secure else (50051 if grpc else 8080)
    authority = f"[{host}]" if ":" in host else host
    if inline_port is not None or port != (443 if secure else 80):
        authority += f":{port}"
    return Endpoint(
        host, port, secure, f"{'https' if secure else 'http'}://{authority}{path}", path
    )
