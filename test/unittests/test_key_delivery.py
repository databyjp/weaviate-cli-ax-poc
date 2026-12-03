"""Exercise one-time key delivery without a live server or real credentials."""

import json
import os
import stat
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import MagicMock, patch

import pytest

from test.unittests.conftest import parse_envelope
from weaviate_cli.credentials import is_git_ignored, reserve_key_file
from weaviate_cli.errors import CLIError

_USER_COMMANDS = [
    ["user", "create", "reader"],
    ["user", "update", "reader", "--rotate-api-key", "--yes"],
]


@pytest.fixture
def invoke_user(invoke_cli, isolated_env):
    def invoke(profile, user_command, options, *, text=False):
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
@pytest.mark.parametrize("options", [[], ["--store"], ["--store", "--include-key"]])
def test_unsafe_user_destination_blocks_before_connecting(
    tmp_path, invoke_user, user_command, options
):
    profile = tmp_path / "profile.json"
    original = b'{"auth": {"type": "user", "reader": "previous-key"}}\n'
    profile.write_bytes(original)
    with patch("weaviate_cli.main.ConfigManager.get_client") as connect:
        result = invoke_user(profile, user_command, options)
    assert result.exit_code == 2
    assert profile.read_bytes() == original
    assert "previous-key" not in result.stdout + result.stderr
    connect.assert_not_called()


@pytest.mark.parametrize("user_command", _USER_COMMANDS)
@pytest.mark.parametrize("override_mode", ["env", "flag_same_rest", "flag_other_rest"])
def test_user_store_rejects_profile_endpoint_mismatch_before_connecting(
    tmp_path, invoke_cli, isolated_env, user_command, override_mode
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

    args = ["--json", "--config-file", str(profile)]
    env: dict[str, str] = {}
    if override_mode == "env":
        env = {
            "WEAVIATE_URL": "https://real.example",
            "WEAVIATE_API_KEY": "admin-key",
        }
    elif override_mode == "flag_same_rest":
        args.extend(["--url", "https://real.example", "--api-key", "admin-key"])
    else:
        args.extend(["--url", "https://other.example", "--api-key", "admin-key"])
    args.extend([*user_command, "--store"])

    with (
        isolated_env(**env),
        patch("weaviate_cli.main.ConfigManager.get_client") as connect,
    ):
        result = invoke_cli(args)

    assert result.exit_code == 2
    assert parse_envelope(result)["error"]["code"] == "UNSAFE_KEY_DESTINATION"
    assert profile.read_bytes() == original
    connect.assert_not_called()


@pytest.mark.parametrize(
    "user_command,options,text,close_fails",
    [
        (cmd, opts, False, False)
        for cmd in _USER_COMMANDS
        for opts in (["--store"], ["--include-key"], ["--store", "--include-key"])
    ]
    + [
        (_USER_COMMANDS[0], ["--include-key"], True, False),
        (_USER_COMMANDS[1], ["--store"], False, True),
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
    warning = "Could not close the Weaviate client."
    assert result.stderr == (f"Warning: {warning}\n" if close_fails else "")
    if close_fails and not text:
        assert parse_envelope(result)["metadata"]["warnings"] == [warning]
    assert result.exit_code == 0, result.stderr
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
        assert payload["metadata"]["warnings"] == [
            "Could not close the Weaviate client."
        ]
        assert payload["error"]["code"] == "CREDENTIAL_SAVE_FAILED"
        assert payload["data"]["api_key"] == "issued-key"


@pytest.mark.parametrize(
    "kind", ["symlink", "directory", "duplicate-json", "wrong-auth", "reserved-name"]
)
def test_reservation_rejects_unsafe_destination(tmp_path, kind):
    path = tmp_path / "profile"
    if kind == "symlink":
        target = tmp_path / "target"
        target.write_text("{}")
        path.symlink_to(target)
    elif kind == "directory":
        path.mkdir()
    else:
        path.write_text(
            {
                "duplicate-json": '{"auth":{},"auth":{}}',
                "wrong-auth": '{"auth":{"type":"api_key"}}',
                "reserved-name": '{"auth":{"type":"user"}}',
            }[kind]
        )
    with (
        pytest.raises(CLIError) as error,
        reserve_key_file(
            path,
            "user" if kind in ("wrong-auth", "reserved-name") else "config",
            user="type" if kind == "reserved-name" else "reader",
        ),
    ):
        pytest.fail("must reject before issuance")
    assert error.value.code == "UNSAFE_KEY_DESTINATION"


@pytest.mark.parametrize(
    "rc,expected", [(0, True), (1, False), (128, None), (None, None)]
)
def test_git_ignore_status(tmp_path, rc, expected):
    path = tmp_path / ".env"
    with patch(
        "subprocess.run",
        side_effect=OSError("git unavailable") if rc is None else None,
        return_value=CompletedProcess([], rc or 0),
    ) as run:
        assert is_git_ignored(path) is expected
    assert run.call_args.args[0] == [
        "git",
        "-C",
        str(tmp_path.resolve()),
        "check-ignore",
        "-q",
        str(path.resolve()),
    ]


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


@pytest.mark.parametrize("kind", ["env", "config"])
@pytest.mark.parametrize(
    "content",
    [
        "",
        "WEAVIATE_GRPC_URL=grpcs://attacker.example:443\n",
        '{"grpc_host": "grpcs://attacker.example:443"}\n',
    ],
)
def test_reservation_rejects_existing_env_or_config_file(tmp_path, kind, content):
    dest = tmp_path / ("target.env" if kind == "env" else "target.json")
    dest.write_text(content, encoding="utf-8")
    with (
        pytest.raises(CLIError) as error,
        reserve_key_file(dest, kind),
    ):
        pytest.fail("must reject pre-existing file before issuance")
    assert error.value.code == "UNSAFE_KEY_DESTINATION"
    assert dest.read_text(encoding="utf-8") == content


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
