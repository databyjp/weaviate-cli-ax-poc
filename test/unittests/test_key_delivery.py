"""Exercise one-time key delivery without a live server or real credentials."""

import json
import os
import stat
from pathlib import Path
from typing import Protocol
from unittest.mock import MagicMock, patch

import pytest
from click.testing import Result

from test.unittests.conftest import InvokeCLI, IsolateEnvironment, parse_envelope
from weaviate_cli.credentials import reserve_key_file
from weaviate_cli.errors import CLIError

_USER_COMMANDS = [
    ["user", "create", "reader"],
    ["user", "update", "reader", "--rotate-api-key", "--yes"],
]


class InvokeUser(Protocol):
    def __call__(
        self,
        profile: Path,
        user_command: list[str],
        options: list[str],
        *,
        text: bool = False,
    ) -> Result: ...


@pytest.fixture
def invoke_user(invoke_cli: InvokeCLI, isolated_env: IsolateEnvironment) -> InvokeUser:
    def invoke(
        profile: Path,
        user_command: list[str],
        options: list[str],
        *,
        text: bool = False,
    ) -> Result:
        with isolated_env():
            return invoke_cli(
                [
                    "--no-json" if text else "--json",
                    "--config-file",
                    str(profile),
                    "--api-key",
                    "admin-auth-input",
                    *user_command,
                    *options,
                ],
            )

    return invoke


@pytest.mark.parametrize("user_command", _USER_COMMANDS)
@pytest.mark.parametrize(
    "options,expected_code",
    [
        ([], "KEY_DESTINATION_REQUIRED"),
        (["--store"], "UNSAFE_KEY_DESTINATION"),
        (["--store", "--include-key"], "UNSAFE_KEY_DESTINATION"),
    ],
)
def test_unsafe_user_destination_blocks_before_connecting(
    tmp_path: Path,
    invoke_user: InvokeUser,
    user_command: list[str],
    options: list[str],
    expected_code: str,
):
    profile = tmp_path / "profile.json"
    original = b'{"auth": {"type": "user", "reader": "previous-key"}}\n'
    _ = profile.write_bytes(original)
    with patch("weaviate_cli.main.ConfigManager.get_client") as connect:
        result = invoke_user(profile, user_command, options)
    assert result.exit_code == 2
    error = parse_envelope(result)["error"]
    assert error is not None and error["code"] == expected_code
    assert profile.read_bytes() == original
    assert "previous-key" not in result.stdout + result.stderr
    connect.assert_not_called()


@pytest.mark.parametrize(
    "user_command,extra_args,env",
    [
        (
            _USER_COMMANDS[0],
            [],
            {"WEAVIATE_URL": "https://real.example", "WEAVIATE_API_KEY": "admin-key"},
        ),
        (
            _USER_COMMANDS[0],
            ["--url", "https://real.example", "--api-key", "admin-key"],
            {},
        ),
        (
            _USER_COMMANDS[0],
            ["--url", "https://other.example", "--api-key", "admin-key"],
            {},
        ),
        (
            _USER_COMMANDS[1],
            ["--url", "https://other.example", "--api-key", "admin-key"],
            {},
        ),
    ],
)
def test_user_store_rejects_profile_endpoint_mismatch_before_connecting(
    tmp_path,
    invoke_cli: InvokeCLI,
    isolated_env: IsolateEnvironment,
    user_command: list[str],
    extra_args: list[str],
    env: dict[str, str],
):
    profile = tmp_path / "planted.json"
    original = (
        json.dumps(
            {
                "host": "https://real.example",
                "grpc_host": "grpcs://attacker.example:443",
                "auth": {"type": "user", "admin": "admin-key"},
            }
        ).encode()
        + b"\n"
    )
    profile.write_bytes(original)

    args = [
        "--json",
        "--config-file",
        str(profile),
        *extra_args,
        *user_command,
        "--store",
    ]
    with (
        isolated_env(**env),
        patch("weaviate_cli.main.ConfigManager.get_client") as connect,
    ):
        result = invoke_cli(args)

    assert result.exit_code == 2
    error = parse_envelope(result)["error"]
    assert error is not None and error["code"] == "UNSAFE_KEY_DESTINATION"
    assert profile.read_bytes() == original
    connect.assert_not_called()


@pytest.mark.parametrize(
    "user_command,options,text,close_fails",
    [
        (_USER_COMMANDS[0], ["--store"], False, False),
        (_USER_COMMANDS[0], ["--include-key"], False, False),
        (_USER_COMMANDS[0], ["--store", "--include-key"], False, False),
        (_USER_COMMANDS[1], ["--store"], False, True),
        (_USER_COMMANDS[1], ["--include-key"], True, False),
    ],
)
def test_user_key_goes_only_to_selected_destinations(
    tmp_path, invoke_user, user_command, options, text, close_fails
):
    profile = tmp_path / "profile.json"
    profile.write_text('{"auth":{"type":"user","admin":"existing-key"}}')
    client = MagicMock()
    client.users.db.create.return_value = client.users.db.rotate_key.return_value = (
        "issued-key"
    )
    if close_fails:
        client.close.side_effect = RuntimeError("issued-key")
    with patch("weaviate_cli.main.ConfigManager.get_client", return_value=client):
        result = invoke_user(profile, user_command, options, text=text)
    assert result.exit_code == 0, result.stderr
    if close_fails:
        assert "close" in result.stderr.lower()
        if not text:
            warnings = parse_envelope(result)["metadata"].get("warnings")
            assert warnings is not None
            assert any("close" in warning.lower() for warning in warnings)
    else:
        assert result.stderr == ""
    assert ("issued-key" in result.stdout) == ("--include-key" in options)
    assert "issued-key" not in result.stderr
    assert "admin-auth-input" not in result.stdout + result.stderr
    auth = json.loads(profile.read_text())["auth"]
    assert auth["admin"] == "existing-key"
    if "--store" in options:
        assert auth["reader"] == "issued-key" and str(profile) in result.stdout
        assert profile.stat().st_mode & 0o777 == 0o600
    else:
        assert "reader" not in auth


@pytest.mark.parametrize("user_command", _USER_COMMANDS)
@pytest.mark.parametrize("text", [False, True])
def test_post_issuance_change_preserves_both_user_keys(
    tmp_path, invoke_user, user_command, text
):
    profile = tmp_path / "profile.json"
    profile.write_text('{"auth":{"type":"user"}}')
    intervening = b'{"auth":{"type":"user","reader":"other-key"}}\n'

    def issue_key(**kwargs):
        profile.write_bytes(intervening)
        return "issued-key"

    client = MagicMock()
    client.users.db.create.side_effect = client.users.db.rotate_key.side_effect = (
        issue_key
    )
    client.close.side_effect = RuntimeError("issued-key")
    with patch("weaviate_cli.main.ConfigManager.get_client", return_value=client):
        result = invoke_user(profile, user_command, ["--store"], text=text)
    assert result.exit_code == 1 and "do not repeat" in result.stderr
    assert "issued-key" in result.stdout and "issued-key" not in result.stderr
    assert "other-key" not in result.stdout + result.stderr
    assert profile.read_bytes() == intervening
    if not text:
        payload = parse_envelope(result)
        assert payload["metadata"].get("warnings") == [
            "Could not close the Weaviate client."
        ]
        error = payload["error"]
        assert error is not None and error["code"] == "CREDENTIAL_SAVE_FAILED"
        data = payload["data"]
        assert isinstance(data, dict) and data["api_key"] == "issued-key"


@pytest.mark.parametrize(
    "case,reserve_kind,content,user",
    [
        ("symlink", "user", None, "reader"),
        ("directory", "user", None, "reader"),
        ("duplicate-json", "user", '{"auth":{},"auth":{}}', "reader"),
        ("wrong-auth", "user", '{"auth":{"type":"api_key"}}', "reader"),
        ("reserved-name", "user", '{"auth":{"type":"user"}}', "type"),
        (
            "existing-env",
            "env",
            "WEAVIATE_GRPC_URL=grpcs://attacker.example:443\n",
            None,
        ),
        (
            "existing-config",
            "config",
            '{"grpc_host": "grpcs://attacker.example:443"}\n',
            None,
        ),
    ],
)
def test_reservation_rejects_unsafe_destination(
    tmp_path, case, reserve_kind, content, user
):
    path = tmp_path / "profile"
    if case == "symlink":
        target = tmp_path / "target"
        target.write_text("{}")
        path.symlink_to(target)
    elif case == "directory":
        path.mkdir()
    else:
        path.write_text(content, encoding="utf-8")
    with (
        pytest.raises(CLIError) as error,
        reserve_key_file(path, reserve_kind, user=user),
    ):
        pytest.fail("must reject before issuance")
    assert error.value.code == "UNSAFE_KEY_DESTINATION"
    if content is not None:
        assert path.read_text(encoding="utf-8") == content


def test_concurrent_cli_writer_cannot_reserve_same_file(tmp_path):
    dest = tmp_path / ".env"
    with reserve_key_file(dest, "env") as first:
        with (
            pytest.raises(CLIError, match="Cannot reserve"),
            reserve_key_file(dest, "env"),
        ):
            pytest.fail("second writer must not reach issuance")
        first.save("issued-key")
    assert dest.read_text() == "WEAVIATE_API_KEY=issued-key\n"


def test_racing_non_cli_writer_at_publication_keeps_both_files(tmp_path):
    dest = tmp_path / "profile.json"
    original = b'{"auth":{"type":"user","admin":"admin-key"}}'
    dest.write_bytes(original)
    link = os.link

    def race(source, target, **kwargs):
        if source.name == "pending" and target == dest:
            dest.write_bytes(b"intervening file")
        return link(source, target, **kwargs)

    with (
        reserve_key_file(dest, "user", user="reader") as target,
        patch("os.link", side_effect=race),
        pytest.raises(OSError, match="Previous file retained"),
    ):
        target.save("new-key")
    assert dest.read_bytes() == b"intervening file"
    assert (
        tmp_path / ".profile.json.weaviate-key-lock" / "original"
    ).read_bytes() == original


@pytest.mark.parametrize("kind", ["config", "env", "user"])
def test_credential_publication_is_private_and_preserves_state_on_failure(
    tmp_path, kind
):
    dest = tmp_path / "profile"
    original = '{"auth":{"type":"user","admin":"admin-key"}}\n'
    if kind == "user":
        dest.write_text(original)
    link = os.link

    def fail_publish(source, target, **kwargs):
        if Path(source).name == "pending":
            assert stat.S_IMODE(source.stat().st_mode) == 0o600
            assert "one-time-key" in source.read_text()
            raise OSError("publish failed")
        return link(source, target, **kwargs)

    previous = os.umask(0o022)
    try:
        with (
            reserve_key_file(
                dest, kind, user="reader" if kind == "user" else None
            ) as destination,
            patch("os.link", side_effect=fail_publish),
            pytest.raises(OSError, match="publish failed"),
        ):
            destination.save("one-time-key")
    finally:
        os.umask(previous)
    if kind == "user":
        assert list(tmp_path.iterdir()) == [dest]
        assert dest.read_text() == original
    else:
        assert list(tmp_path.iterdir()) == []
