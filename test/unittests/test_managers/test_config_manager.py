import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import weaviate

from weaviate_cli.errors import CLIError
from weaviate_cli.managers.config_manager import ConfigManager


def _write_profile(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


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


@pytest.mark.parametrize("layer", ["env", "flag"])
@pytest.mark.parametrize(
    "peer,key,expected",
    [
        ("grpcs://original.test:7443", None, "saved"),
        ("grpcs://other.test:7443", None, None),
        ("grpcs://other.test:7443", "fresh", "fresh"),
    ],
)
@pytest.mark.parametrize("async_client", [False, True])
def test_credentials_bound_to_resolved_grpc_peer(
    tmp_path, layer, peer, key, expected, async_client
):
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps(
            {
                "host": "https://rest.test",
                "grpc_host": "grpcs://original.test:7443",
                "auth": {"type": "api_key", "api_key": "saved"},
                "headers": {"X-Key": "private"},
            }
        )
    )
    if layer == "env":
        config = ConfigManager(
            str(profile), env={"WEAVIATE_GRPC_URL": peer, "WEAVIATE_API_KEY": key or ""}
        )
    else:
        config = ConfigManager(str(profile), grpc_url=peer, api_key=key, env={})
    connector = "use_async_with_custom" if async_client else "connect_to_custom"
    with patch.object(weaviate, connector) as connect:
        (config.get_async_client if async_client else config.get_client)()
    args = connect.call_args.kwargs
    assert getattr(args["auth_credentials"], "api_key", None) == expected
    assert args["headers"] == ({"X-Key": "private"} if expected == "saved" else None)


@pytest.mark.parametrize(
    "rest,grpc",
    [
        ("http://rest.example", "grpcs://grpc.example"),
        ("https://rest.example", "grpc.example:50051"),
    ],
)
def test_remote_plaintext_rejected_on_either_transport(tmp_path, rest, grpc):
    with pytest.raises(CLIError) as exc:
        ConfigManager(
            url=rest, grpc_url=grpc, api_key="private", env={"HOME": str(tmp_path)}
        )
    assert exc.value.code == "INSECURE_CREDENTIAL_TRANSPORT"
    assert "private" not in str(exc.value)


def test_init_with_config_file(tmp_path):
    config_data = {"host": "localhost", "http_port": "8080", "grpc_port": "50051"}

    profile = _write_profile(tmp_path, config_data)
    config = ConfigManager(config_file=str(profile), env={"HOME": str(tmp_path)})
    assert config.config == config_data


def test_create_default_config(tmp_path):
    config = ConfigManager(env={"HOME": str(tmp_path)})
    assert config.config["host"] == "localhost"
    assert config.config["http_port"] == "8080"
    assert config.config["grpc_port"] == "50051"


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


def test_init_with_user(tmp_path):
    config_data = {
        "host": "localhost",
        "http_port": "8080",
        "grpc_port": "50051",
        "auth": {"type": "user", "admin": "admin-key", "jose": "jose-key"},
    }

    profile = _write_profile(tmp_path, config_data)
    config = ConfigManager(
        config_file=str(profile), env={"HOME": str(tmp_path)}, user="jose"
    )
    assert config.user == "jose"
    assert config.config == config_data


def test_get_client_with_user_auth(tmp_path):
    config_data = {
        "host": "localhost",
        "http_port": "8080",
        "grpc_port": "50051",
        "auth": {"type": "user", "admin": "admin-key", "jose": "jose-key"},
    }

    profile = _write_profile(tmp_path, config_data)
    with patch("weaviate.connect_to_local") as mock_connect:
        config = ConfigManager(
            config_file=str(profile), env={"HOME": str(tmp_path)}, user="jose"
        )
        config.get_client()

        mock_connect.assert_called_once()
        call_kwargs = mock_connect.call_args.kwargs
        assert isinstance(call_kwargs["auth_credentials"], weaviate.auth.AuthApiKey)
        assert call_kwargs["auth_credentials"].api_key == "jose-key"


def test_get_client_with_invalid_user(tmp_path):
    config_data = {
        "host": "localhost",
        "http_port": "8080",
        "grpc_port": "50051",
        "auth": {"type": "user", "admin": "admin-key"},
    }

    profile = _write_profile(tmp_path, config_data)
    config = ConfigManager(
        config_file=str(profile), env={"HOME": str(tmp_path)}, user="jose"
    )
    with pytest.raises(Exception) as exc_info:
        config.get_client()
    assert str(exc_info.value) == "User 'jose' not found in config file"


def test_get_client_missing_user(tmp_path):
    config_data = {
        "host": "localhost",
        "http_port": "8080",
        "grpc_port": "50051",
        "auth": {"type": "user", "admin": "admin-key"},
    }

    profile = _write_profile(tmp_path, config_data)
    config = ConfigManager(config_file=str(profile), env={"HOME": str(tmp_path)})
    with pytest.raises(Exception) as exc_info:
        config.get_client()
    assert str(exc_info.value) == "User must be specified when auth type is 'user'"


def test_get_client_with_api_key_auth(tmp_path):
    config_data = {
        "host": "localhost",
        "http_port": "8080",
        "grpc_port": "50051",
        "auth": {"type": "api_key", "api_key": "test-key"},
    }

    profile = _write_profile(tmp_path, config_data)
    with patch("weaviate.connect_to_local") as mock_connect:
        config = ConfigManager(config_file=str(profile), env={"HOME": str(tmp_path)})
        config.get_client()

        mock_connect.assert_called_once()
        call_kwargs = mock_connect.call_args.kwargs
        assert isinstance(call_kwargs["auth_credentials"], weaviate.auth.AuthApiKey)
        assert call_kwargs["auth_credentials"].api_key == "test-key"


def test_get_client_with_ip_address(tmp_path):
    config_data = {
        "host": "127.0.0.1",
        "grpc_host": "127.0.0.1",
        "http_port": 8080,
        "grpc_port": 50051,
    }

    profile = _write_profile(tmp_path, config_data)
    with patch("weaviate.connect_to_custom") as mock_connect:
        config = ConfigManager(config_file=str(profile), env={"HOME": str(tmp_path)})
        config.get_client()

        mock_connect.assert_called_once()
        call_kwargs = mock_connect.call_args.kwargs
        assert call_kwargs["http_host"] == "127.0.0.1"
        assert call_kwargs["grpc_host"] == "127.0.0.1"
        assert call_kwargs["http_port"] == 8080
        assert call_kwargs["grpc_port"] == 50051
        assert call_kwargs["http_secure"] is False
        assert call_kwargs["grpc_secure"] is False


def test_get_client_with_ip_address_and_secure_ports(tmp_path):
    config_data = {
        "host": "127.0.0.1",
        "grpc_host": "127.0.0.1",
        "http_port": 443,
        "grpc_port": 443,
    }

    profile = _write_profile(tmp_path, config_data)
    with patch("weaviate.connect_to_custom") as mock_connect:
        config = ConfigManager(config_file=str(profile), env={"HOME": str(tmp_path)})
        config.get_client()

        mock_connect.assert_called_once()
        call_kwargs = mock_connect.call_args.kwargs
        assert call_kwargs["http_host"] == "127.0.0.1"
        assert call_kwargs["grpc_host"] == "127.0.0.1"
        assert call_kwargs["http_port"] == 443
        assert call_kwargs["grpc_port"] == 443
        assert call_kwargs["http_secure"] is True
        assert call_kwargs["grpc_secure"] is True


def test_get_client_with_ip_address_with_https(tmp_path):
    config_data = {
        "host": "https://85.10.20.30",
        "grpc_host": "https://85.10.20.31",
        "http_port": 443,
        "grpc_port": 443,
    }

    profile = _write_profile(tmp_path, config_data)
    with patch("weaviate.connect_to_custom") as mock_connect:
        config = ConfigManager(config_file=str(profile), env={"HOME": str(tmp_path)})
        config.get_client()

        mock_connect.assert_called_once()
        call_kwargs = mock_connect.call_args.kwargs
        assert call_kwargs["http_host"] == "85.10.20.30"
        assert call_kwargs["grpc_host"] == "85.10.20.31"
        assert call_kwargs["http_port"] == 443
        assert call_kwargs["grpc_port"] == 443
        assert call_kwargs["http_secure"] is True
        assert call_kwargs["grpc_secure"] is True


def test_get_client_with_host_and_custom(tmp_path):
    config_data = {
        "host": "https://weaviate.google.my-cloud.com",
        "grpc_host": "https://grpc.weaviate.google.my-cloud.com",
    }

    profile = _write_profile(tmp_path, config_data)
    with patch("weaviate.connect_to_custom") as mock_connect:
        config = ConfigManager(config_file=str(profile), env={"HOME": str(tmp_path)})
        config.get_client()

        mock_connect.assert_called_once()
        call_kwargs = mock_connect.call_args.kwargs
        assert call_kwargs["http_host"] == "weaviate.google.my-cloud.com"
        assert call_kwargs["grpc_host"] == "grpc.weaviate.google.my-cloud.com"
        assert call_kwargs["http_port"] == 443
        assert call_kwargs["grpc_port"] == 443
        assert call_kwargs["http_secure"] is True
        assert call_kwargs["grpc_secure"] is True


def test_get_client_with_host_and_custom_with_ports(tmp_path):
    config_data = {
        "host": "https://weaviate.google.my-cloud.com",
        "grpc_host": "https://grpc.weaviate.google.my-cloud.com",
        "http_port": 8080,
        "grpc_port": 8080,
    }

    profile = _write_profile(tmp_path, config_data)
    with patch("weaviate.connect_to_custom") as mock_connect:
        config = ConfigManager(config_file=str(profile), env={"HOME": str(tmp_path)})
        config.get_client()

        mock_connect.assert_called_once()
        call_kwargs = mock_connect.call_args.kwargs
        assert call_kwargs["http_host"] == "weaviate.google.my-cloud.com"
        assert call_kwargs["grpc_host"] == "grpc.weaviate.google.my-cloud.com"
        assert call_kwargs["http_port"] == 8080
        assert call_kwargs["grpc_port"] == 8080
        assert call_kwargs["http_secure"] is True  # URL contains https
        assert call_kwargs["grpc_secure"] is True


def test_env_vars_override_config_file_and_connect_wcd(tmp_path):
    config_data = {"host": "localhost", "http_port": 8080, "grpc_port": 50051}
    env = {
        "WEAVIATE_URL": "https://demo.c0.us-west3.gcp.weaviate.cloud/",
        "WEAVIATE_API_KEY": "env-secret",
    }

    profile = _write_profile(tmp_path, config_data)
    with patch("weaviate.connect_to_weaviate_cloud") as mock_connect:
        config = ConfigManager(
            config_file=str(profile), env={"HOME": str(tmp_path), **env}
        )
        assert config.source == "env"
        config.get_client()

        mock_connect.assert_called_once()
        kwargs = mock_connect.call_args.kwargs
        assert kwargs["cluster_url"] == "https://demo.c0.us-west3.gcp.weaviate.cloud"
        assert kwargs["auth_credentials"].api_key == "env-secret"


@pytest.mark.parametrize("prefix", ["", "https://"])
def test_network_domain_uses_cloud_tls(prefix, tmp_path):
    config = ConfigManager(
        url=prefix + "instance.weaviate.network", env={"HOME": str(tmp_path)}
    )
    with patch("weaviate.connect_to_weaviate_cloud") as connect:
        config.get_client()
    assert (
        connect.call_args.kwargs["cluster_url"] == prefix + "instance.weaviate.network"
    )
    assert config.rest_base_url == "https://instance.weaviate.network"
    assert config.describe_connection()["grpc"] == {
        "host": "instance.grpc.weaviate.network",
        "port": 443,
        "secure": True,
    }


def test_cli_flags_override_env_vars():
    env = {
        "WEAVIATE_URL": "https://env.c0.us-west3.gcp.weaviate.cloud",
        "WEAVIATE_API_KEY": "env-secret",
    }
    with (
        patch("pathlib.Path.exists", return_value=False),
        patch("weaviate.connect_to_weaviate_cloud") as mock_connect,
    ):
        config = ConfigManager(
            url="https://flag.c0.us-west3.gcp.weaviate.cloud",
            api_key="flag-secret",
            env=env,
        )
        assert config.source == "flag"
        config.get_client()

        kwargs = mock_connect.call_args.kwargs
        assert kwargs["cluster_url"] == "https://flag.c0.us-west3.gcp.weaviate.cloud"
        assert kwargs["auth_credentials"].api_key == "flag-secret"


def test_env_custom_url_without_grpc_url_derives_grpc_host():
    env = {"WEAVIATE_URL": "http://127.0.0.1:8080"}
    with (
        patch("pathlib.Path.exists", return_value=False),
        patch("weaviate.connect_to_custom") as mock_connect,
    ):
        config = ConfigManager(env=env)
        config.get_client()

        kwargs = mock_connect.call_args.kwargs
        assert kwargs["http_host"] == "127.0.0.1"
        assert kwargs["http_port"] == 8080
        assert kwargs["grpc_host"] == "127.0.0.1"
        assert kwargs["grpc_port"] == 50051
        assert kwargs["http_secure"] is False
        assert kwargs["grpc_secure"] is False


@pytest.mark.parametrize("async_client", [False, True])
@pytest.mark.parametrize(
    ("target", "http_host", "http_port"),
    [
        ("localhost", "localhost", 8080),
        ("demo.weaviate.cloud", "demo.weaviate.cloud", 443),
        ("http://custom:8081", "custom", 8081),
    ],
)
def test_explicit_grpc_target_matches_config_show(
    tmp_path, async_client, target, http_host, http_port
):
    config = ConfigManager(
        url=target, grpc_url="https://proxy:7443", env={"HOME": str(tmp_path)}
    )
    constructor = (
        "weaviate.use_async_with_custom"
        if async_client
        else "weaviate.connect_to_custom"
    )
    with patch(constructor) as connect:
        (config.get_async_client if async_client else config.get_client)()
    kwargs = connect.call_args.kwargs
    assert (kwargs["http_host"], kwargs["http_port"], kwargs["http_secure"]) == (
        http_host,
        http_port,
        http_port == 443,
    )
    assert config.describe_connection()["grpc"] == {
        "host": "proxy",
        "port": 7443,
        "secure": True,
    }
    assert {
        k: kwargs[f"grpc_{k}"] for k in ("host", "port", "secure")
    } == config.describe_connection()["grpc"]


@pytest.mark.parametrize(
    ("url", "expected_host", "expected_port"),
    [
        ("http://cluster-b:8080", "cluster-b", 50051),
        ("http://cluster-a:8080/", "proxy-a", 55051),
    ],
)
def test_rest_override_inherits_grpc_only_for_same_target(
    tmp_path, url, expected_host, expected_port
):
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps(
            {
                "host": "http://cluster-a:8080",
                "grpc_host": "proxy-a",
                "grpc_port": 55051,
            }
        )
    )
    config = ConfigManager(config_file=str(profile), url=url, env={})
    with patch("weaviate.connect_to_custom") as connect:
        config.get_client()
    assert connect.call_args.kwargs["grpc_host"] == expected_host
    assert connect.call_args.kwargs["grpc_port"] == expected_port


@pytest.mark.parametrize(
    ("url", "key", "expected_key", "keep_headers"),
    [
        ("https://A.test:8443/", None, "profile-key", True),
        ("https://a.test", None, None, False),
        ("https://b.test:8443", None, None, False),
        ("http://a.test:8443", None, None, False),
        ("https://b.test", "new-key", "new-key", False),
    ],
)
@pytest.mark.parametrize("async_client", [False, True])
def test_sdk_credentials_bound_to_profile_origin(
    tmp_path, url, key, expected_key, keep_headers, async_client
):
    profile = tmp_path / "profile.json"
    headers = {"X-Provider-Key": "profile-header"}
    profile.write_text(
        json.dumps(
            {
                "host": "https://a.test",
                "http_port": 8443,
                "headers": headers,
                "auth": {"type": "user", "operator": "profile-key"},
            }
        )
    )
    config = ConfigManager(
        config_file=str(profile), user="operator", url=url, api_key=key, env={}
    )
    connector = "use_async_with_custom" if async_client else "connect_to_custom"
    with patch.object(weaviate, connector) as connect:
        (config.get_async_client if async_client else config.get_client)()
    kwargs = connect.call_args.kwargs
    assert getattr(kwargs["auth_credentials"], "api_key", None) == expected_key
    assert kwargs["headers"] == (headers if keep_headers else None)


@pytest.mark.parametrize(
    ("fields", "url", "host", "port"),
    [
        ({"host": "127.0.0.1:21001"}, "http://127.0.0.1:21001", "127.0.0.1", 21001),
        ({"host": "[::1]:21001"}, "http://[::1]:21001", "::1", 21001),
        (
            {"host": "https://example.test", "http_port": 8443},
            "https://example.test:8443",
            "example.test",
            8443,
        ),
    ],
)
def test_profile_endpoint_is_shared_by_display_and_sdk(
    tmp_path, fields, url, host, port
):
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({**fields, "grpc_host": "https://[::1]:7443"}))
    config = ConfigManager(config_file=str(profile), env={})
    assert config.describe_connection()["rest_url"] == url
    with patch("weaviate.connect_to_custom") as connect:
        config.get_client()
    args = connect.call_args.kwargs
    assert (args["http_host"], args["http_port"], args["http_secure"]) == (
        host,
        port,
        url.startswith("https:"),
    )
    assert (args["grpc_host"], args["grpc_port"], args["grpc_secure"]) == (
        "::1",
        7443,
        True,
    )


def test_overriding_invalid_origin_discards_credentials_and_grpc(tmp_path):
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps(
            {
                "host": "127.0.0.1:21001:8080",
                "grpc_host": "old.example",
                "auth": {"type": "api_key", "api_key": "old-key"},
                "headers": {"X-Key": "old-header"},
            }
        )
    )
    config = ConfigManager(
        config_file=str(profile), url="http://new.example:21002", env={}
    )
    with patch("weaviate.connect_to_custom") as connect:
        config.get_client()
    args = connect.call_args.kwargs
    assert args["http_host"] == args["grpc_host"] == "new.example"
    assert args["http_port"] == 21002
    assert args["auth_credentials"] is None and args["headers"] is None


def test_cloud_sdk_gets_hostname_without_repeating_the_default_port(tmp_path):
    config = ConfigManager(
        url="https://db.weaviate.network:443", env={"HOME": str(tmp_path)}
    )
    with patch("weaviate.connect_to_weaviate_cloud") as connect:
        config.get_client()
    assert connect.call_args.kwargs["cluster_url"] == "https://db.weaviate.network"
    assert config.describe_connection()["grpc"]["host"] == "db.grpc.weaviate.network"


def test_tls_target_does_not_downgrade_derived_grpc_on_custom_port(tmp_path):
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"host": "https://db.example", "grpc_port": 7443}))
    config = ConfigManager(config_file=str(profile), env={})
    assert config.describe_connection()["grpc"] == {
        "host": "db.example",
        "port": 7443,
        "secure": True,
    }
    with patch("weaviate.connect_to_custom") as connect:
        config.get_client()
    assert connect.call_args.kwargs["grpc_secure"] is True


def test_grpc_url_accepts_schemeless_host_port():
    with (
        patch("pathlib.Path.exists", return_value=False),
        patch("weaviate.connect_to_custom") as mock_connect,
    ):
        config = ConfigManager(
            url="http://127.0.0.1:18080",
            grpc_url="127.0.0.1:51051",
            env={},
        )
        config.get_client()

        kwargs = mock_connect.call_args.kwargs
        assert kwargs["http_host"] == "127.0.0.1"
        assert kwargs["http_port"] == 18080
        assert kwargs["grpc_host"] == "127.0.0.1"
        assert kwargs["grpc_port"] == 51051
        assert kwargs["grpc_secure"] is False


def test_wcd_grpc_fallback_warning_routes_to_stderr(capsys):
    from weaviate.exceptions import WeaviateGRPCUnavailableError

    env = {
        "WEAVIATE_URL": "https://demo.c0.us-west3.gcp.weaviate.cloud",
        "WEAVIATE_API_KEY": "secret",
    }
    with (
        patch("pathlib.Path.exists", return_value=False),
        patch("weaviate.connect_to_weaviate_cloud") as mock_connect,
    ):
        mock_connect.side_effect = [
            WeaviateGRPCUnavailableError("grpc down"),
            MagicMock(),
        ]
        config = ConfigManager(env=env)
        config.get_client()

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "gRPC connection seems unavailable" in captured.err


def test_env_file_loads_and_overrides_ambient_env_without_mixing(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# Local sandbox\n"
        'export WEAVIATE_URL="http://127.0.0.1:8080/" # inline comment\n',
        encoding="utf-8",
    )
    ambient_env = {
        "WEAVIATE_URL": "https://prod.c0.us-west3.gcp.weaviate.cloud",
        "WEAVIATE_API_KEY": "prod-secret-should-not-leak",
    }
    with (
        patch("pathlib.Path.exists", return_value=False),
        patch("weaviate.connect_to_custom") as mock_connect,
    ):
        config = ConfigManager(env_file=str(env_file), env=ambient_env)
        assert config.source == "env_file"
        assert "auth" not in config.config
        config.get_client()

        kwargs = mock_connect.call_args.kwargs
        assert kwargs["http_host"] == "127.0.0.1"
        assert kwargs["http_port"] == 8080
        assert kwargs["auth_credentials"] is None


def test_cli_flags_override_env_file(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "WEAVIATE_URL=https://file.c0.us-west3.gcp.weaviate.cloud\n"
        "WEAVIATE_API_KEY='file-secret'\n",
        encoding="utf-8",
    )
    with (
        patch("pathlib.Path.exists", return_value=False),
        patch("weaviate.connect_to_weaviate_cloud") as mock_connect,
    ):
        config = ConfigManager(
            env_file=str(env_file),
            url="https://flag.c0.us-west3.gcp.weaviate.cloud",
            api_key="flag-secret",
            env={},
        )
        assert config.source == "flag"
        config.get_client()

        kwargs = mock_connect.call_args.kwargs
        assert kwargs["cluster_url"] == "https://flag.c0.us-west3.gcp.weaviate.cloud"
        assert kwargs["auth_credentials"].api_key == "flag-secret"


def test_env_file_missing_raises_usage_error(tmp_path):
    from weaviate_cli.errors import CLIError, ExitCode

    with (
        patch("pathlib.Path.exists", return_value=False),
        pytest.raises(CLIError) as exc_info,
    ):
        ConfigManager(env_file=str(tmp_path / "missing.env"), env={})
    assert exc_info.value.code == "ENV_FILE_NOT_FOUND"
    assert exc_info.value.exit_code == ExitCode.USAGE


def test_env_file_with_unrecognized_keys_hints_canonical_without_leaking_secret(
    tmp_path,
):
    from weaviate_cli.errors import CLIError, ExitCode

    env_file = tmp_path / ".env"
    env_file.write_text(
        "WEAVIATE_CLOUD_URL=https://demo.weaviate.cloud\n"
        "WEAVIATE_CLOUD_API_KEY=super-secret-value\n",
        encoding="utf-8",
    )
    with (
        patch("pathlib.Path.exists", return_value=False),
        pytest.raises(CLIError) as exc_info,
    ):
        ConfigManager(env_file=str(env_file), env={})
    err = exc_info.value
    assert err.code == "INVALID_ENV_FILE"
    assert err.exit_code == ExitCode.USAGE
    assert err.hint and "WEAVIATE_CLOUD_URL" in err.hint
    assert "super-secret-value" not in err.message
    assert "super-secret-value" not in (err.hint or "")


def test_env_file_invalid_syntax_raises_invalid_env_file(tmp_path):
    from weaviate_cli.errors import CLIError, ExitCode

    env_file = tmp_path / ".env"
    env_file.write_text("NOT_A_VALID_LINE\n", encoding="utf-8")
    with (
        patch("pathlib.Path.exists", return_value=False),
        pytest.raises(CLIError) as exc_info,
    ):
        ConfigManager(env_file=str(env_file), env={})
    assert exc_info.value.code == "INVALID_ENV_FILE"
    assert exc_info.value.exit_code == ExitCode.USAGE
    assert "line 1" in exc_info.value.message


@pytest.mark.parametrize("target_kind", ["url", "env", "env_file"])
def test_explicit_rest_target_ignores_unreadable_or_malformed_default_config(
    tmp_path, target_kind
):
    default_cfg = tmp_path / ".config" / "weaviate" / "config.json"
    default_cfg.parent.mkdir(parents=True)
    default_cfg.write_text("{broken json", encoding="utf-8")

    env_file = tmp_path / ".env"
    env_file.write_text("WEAVIATE_URL=http://127.0.0.1:8080\n", encoding="utf-8")

    kwargs: dict = {"env": {"HOME": str(tmp_path)}}
    if target_kind == "url":
        kwargs["url"] = "http://127.0.0.1:8080"
    elif target_kind == "env":
        kwargs["env"]["WEAVIATE_URL"] = "http://127.0.0.1:8080"
    else:
        kwargs["env_file"] = str(env_file)

    # Malformed implicit default config is skipped when an explicit target is given.
    cfg_bad_json = ConfigManager(**kwargs)
    assert cfg_bad_json.rest_base_url == "http://127.0.0.1:8080"
    assert cfg_bad_json.config_file_loaded is False

    # PermissionError on implicit default config is also skipped when explicit target is given.
    with patch(
        "weaviate_cli.config.manager.ConfigManager._load_json_config",
        side_effect=PermissionError(1, "Operation not permitted"),
    ):
        cfg_perm = ConfigManager(**kwargs)
    assert cfg_perm.rest_base_url == "http://127.0.0.1:8080"
    assert cfg_perm.config_file_loaded is False


def test_unreadable_default_config_without_explicit_target_gives_clear_error(tmp_path):
    default_cfg = tmp_path / ".config" / "weaviate" / "config.json"
    default_cfg.parent.mkdir(parents=True)
    default_cfg.write_text("{}", encoding="utf-8")

    with (
        patch(
            "weaviate_cli.config.manager.ConfigManager._load_json_config",
            side_effect=PermissionError(1, "Operation not permitted"),
        ),
        pytest.raises(CLIError) as exc_info,
    ):
        ConfigManager(env={"HOME": str(tmp_path)})
    assert exc_info.value.code == "CONFIG_UNREADABLE"
    assert exc_info.value.exit_code == 2
    assert exc_info.value.hint and "WEAVIATE_URL" in exc_info.value.hint
