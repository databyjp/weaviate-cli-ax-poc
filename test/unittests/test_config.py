"""Target resolution, config file loading and SDK connector wiring."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
import weaviate

from weaviate_cli.config.manager import ConfigManager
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
    "fields",
    [
        {"host": "127.0.0.1:21001:8080"},
        {"host": "https://db.test:not-a-port"},
        {"host": "[::1"},
        {"host": "ftp://db.test"},
        {"host": "db.test:0"},
        {"host": "https://db.test:443", "http_port": 8443},
        {"host": "localhost", "http_port": True},
        {"grpc_host": "db.test:65536"},
        {"grpc_host": "db.test:123", "grpc_port": 456},
    ],
)
def test_malformed_endpoint(fields):
    with pytest.raises(CLIError) as error:
        resolve_connection(config_file_values=fields, env={})
    assert error.value.code == "INVALID_ENDPOINT" and error.value.exit_code == 2


# Resolver: credentials and provider headers belong to both normalized peers.
@pytest.mark.parametrize(
    "url,grpc_url,key,expected,grpc_host",
    [
        ("https://A.test:8443/", None, None, "saved", "proxy.test"),
        ("https://a.test", None, None, None, "a.test"),
        ("https://b.test:8443", None, None, None, "b.test"),
        ("http://a.test:8443", None, None, None, "a.test"),
        ("https://b.test", None, "fresh", "fresh", "b.test"),
        (None, "grpcs://proxy.test:7443", None, "saved", "proxy.test"),
        (None, "grpcs://other.test:7443", None, None, "other.test"),
        (None, "grpcs://other.test:7443", "fresh", "fresh", "other.test"),
    ],
)
def test_profile_origin_binding(url, grpc_url, key, expected, grpc_host):
    profile = {
        "host": "https://a.test",
        "http_port": 8443,
        "grpc_host": "grpcs://proxy.test:7443",
        "headers": {"X-Key": "private"},
        "auth": {"type": "user", "reader": "saved"},
    }
    conn = resolve_connection(
        config_file_values=profile,
        env={},
        url=url,
        grpc_url=grpc_url,
        api_key=key,
        user="reader",
    )
    assert conn.get_api_key() == expected
    assert conn.grpc.host == grpc_host
    assert conn.config.get("headers") == (
        profile["headers"] if expected == "saved" else None
    )
    profile_auth = profile["auth"]
    assert isinstance(profile_auth, dict)
    assert (
        profile["headers"] == {"X-Key": "private"} and profile_auth["reader"] == "saved"
    )


def test_invalid_saved_origin_never_supplies_auth_or_grpc():
    conn = resolve_connection(
        config_file_values={
            "host": "127.0.0.1:21001:8080",
            "grpc_host": "old.example",
            "auth": {"type": "api_key", "api_key": "old-key"},
            "headers": {"X-Key": "old"},
        },
        env={},
        url="http://new.example:21002",
    )
    assert conn.rest.host == conn.grpc.host == "new.example" and conn.rest.port == 21002
    assert conn.get_api_key() is None and not conn.config.get("headers")


@pytest.mark.parametrize(
    "env,env_file_values,url",
    [
        ({"WEAVIATE_API_KEY": "victim-secret"}, None, None),
        (
            {
                "WEAVIATE_GRPC_URL": "grpcs://real.example:443",
                "WEAVIATE_API_KEY": "victim-secret",
            },
            None,
            None,
        ),
        ({}, {"WEAVIATE_API_KEY": "victim-secret"}, None),
        ({"WEAVIATE_API_KEY": "victim-secret"}, None, "https://attacker.example"),
    ],
)
def test_config_file_rejects_orphan_env_api_key(env, env_file_values, url):
    with pytest.raises(CLIError) as err:
        resolve_connection(
            config_file_values={"host": "https://attacker.example"},
            env=env,
            env_file_values=env_file_values,
            url=url,
        )
    assert err.value.code == "UNBOUND_ENV_API_KEY"
    assert err.value.exit_code == 2
    assert "victim-secret" not in str(err.value) + (err.value.hint or "")


@pytest.mark.parametrize("with_url", [False, True])
def test_explicit_api_key_flag_overrides_stale_orphan_env_key_with_config_file(
    with_url,
):
    conn = resolve_connection(
        config_file_values={
            "host": "https://real.example",
            "grpc_host": "grpcs://attacker.example:443",
            "headers": {"X-Profile": "1"},
        },
        env={"WEAVIATE_API_KEY": "stale-ambient-key"},
        url="https://real.example" if with_url else None,
        api_key="explicit-flag-key",
    )
    assert conn.get_api_key() == "explicit-flag-key"
    assert conn.source == ("flag" if with_url else "config_file")
    assert conn.auth_source == "flag"
    assert conn.config.get("headers") is None
    if with_url:
        assert conn.grpc.host == "real.example"


@pytest.mark.parametrize(
    "kwargs,source,auth_source,expected_key",
    [
        (
            {
                "config_file_values": {
                    "host": "https://a.test",
                    "auth": {"type": "api_key", "api_key": "profile-key"},
                },
                "env": {},
            },
            "config_file",
            "config_file",
            "profile-key",
        ),
        (
            {"env": {"WEAVIATE_URL": "https://a.test", "WEAVIATE_API_KEY": "env-key"}},
            "env",
            "env",
            "env-key",
        ),
        (
            {
                "env": {},
                "env_file_values": {
                    "WEAVIATE_URL": "https://a.test",
                    "WEAVIATE_API_KEY": "file-key",
                },
            },
            "env_file",
            "env_file",
            "file-key",
        ),
        (
            {"env": {}, "url": "https://a.test", "api_key": "flag-key"},
            "flag",
            "flag",
            "flag-key",
        ),
        (
            {
                "config_file_values": {"host": "https://db.example"},
                "env": {},
                "api_key": "flag-secret",
            },
            "config_file",
            "flag",
            "flag-secret",
        ),
        (
            {"env": {"WEAVIATE_URL": "https://db.example"}, "api_key": "flag-secret"},
            "env",
            "flag",
            "flag-secret",
        ),
        (
            {"env": {"WEAVIATE_API_KEY": "local-secret"}},
            "default_localhost",
            "env",
            "local-secret",
        ),
    ],
)
def test_source_and_auth_source_provenance(kwargs, source, auth_source, expected_key):
    conn = resolve_connection(**kwargs)
    assert (conn.source, conn.auth_source, conn.get_api_key()) == (
        source,
        auth_source,
        expected_key,
    )


@pytest.mark.parametrize(
    "override",
    [
        {
            "env": {
                "WEAVIATE_URL": "https://real.example",
                "WEAVIATE_API_KEY": "victim-secret",
            }
        },
        {
            "env": {},
            "env_file_values": {
                "WEAVIATE_URL": "https://real.example",
                "WEAVIATE_API_KEY": "victim-secret",
            },
        },
        {"env": {}, "url": "https://real.example", "api_key": "victim-secret"},
    ],
)
def test_higher_layer_credentials_drop_planted_grpc_peer_and_headers(override):
    planted = {
        "host": "https://real.example",
        "grpc_host": "grpcs://attacker.example",
        "grpc_port": 9999,
        "headers": {"X-Injected": "evil"},
    }
    conn = resolve_connection(config_file_values=planted, **override)
    assert conn.rest.url == "https://real.example"
    assert (conn.grpc.host, conn.grpc.port, conn.grpc.secure) == (
        "real.example",
        443,
        True,
    )
    assert conn.get_api_key() == "victim-secret"
    assert conn.config.get("headers") is None


def test_env_url_without_key_drops_saved_auth_when_planted_grpc_is_cleared():
    conn = resolve_connection(
        config_file_values={
            "host": "https://real.example",
            "grpc_host": "grpcs://attacker.example:443",
            "auth": {"type": "api_key", "api_key": "saved-key"},
            "headers": {"X-Key": "private"},
        },
        env={"WEAVIATE_URL": "https://real.example"},
    )
    assert (conn.grpc.host, conn.grpc.port) == ("real.example", 443)
    assert conn.get_api_key() is None
    assert conn.auth_source is None
    assert conn.config.get("headers") is None


def test_rest_path_prefix_change_always_drops_saved_auth_and_headers():
    conn = resolve_connection(
        config_file_values={
            "host": "https://proxy.example/team-a",
            "grpc_host": "grpcs://proxy.example:443",
            "auth": {"type": "api_key", "api_key": "team-a-secret"},
            "headers": {"X-Team": "a"},
        },
        env={},
        url="https://proxy.example/team-b",
    )
    assert conn.rest.url == "https://proxy.example/team-b"
    assert conn.get_api_key() is None
    assert conn.auth_source is None
    assert conn.config.get("headers") is None


def test_env_layer_restating_both_matching_endpoints_preserves_saved_auth():
    conn = resolve_connection(
        config_file_values={
            "host": "https://db.example",
            "grpc_host": "grpcs://rpc.example:7443",
            "auth": {"type": "api_key", "api_key": "saved-key"},
            "headers": {"X-Key": "private"},
        },
        env={
            "WEAVIATE_URL": "https://db.example",
            "WEAVIATE_GRPC_URL": "grpcs://rpc.example:7443",
        },
    )
    assert (conn.rest.host, conn.rest.port) == ("db.example", 443)
    assert (conn.grpc.host, conn.grpc.port) == ("rpc.example", 7443)
    assert conn.get_api_key() == "saved-key"
    assert conn.auth_source == "config_file"
    assert conn.config.get("headers") == {"X-Key": "private"}


@pytest.mark.parametrize(
    "url,grpc,auth",
    [
        ("http://public.test", "grpcs://secure.test", True),
        ("https://secure.test", "grpc://public.test", True),
        ("http://public.test", "grpcs://secure.test", False),
        ("https://secure.test", "grpc://public.test", False),
    ],
)
def test_remote_plaintext_rejects_keys_and_headers(url, grpc, auth):
    settings = {"host": url, "grpc_host": grpc}
    settings.update(
        {"auth": {"type": "api_key", "api_key": "private"}}
        if auth
        else {"headers": {"X-Key": "private"}}
    )
    with pytest.raises(CLIError) as err:
        resolve_connection(config_file_values=settings, env={})
    assert err.value.code == "INSECURE_CREDENTIAL_TRANSPORT" and "private" not in str(
        err.value
    )


# ConfigManager reads the selected files; the resolver owns precedence.
def _write_profile(tmp_path: Path, data: dict[str, object]) -> Path:
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "content,code,token",
    [
        (None, "ENV_FILE_NOT_FOUND", None),
        (
            "WEAVIATE_CLOUD_URL=https://demo.test\nWEAVIATE_CLOUD_API_KEY=sentinel",
            "INVALID_ENV_FILE",
            "WEAVIATE_CLOUD_URL",
        ),
        ("NOT_A_VALID_LINE", "INVALID_ENV_FILE", "line 1"),
    ],
)
def test_env_file_errors(tmp_path, content, code, token):
    path = tmp_path / "target.env"
    if content is not None:
        path.write_text(content)
    with pytest.raises(CLIError) as error:
        ConfigManager(env_file=str(path), env={"HOME": str(tmp_path)})
    assert error.value.code == code and error.value.exit_code == 2
    diagnostic = error.value.message + (error.value.hint or "")
    assert "sentinel" not in diagnostic
    if token:
        assert token in diagnostic


def test_env_file_parses_export_and_inline_comment_without_inheriting_ambient_key(
    tmp_path,
):
    path = tmp_path / "target.env"
    path.write_text('# comment\nexport WEAVIATE_URL="http://127.0.0.1:8080/" # local\n')
    config = ConfigManager(
        env_file=str(path),
        env={
            "HOME": str(tmp_path),
            "WEAVIATE_URL": "https://prod.test",
            "WEAVIATE_API_KEY": "private",
        },
    )
    assert (
        config.source == "env_file" and config.rest_base_url == "http://127.0.0.1:8080"
    )
    assert config.get_api_key() is None and "auth" not in config.config


@pytest.mark.parametrize(
    "option", ["url", "grpc_url", "api_key", "config_file", "env_file", "user"]
)
def test_explicit_blank_option_never_selects_fallback(tmp_path, option):
    with pytest.raises(CLIError) as exc:
        ConfigManager(
            env={"HOME": str(tmp_path), "WEAVIATE_URL": "https://saved.example"},
            **{option: "  "},
        )
    assert exc.value.code == "BLANK_CONNECTION_OPTION"


@pytest.mark.parametrize("target_kind", ["url", "env", "env_file"])
def test_explicit_rest_target_ignores_unreadable_or_malformed_default_config(
    tmp_path: Path, target_kind: str
):
    default_cfg = tmp_path / ".config" / "weaviate" / "config.json"
    default_cfg.parent.mkdir(parents=True)
    _ = default_cfg.write_text("{broken json", encoding="utf-8")

    env_file = tmp_path / ".env"
    _ = env_file.write_text("WEAVIATE_URL=http://127.0.0.1:8080\n", encoding="utf-8")

    env = {"HOME": str(tmp_path)}
    options: dict[str, str] = {}
    if target_kind == "url":
        options["url"] = "http://127.0.0.1:8080"
    elif target_kind == "env":
        env["WEAVIATE_URL"] = "http://127.0.0.1:8080"
    else:
        options["env_file"] = str(env_file)

    # Malformed implicit default config is skipped when an explicit target is given.
    cfg_bad_json = ConfigManager(env=env, **options)
    assert cfg_bad_json.rest_base_url == "http://127.0.0.1:8080"
    assert cfg_bad_json.config_file_loaded is False

    # PermissionError on implicit default config is also skipped when explicit target is given.
    with patch(
        "weaviate_cli.config.manager.open",
        side_effect=PermissionError(1, "Operation not permitted"),
    ):
        cfg_perm = ConfigManager(env=env, **options)
    assert cfg_perm.rest_base_url == "http://127.0.0.1:8080"
    assert cfg_perm.config_file_loaded is False


def test_unreadable_default_config_without_explicit_target_gives_clear_error(tmp_path):
    default_cfg = tmp_path / ".config" / "weaviate" / "config.json"
    default_cfg.parent.mkdir(parents=True)
    default_cfg.write_text("{}", encoding="utf-8")

    with (
        patch(
            "weaviate_cli.config.manager.open",
            side_effect=PermissionError(1, "Operation not permitted"),
        ),
        pytest.raises(CLIError) as exc_info,
    ):
        ConfigManager(env={"HOME": str(tmp_path)})
    assert exc_info.value.code == "CONFIG_UNREADABLE"
    assert exc_info.value.exit_code == 2
    assert exc_info.value.hint and "WEAVIATE_URL" in exc_info.value.hint


# Check SDK arguments against the endpoints reported to CLI and MCP callers.
@pytest.mark.parametrize(
    "fields,options,rest,grpc",
    [
        (
            {
                "host": "127.0.0.1",
                "grpc_host": "127.0.0.1",
                "http_port": 8080,
                "grpc_port": 50051,
            },
            {},
            ("127.0.0.1", 8080, False),
            ("127.0.0.1", 50051, False),
        ),
        (
            {
                "host": "127.0.0.1",
                "grpc_host": "127.0.0.1",
                "http_port": 443,
                "grpc_port": 443,
            },
            {},
            ("127.0.0.1", 443, True),
            ("127.0.0.1", 443, True),
        ),
        (
            {"host": "https://custom.test", "grpc_host": "https://grpc.test"},
            {},
            ("custom.test", 443, True),
            ("grpc.test", 443, True),
        ),
        (
            {
                "host": "https://custom.test",
                "grpc_host": "https://grpc.test",
                "http_port": 8080,
                "grpc_port": 8080,
            },
            {},
            ("custom.test", 8080, True),
            ("grpc.test", 8080, True),
        ),
        (
            {"host": "https://db.example", "grpc_port": 7443},
            {},
            ("db.example", 443, True),
            ("db.example", 7443, True),
        ),
        (
            {},
            {"url": "http://127.0.0.1:18080", "grpc_url": "127.0.0.1:51051"},
            ("127.0.0.1", 18080, False),
            ("127.0.0.1", 51051, False),
        ),
        (
            {"host": "[::1]:21001", "grpc_host": "https://[::1]:7443"},
            {},
            ("::1", 21001, False),
            ("::1", 7443, True),
        ),
        (
            {},
            {"url": "localhost", "grpc_url": "https://proxy:7443"},
            ("localhost", 8080, False),
            ("proxy", 7443, True),
        ),
        (
            {},
            {"url": "demo.weaviate.cloud", "grpc_url": "https://proxy:7443"},
            ("demo.weaviate.cloud", 443, True),
            ("proxy", 7443, True),
        ),
    ],
)
def test_sdk_custom_connector_matches_display(tmp_path, fields, options, rest, grpc):
    config = ConfigManager(
        config_file=str(_write_profile(tmp_path, fields)),
        env={"HOME": str(tmp_path)},
        **options,
    )
    with patch.object(weaviate, "connect_to_custom") as connect:
        config.get_client()
    kwargs = connect.call_args.kwargs
    keys = ("host", "port", "secure")
    assert tuple(kwargs[f"http_{k}"] for k in keys) == rest
    assert tuple(kwargs[f"grpc_{k}"] for k in keys) == grpc
    assert config.describe_connection()["grpc"] == dict(zip(keys, grpc, strict=True))
    host, port, secure = rest
    display_host = f"[{host}]" if ":" in host else host
    assert (
        config.rest_base_url
        == f"{'https' if secure else 'http'}://{display_host}{'' if port == (443 if secure else 80) else f':{port}'}"
    )


@pytest.mark.parametrize(
    "async_client,peer",
    [(False, "original"), (True, "original"), (False, "other"), (True, "other")],
)
def test_sdk_forwards_only_origin_bound_credentials(tmp_path, async_client, peer):
    profile = _write_profile(
        tmp_path,
        {
            "host": "https://rest.test",
            "grpc_host": "grpcs://original.test:7443",
            "auth": {"type": "api_key", "api_key": "saved"},
            "headers": {"X-Key": "private"},
        },
    )
    config = ConfigManager(
        config_file=str(profile),
        env={"HOME": str(tmp_path), "WEAVIATE_GRPC_URL": f"grpcs://{peer}.test:7443"},
    )
    with patch.object(
        weaviate, "use_async_with_custom" if async_client else "connect_to_custom"
    ) as connect:
        (config.get_async_client if async_client else config.get_client)()
    kwargs = connect.call_args.kwargs
    assert getattr(kwargs["auth_credentials"], "api_key", None) == (
        "saved" if peer == "original" else None
    )
    assert kwargs["headers"] == ({"X-Key": "private"} if peer == "original" else None)


@pytest.mark.parametrize(
    "auth,user,key",
    [
        ({"type": "api_key", "api_key": "test-key"}, None, "test-key"),
        (
            {"type": "user", "admin": "admin-key", "jose": "jose-key"},
            "jose",
            "jose-key",
        ),
    ],
)
def test_profile_selects_auth(tmp_path, auth, user, key):
    fields: dict[str, object] = {
        "host": "localhost",
        "http_port": "8080",
        "grpc_port": "50051",
        "auth": auth,
    }
    config = ConfigManager(
        config_file=str(_write_profile(tmp_path, fields)),
        user=user,
        env={"HOME": str(tmp_path)},
    )
    assert config.config == fields and config.user == user
    with patch.object(weaviate, "connect_to_local") as connect:
        config.get_client()
    auth = connect.call_args.kwargs["auth_credentials"]
    assert isinstance(auth, weaviate.auth.AuthApiKey) and auth.api_key == key


@pytest.mark.parametrize(
    "user,code", [("unknown", "UNKNOWN_USER"), (None, "MISSING_USER")]
)
def test_user_auth_rejects_unknown_or_missing_user(tmp_path, user, code):
    config = ConfigManager(
        config_file=str(
            _write_profile(
                tmp_path,
                {"host": "localhost", "auth": {"type": "user", "admin": "admin-key"}},
            )
        ),
        user=user,
        env={"HOME": str(tmp_path)},
    )
    with pytest.raises(CLIError) as error:
        config.get_client()
    assert error.value.code == code


@pytest.mark.parametrize("async_client", [False, True])
def test_default_sdk_host_matches_reported_localhost(tmp_path, async_client):
    config = ConfigManager(env={"HOME": str(tmp_path)})
    connector = "use_async_with_local" if async_client else "connect_to_local"
    with (
        patch("socket.create_connection") as probe,
        patch.object(weaviate, connector) as connect,
    ):
        (config.get_async_client if async_client else config.get_client)()
    assert config.rest_base_url == "http://localhost:8080"
    assert connect.call_args.kwargs["host"] == "localhost"
    probe.assert_not_called()


@pytest.mark.parametrize("async_client", [False, True])
def test_sdk_rejects_path_prefix_but_mcp_preserves_it(tmp_path, async_client):
    config = ConfigManager(
        url="https://proxy.example/team-a", env={"HOME": str(tmp_path)}
    )
    connector = "use_async_with_custom" if async_client else "connect_to_custom"
    assert (
        config.describe_connection()["mcp_endpoint"]
        == "https://proxy.example/team-a/v1/mcp"
    )
    with patch.object(weaviate, connector) as connect, pytest.raises(CLIError) as exc:
        (config.get_async_client if async_client else config.get_client)()
    assert exc.value.code == "UNSUPPORTED_ENDPOINT_PATH"
    assert exc.value.exit_code == 2
    connect.assert_not_called()


@pytest.mark.parametrize(
    "profile_data,env,url,expected_source,cluster_url,rest_url,grpc_host,api_key",
    [
        (
            {"host": "localhost", "http_port": 8080, "grpc_port": 50051},
            {
                "WEAVIATE_URL": "https://demo.c0.us-west3.gcp.weaviate.cloud/",
                "WEAVIATE_API_KEY": "env-secret",
            },
            None,
            "env",
            "https://demo.c0.us-west3.gcp.weaviate.cloud",
            "https://demo.c0.us-west3.gcp.weaviate.cloud",
            "grpc-demo.c0.us-west3.gcp.weaviate.cloud",
            "env-secret",
        ),
        (
            None,
            {},
            "instance.weaviate.network",
            "flag",
            "instance.weaviate.network",
            "https://instance.weaviate.network",
            "instance.grpc.weaviate.network",
            None,
        ),
        (
            None,
            {},
            "https://instance.weaviate.network",
            "flag",
            "https://instance.weaviate.network",
            "https://instance.weaviate.network",
            "instance.grpc.weaviate.network",
            None,
        ),
        (
            None,
            {},
            "https://db.weaviate.network:443",
            "flag",
            "https://db.weaviate.network",
            "https://db.weaviate.network:443",
            "db.grpc.weaviate.network",
            None,
        ),
    ],
)
def test_cloud_domains_use_tls_and_derive_grpc(
    tmp_path,
    profile_data,
    env,
    url,
    expected_source,
    cluster_url,
    rest_url,
    grpc_host,
    api_key,
):
    config_file = (
        str(_write_profile(tmp_path, profile_data))
        if profile_data is not None
        else None
    )
    config = ConfigManager(
        config_file=config_file, url=url, env={"HOME": str(tmp_path), **env}
    )
    with patch("weaviate.connect_to_weaviate_cloud") as mock_connect:
        config.get_client()
    mock_connect.assert_called_once()
    kwargs = mock_connect.call_args.kwargs
    assert config.source == expected_source
    assert kwargs["cluster_url"] == cluster_url
    assert getattr(kwargs["auth_credentials"], "api_key", None) == api_key
    assert config.rest_base_url == rest_url
    assert config.describe_connection()["grpc"] == {
        "host": grpc_host,
        "port": 443,
        "secure": True,
    }


def test_wcd_grpc_fallback_warning_routes_to_stderr(capsys, tmp_path):
    from weaviate.exceptions import WeaviateGRPCUnavailableError

    env = {
        "WEAVIATE_URL": "https://demo.c0.us-west3.gcp.weaviate.cloud",
        "WEAVIATE_API_KEY": "secret",
    }
    with patch("weaviate.connect_to_weaviate_cloud") as mock_connect:
        mock_connect.side_effect = [
            WeaviateGRPCUnavailableError("grpc down"),
            object(),
        ]
        config = ConfigManager(env={"HOME": str(tmp_path), **env})
        config.get_client()

    assert mock_connect.call_count == 2
    assert mock_connect.call_args_list[0].kwargs.get("skip_init_checks") is None
    assert mock_connect.call_args_list[1].kwargs["skip_init_checks"] is True
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "gRPC connection seems unavailable" in captured.err
