import subprocess
import sys

import pytest

from weaviate_cli.config.resolve import resolve_connection
from weaviate_cli.errors import CLIError


@pytest.mark.parametrize(
    "tier, source, host",
    [
        (0, "default_localhost", "localhost"),
        (1, "default_config", "default.test"),
        (2, "config_file", "profile.test"),
        (3, "env", "env.test"),
        (4, "env_file", "file.test"),
        (5, "flag", "flag.test"),
    ],
)
def test_highest_supplied_layer_wins(tier, source, host):
    conn = resolve_connection(
        default_config_values={"host": "https://default.test"} if tier >= 1 else None,
        config_file_values={"host": "https://profile.test"} if tier >= 2 else None,
        env={"WEAVIATE_URL": "https://env.test", "WEAVIATE_API_KEY": "ambient"}
        if tier >= 3
        else {},
        env_file_values={"WEAVIATE_URL": "https://file.test"} if tier >= 4 else None,
        url="https://flag.test" if tier >= 5 else None,
    )
    assert (conn.source, conn.rest.host, conn.grpc.host) == (source, host, host)
    assert conn.get_api_key() == ("ambient" if tier == 3 else None)


@pytest.mark.parametrize(
    "override", [{"url": "https://another.test"}, {"grpc_url": "grpcs://another.test"}]
)
def test_replacing_either_peer_discards_credentials_without_changing_profile(override):
    profile = {
        "host": "https://saved.test",
        "auth": {"type": "api_key", "api_key": "saved"},
        "headers": {"X-Key": "private"},
    }
    conn = resolve_connection(config_file_values=profile, env={}, **override)
    assert conn.get_api_key() is None and "headers" not in conn.config
    assert (
        profile["headers"] == {"X-Key": "private"}
        and profile["auth"]["api_key"] == "saved"
    )


@pytest.mark.parametrize(
    "rest,grpc",
    [
        ("http://public.test", "grpcs://secure.test"),
        ("https://secure.test", "grpc://public.test"),
    ],
)
def test_headers_require_tls_on_both_non_loopback_endpoints(rest, grpc):
    with pytest.raises(CLIError) as exc:
        resolve_connection(
            config_file_values={
                "host": rest,
                "grpc_host": grpc,
                "headers": {"X-Key": "private"},
            },
            env={},
        )
    assert exc.value.code == "INSECURE_CREDENTIAL_TRANSPORT"


def test_resolving_does_not_import_click_or_sdk():
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from weaviate_cli.config.resolve import resolve_connection; import sys; resolve_connection(env={}); assert not {'click','weaviate'}.intersection(sys.modules)",
        ],
        check=True,
    )
