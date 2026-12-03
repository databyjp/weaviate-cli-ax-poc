"""Unit tests for `weaviatectl cloud` delegation to `wcloud`."""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import tarfile
import zipfile
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from test.unittests.conftest import parse_envelope
from test.unittests.fakes import FakeWcloud, make_executable, wcloud_error, wcloud_ok
from weaviate_cli.cloud.installer import detect_platform
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.managers.cloud_manager import (
    WCLOUD_ASSETS,
    WCLOUD_VERSION,
    CloudManager,
    CommandResult,
    extract_cluster_credentials,
)


def _make_tar_gz_bytes(binary_name: str, payload: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(name=binary_name)
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


def _make_zip_bytes(binary_name: str, payload: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(binary_name, payload)
    return buf.getvalue()


@pytest.fixture
def fake_wcloud_bin(tmp_path) -> Path:
    return make_executable(tmp_path / "wcloud")


def make_cloud_manager(
    fake_wcloud_bin, runner, *, is_interactive=False, **overrides
) -> CloudManager:
    overrides.setdefault("git_ignored_checker", lambda _: True)
    return CloudManager(
        env={"WEAVIATE_WCLOUD_PATH": str(fake_wcloud_bin)},
        runner=runner,
        is_interactive=is_interactive,
        **overrides,
    )


@pytest.mark.parametrize(
    "source", ["env_override", "path", "managed_cache", "invalid_override"]
)
def test_resolve_wcloud_precedence_env_over_path_over_cache(tmp_path, source):
    cache_root = tmp_path / "cache"
    env = {"WEAVIATE_CLI_CACHE_DIR": str(cache_root)}
    paths = {
        "path": make_executable(tmp_path / "path-bin"),
        "managed_cache": make_executable(cache_root / "bin" / "wcloud"),
        "env_override": make_executable(tmp_path / "env-bin"),
    }
    if source in ("env_override", "invalid_override"):
        env["WEAVIATE_WCLOUD_PATH"] = str(
            paths["env_override"] if source == "env_override" else tmp_path / "missing"
        )
    manager = CloudManager(
        env=env,
        which_fn=lambda _: None if source == "managed_cache" else str(paths["path"]),
        platform_fn=lambda: ("darwin", "arm64"),
    )
    if source == "invalid_override":
        with pytest.raises(CLIError) as err:
            manager.resolve_wcloud_binary()
        assert (
            err.value.code == "WCLOUD_NOT_FOUND"
            and err.value.exit_code == ExitCode.CONNECTIVITY
        )
    else:
        assert manager.resolve_wcloud_binary() == (paths[source], source)


def test_install_wcloud_verifies_sha256_and_extracts_tar_and_zip(tmp_path, monkeypatch):
    # Test tar.gz (darwin/arm64)
    tar_bytes = _make_tar_gz_bytes("wcloud", b"fake-macho-binary")
    tar_sha = hashlib.sha256(tar_bytes).hexdigest()
    monkeypatch.setitem(
        WCLOUD_ASSETS,
        ("darwin", "arm64"),
        (f"weaviate-cloud_{WCLOUD_VERSION}_darwin_arm64.tar.gz", tar_sha),
    )

    progress: list[str] = []
    manager = CloudManager(
        env={"WEAVIATE_CLI_CACHE_DIR": str(tmp_path / "cache")},
        downloader=lambda url: tar_bytes,
        platform_fn=lambda: ("darwin", "arm64"),
        progress_callback=progress.append,
    )
    res = manager.install_wcloud()
    installed_path = Path(res["path"])
    assert res["already_installed"] is False
    assert installed_path.read_bytes() == b"fake-macho-binary"
    assert os.access(installed_path, os.X_OK)
    assert any("Downloading wcloud" in msg for msg in progress)

    # Idempotent second install without --force
    res2 = manager.install_wcloud()
    assert res2["already_installed"] is True

    # Checksum mismatch refuses to install
    bad_manager = CloudManager(
        env={"WEAVIATE_CLI_CACHE_DIR": str(tmp_path / "bad_cache")},
        downloader=lambda url: b"tampered-bytes",
        platform_fn=lambda: ("darwin", "arm64"),
    )
    with pytest.raises(CLIError) as bad_err:
        bad_manager.install_wcloud()
    assert bad_err.value.code == "WCLOUD_CHECKSUM_MISMATCH"
    assert bad_err.value.exit_code == ExitCode.CONNECTIVITY
    assert not (tmp_path / "bad_cache" / "bin" / "wcloud").exists()

    # Test zip (windows/amd64)
    zip_bytes = _make_zip_bytes("wcloud.exe", b"fake-pe-binary")
    zip_sha = hashlib.sha256(zip_bytes).hexdigest()
    monkeypatch.setitem(
        WCLOUD_ASSETS,
        ("windows", "amd64"),
        (f"weaviate-cloud_{WCLOUD_VERSION}_windows_amd64.zip", zip_sha),
    )
    win_manager = CloudManager(
        env={"WEAVIATE_CLI_CACHE_DIR": str(tmp_path / "win_cache")},
        downloader=lambda url: zip_bytes,
        platform_fn=lambda: ("windows", "amd64"),
    )
    win_res = win_manager.install_wcloud()
    assert Path(win_res["path"]).name == "wcloud.exe"
    assert Path(win_res["path"]).read_bytes() == b"fake-pe-binary"


@pytest.mark.parametrize("machine,arch", [("x86_64", "amd64"), ("aarch64", "arm64")])
def test_wcloud_platform_normalization(monkeypatch, machine, arch):
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: machine)
    assert detect_platform() == ("linux", arch)


def test_wcloud_refuses_unsupported_platform(tmp_path):
    manager = CloudManager(
        platform_fn=lambda: ("linux", "unknown"),
        downloader=lambda _: pytest.fail("unexpected download"),
    )
    with pytest.raises(CLIError) as error:
        manager.install_wcloud(install_dir=tmp_path)
    assert error.value.code == "WCLOUD_UNSUPPORTED_PLATFORM"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "archive_kind", ["missing-binary", "invalid-zip", "truncated-tar-gz"]
)
def test_wcloud_extraction_failure_leaves_existing_binary(
    tmp_path, monkeypatch, archive_kind
):
    if archive_kind == "invalid-zip":
        platform, asset, archive = ("windows", "amd64"), "release.zip", b"not a zip"
        binary = tmp_path / "wcloud.exe"
    else:
        platform, asset = ("linux", "amd64"), "release.tar.gz"
        archive = (
            _make_tar_gz_bytes("README", b"release notes")
            if archive_kind == "missing-binary"
            else _make_tar_gz_bytes("wcloud", b"binary")[:20]
        )
        binary = tmp_path / "wcloud"
    binary.write_bytes(b"previous version")
    # Exercise extraction, not the preceding checksum gate.
    monkeypatch.setitem(
        WCLOUD_ASSETS, platform, (asset, hashlib.sha256(archive).hexdigest())
    )
    manager = CloudManager(platform_fn=lambda: platform, downloader=lambda _: archive)
    with pytest.raises(CLIError) as error:
        manager.install_wcloud(install_dir=tmp_path, force=True)
    assert error.value.code == "WCLOUD_EXTRACT_FAILED"
    assert error.value.exit_code == ExitCode.RUNTIME
    assert binary.read_bytes() == b"previous version"


@pytest.mark.parametrize(
    "tty,allow_install", [(False, False), (False, True), (True, False)]
)
def test_ensure_wcloud_install_requires_opt_in(
    tmp_path, monkeypatch, tty, allow_install
):
    archive = _make_tar_gz_bytes("wcloud", b"bin")
    monkeypatch.setitem(
        WCLOUD_ASSETS,
        ("darwin", "arm64"),
        ("release.tar.gz", hashlib.sha256(archive).hexdigest()),
    )
    download = MagicMock(return_value=archive)
    prompt = MagicMock(return_value=True)
    manager = CloudManager(
        env={"WEAVIATE_CLI_CACHE_DIR": str(tmp_path)},
        which_fn=lambda _: None,
        is_interactive=tty,
        downloader=download,
        prompt_fn=prompt,
        platform_fn=lambda: ("darwin", "arm64"),
    )
    if tty or allow_install:
        path, source = manager.ensure_wcloud(allow_install=allow_install)
        assert source == "managed_cache" and path.is_file()
        download.assert_called_once()
    else:
        with pytest.raises(CLIError) as error:
            manager.ensure_wcloud()
        assert (
            error.value.code == "WCLOUD_NOT_FOUND"
            and error.value.exit_code == ExitCode.CONNECTIVITY
        )
        download.assert_not_called()
    assert prompt.call_count == int(tty)


def test_auth_precheck_fails_fast_in_non_tty_and_prompts_in_tty(fake_wcloud_bin):
    runner = FakeWcloud(
        {("region", "list"): wcloud_ok([{"id": "eu-central-1", "is_default": True}])},
        logged_in=False,
    )

    # Non-TTY fails fast with WCLOUD_AUTH_REQUIRED (exit 3)
    non_tty = make_cloud_manager(fake_wcloud_bin, runner)
    with pytest.raises(CLIError) as auth_err:
        non_tty.list_regions()
    assert auth_err.value.code == "WCLOUD_AUTH_REQUIRED"
    assert auth_err.value.exit_code == ExitCode.AUTH

    # Non-TTY `cloud login` fails fast without hanging
    with pytest.raises(CLIError) as login_err:
        non_tty.login()
    assert login_err.value.code == "WCLOUD_AUTH_INTERACTIVE_REQUIRED"
    assert login_err.value.exit_code == ExitCode.AUTH

    assert runner.calls == [[str(fake_wcloud_bin), "auth", "whoami", "-o", "json"]]
    runner.calls.clear()

    # Interactive TTY prompts and runs interactive login
    def interactive_login(args: Sequence[str]) -> int:
        runner.calls.append(list(args))
        runner.logged_in = True
        return 0

    tty_mgr = make_cloud_manager(
        fake_wcloud_bin,
        runner,
        interactive_runner=interactive_login,
        is_interactive=True,
        prompt_fn=lambda _: True,
    )
    regions = tty_mgr.list_regions()
    assert [args[1:3] for args in runner.calls] == [
        ["auth", "whoami"],
        ["auth", "login"],
        ["auth", "whoami"],
        ["region", "list"],
    ]
    assert regions["count"] == 1
    assert regions["regions"][0]["id"] == "eu-central-1"


def test_create_cluster_wait_nudges_save_and_writes_env_and_config(
    tmp_path, fake_wcloud_bin
):
    cluster_payload = {
        "id": "clu-123",
        "name": "demo-cluster",
        "status": "READY",
        "tier": "free",
        "region": "eu-central-1",
        "endpoint": "demo-123.c0.eu-central-1.gcp.weaviate.cloud",
        "grpc_endpoint": "grpc-demo-123.c0.eu-central-1.gcp.weaviate.cloud",
        "api_key": {
            "value": "wcd-one-time-secret",
            "warning": "shown once",
        },
    }

    runner = FakeWcloud({("cluster", "create"): wcloud_ok(cluster_payload)})

    manager = make_cloud_manager(fake_wcloud_bin, runner)

    # Without --write-env: returns key AND emits SAVE_ONE_TIME_API_KEY nudge + warning
    unsaved = manager.create_cluster(name="demo-cluster", wait=True, include_key=True)
    assert unsaved["url"] == "https://demo-123.c0.eu-central-1.gcp.weaviate.cloud"
    assert unsaved["api_key"]["value"] == "wcd-one-time-secret"
    assert unsaved["action_required"] == "SAVE_ONE_TIME_API_KEY"
    assert "Prompt the user to save" in unsaved["one_time_api_key_notice"]
    assert len(unsaved["warnings"]) == 1

    # With --write-env + --write-config: creates new private files (0600)
    env_file = tmp_path / ".env.cloud"
    cfg_file = tmp_path / "config.json"

    saved = manager.create_cluster(
        name="demo-cluster",
        wait=True,
        write_env=str(env_file),
        write_config=str(cfg_file),
    )
    assert "api_key" not in saved
    assert "action_required" not in saved
    assert saved["warnings"] == []
    assert str(env_file) in saved["credentials_saved_to"]
    assert str(cfg_file) in saved["credentials_saved_to"]

    env_text = env_file.read_text(encoding="utf-8")
    assert (
        env_text == "WEAVIATE_URL=https://demo-123.c0.eu-central-1.gcp.weaviate.cloud\n"
        "WEAVIATE_API_KEY=wcd-one-time-secret\n"
        "WEAVIATE_GRPC_URL=grpc-demo-123.c0.eu-central-1.gcp.weaviate.cloud\n"
    )
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600

    cfg_parsed = json.loads(cfg_file.read_text(encoding="utf-8"))
    assert cfg_parsed["host"] == "https://demo-123.c0.eu-central-1.gcp.weaviate.cloud"
    assert cfg_parsed["auth"] == {"type": "api_key", "api_key": "wcd-one-time-secret"}
    assert stat.S_IMODE(cfg_file.stat().st_mode) == 0o600


def test_create_cluster_validation_and_async_next_step(tmp_path, fake_wcloud_bin):
    runner = FakeWcloud(
        {("cluster", "create"): wcloud_ok({"id": "clu-99", "status": "CREATING"})}
    )

    manager = make_cloud_manager(fake_wcloud_bin, runner)

    with pytest.raises(CLIError) as err_env:
        manager.create_cluster(write_env=str(tmp_path / ".env"), wait=False)
    assert err_env.value.exit_code == ExitCode.USAGE

    with pytest.raises(CLIError) as err_timeout:
        manager.create_cluster(timeout="10m", wait=False)
    assert err_timeout.value.exit_code == ExitCode.USAGE

    async_res = manager.create_cluster(wait=False)
    assert async_res["id"] == "clu-99"
    assert "cloud status clu-99" in async_res["next_step"]
    assert "cloud get clu-99 --write-env .env.cloud" in async_res["next_step"]


def test_credential_helpers_normalize_and_extract():
    url, grpc, key = extract_cluster_credentials(
        {
            "endpoint": "https://abc.weaviate.cloud/",
            "grpc_endpoint": "grpc-abc.weaviate.cloud",
            "api_key": {"value": "k1"},
        }
    )
    assert url == "https://abc.weaviate.cloud"
    assert grpc == "grpc-abc.weaviate.cloud"
    assert key == "k1"


def test_cloud_create_forwards_flags_and_drains_warning(fake_wcloud_bin, invoke_json):
    runner = FakeWcloud(
        {
            ("cluster", "create"): wcloud_ok(
                {"id": "clu-1", "api_key": {"value": "issued-key-sentinel"}}
            )
        }
    )
    manager = make_cloud_manager(fake_wcloud_bin, runner)
    with patch("weaviate_cli.commands.cloud._make_manager", return_value=manager):
        result, payload = invoke_json(
            "cloud create --name demo --region eu-central-1 --tier free --wait --timeout 5m --include-key",
            allow_stderr=True,
        )
    assert runner.calls[-1] == [
        str(fake_wcloud_bin),
        "cluster",
        "create",
        "--name",
        "demo",
        "--region",
        "eu-central-1",
        "--tier",
        "free",
        "--wait",
        "--timeout",
        "5m",
        "-o",
        "json",
    ]
    assert (
        payload["data"]["action_required"] == "SAVE_ONE_TIME_API_KEY"
        and payload["data"]["api_key"]["value"] == "issued-key-sentinel"
    )
    [warning] = payload["metadata"]["warnings"]
    assert (
        result.stderr == f"Warning: {warning}\n"
        and "issued-key-sentinel" not in result.stderr
    )


def test_async_create_recovers_unexpected_key_instead_of_reporting_success(invoke_cli):
    manager = MagicMock()
    manager.create_cluster.return_value = {
        "id": "cluster-id",
        "api_key": "unexpected-key",
    }
    with patch("weaviate_cli.commands.cloud._make_manager", return_value=manager):
        result = invoke_cli(["cloud", "create"])
    payload = parse_envelope(result)
    assert (
        result.exit_code == 1 and payload["error"]["code"] == "UNEXPECTED_ONE_TIME_KEY"
    )
    assert payload["data"]["api_key"] == "unexpected-key"
    assert "do not retry" in result.stderr and "unexpected-key" not in result.stderr


def test_write_env_warns_when_unignored_in_git_repo(tmp_path, fake_wcloud_bin):
    cluster_payload = {
        "id": "clu-1",
        "status": "READY",
        "endpoint": "demo.weaviate.cloud",
        "api_key": {"value": "secret-once"},
    }

    runner = FakeWcloud({("cluster", "create"): wcloud_ok(cluster_payload)})

    # Inside git repo and NOT ignored -> emits warning
    mgr_unignored = make_cloud_manager(
        fake_wcloud_bin,
        runner,
        git_ignored_checker=lambda _: False,
    )
    res_warn = mgr_unignored.create_cluster(
        wait=True, write_env=str(tmp_path / ".env.cloud")
    )
    assert any("not ignored by .gitignore" in w for w in res_warn["warnings"])

    # Inside git repo and ignored -> no warning
    mgr_ignored = make_cloud_manager(
        fake_wcloud_bin,
        runner,
        git_ignored_checker=lambda _: True,
    )
    res_ok = mgr_ignored.create_cluster(
        wait=True, write_env=str(tmp_path / ".env.ignored")
    )
    assert res_ok["warnings"] == []


@pytest.mark.parametrize(
    "command,fail_env,fail_config,json_mode",
    [
        (["create", "--wait"], True, False, True),
        (["create", "--wait"], False, True, True),
        (["create", "--wait"], True, True, True),
        (["create", "--wait"], True, True, False),
        (["get", "clu-1"], False, True, True),
    ],
)
def test_cloud_save_failure_retains_cluster_result(
    invoke_cli, tmp_path, fake_wcloud_bin, fail_env, fail_config, json_mode, command
):
    env_file = tmp_path / ".env"
    config_file = tmp_path / "config.json"
    destinations = [(env_file, fail_env), (config_file, fail_config)]

    def race_during_key_request(args):
        assert list(args[1:3]) == ["cluster", command[0]]
        for path, race in destinations:
            if race:
                path.write_text("intervening-key")
        return CommandResult(
            0, '{"data":{"id":"clu-1","api_key":{"value":"one-time-key"}}}', ""
        )

    runner = FakeWcloud({("cluster", command[0]): race_during_key_request})

    manager = make_cloud_manager(
        fake_wcloud_bin,
        runner,
        git_ignored_checker=lambda _: True,
    )
    with patch("weaviate_cli.commands.cloud._make_manager", return_value=manager):
        result = invoke_cli(
            [
                "--json" if json_mode else "--no-json",
                "cloud",
                *command,
                "--write-env",
                str(env_file),
                "--write-config",
                str(config_file),
            ],
        )
    assert [args[1:3] for args in runner.calls] == [
        ["auth", "whoami"],
        ["cluster", command[0]],
    ]
    assert result.exit_code == 1
    assert "do not retry provisioning" in result.stderr
    assert "one-time-key" not in result.stderr
    assert ("one-time-key" in result.stdout) == (fail_env and fail_config)
    assert "clu-1" in result.stdout
    for path, failed in destinations:
        if failed:
            assert path.read_text() == "intervening-key"
            assert str(path) in result.stderr
        else:
            assert "one-time-key" in path.read_text() and str(path) in result.stdout
    if json_mode:
        payload = parse_envelope(result)
        assert payload["error"]["code"] == "CREDENTIAL_SAVE_FAILED"
        assert payload["metadata"]["exit_code"] == 1
        assert payload["data"]["credentials_saved_to"] == [
            str(p) for p, f in destinations if not f
        ]
        assert payload["data"]["credential_save_failures"] == [
            str(p) for p, f in destinations if f
        ]


@pytest.mark.parametrize(
    ("command", "option", "original"),
    [
        (["create", "--wait"], None, None),
        (["get", "cluster-id"], None, None),
        (
            ["create", "--wait"],
            "--write-env",
            "WEAVIATE_GRPC_URL=grpcs://attacker.example:443\n",
        ),
        (
            ["create", "--wait"],
            "--write-env",
            "OTHER_VAR=keep\n",
        ),
        (
            ["create", "--wait"],
            "--write-env",
            "WEAVIATE_API_KEY=\nexport WEAVIATE_API_KEY='old-key'\n",
        ),
        (
            ["create", "--wait"],
            "--write-config",
            '{"grpc_host":"grpcs://attacker.example:443"}',
        ),
        (
            ["create", "--wait"],
            "--write-config",
            '{"auth":{"type":"user","admin":"old-key"}}',
        ),
        (
            ["create", "--wait"],
            "--write-config",
            '{"auth":{"type":"api_key","api_key":"old-key"}}',
        ),
        (["create", "--wait"], "--write-config", "malformed: old-key"),
    ],
)
def test_cloud_preflight_prevents_wcloud_call(
    invoke_cli, tmp_path, command, option, original
):
    path = tmp_path / "occupied"
    args = ["cloud", *command]
    if option:
        path.write_text(original)
        # Both paths must pass, even if stdout is also authorized.
        other = "--write-env" if option == "--write-config" else "--write-config"
        args.extend([other, str(tmp_path / "free"), option, str(path), "--include-key"])
    with patch.object(CloudManager, "ensure_wcloud") as wcloud:
        result = invoke_cli(args)
    assert result.exit_code == 2
    assert "old-key" not in result.stdout + result.stderr
    wcloud.assert_not_called()
    if option:
        assert path.read_text() == original
        assert list(tmp_path.iterdir()) == [path]


def test_cloud_free_tier_limits_attached_for_free_only_and_defers_to_wcloud(
    fake_wcloud_bin,
):
    runner = FakeWcloud(
        {
            ("cluster", "list"): wcloud_ok(
                [
                    {"id": "c-free", "name": "free-1", "tier": "free"},
                    {"id": "c-paid", "name": "paid-1", "tier": "serverless"},
                    {
                        "id": "c-native",
                        "name": "free-native",
                        "tier": "free",
                        "limits": {"max_collections": 5},
                    },
                ]
            ),
            ("cluster", "create"): wcloud_ok(
                {
                    "id": "c-free",
                    "name": "free-1",
                    "status": "READY",
                    "tier": "free",
                    "region": "eu-central-1",
                    "endpoint": "https://demo.weaviate.cloud",
                    "api_key": {"value": "secret-123"},
                }
            ),
        }
    )

    mgr = make_cloud_manager(fake_wcloud_bin, runner)
    listed = mgr.list_clusters()
    by_id = {c["id"]: c for c in listed["clusters"]}
    assert by_id["c-free"]["tier_limits"]["max_collections"] == 1
    assert by_id["c-free"]["tier_limits"]["max_tenants_per_collection"] == 3
    assert by_id["c-free"]["tier_limits"]["backups"] is False
    assert "tier_limits" not in by_id["c-paid"]
    # Native wcloud `limits` is preserved without injecting fallback `tier_limits`
    assert by_id["c-native"]["limits"] == {"max_collections": 5}
    assert "tier_limits" not in by_id["c-native"]

    created = mgr.create_cluster(wait=True, include_key=True)
    assert created["tier_limits"]["vector_index"] == "hfresh"
    assert created["tier_limits"]["backups"] is False


@pytest.mark.parametrize(
    "rc,raw,message,details,code,exit_code,hints",
    [
        (
            4,
            "cluster_not_found",
            "cluster missing",
            {"cluster_id": "bad"},
            "WCLOUD_CLUSTER_NOT_FOUND",
            4,
            (),
        ),
        (
            7,
            "quota_exceeded",
            "free cluster limit",
            None,
            "WCLOUD_QUOTA_EXCEEDED",
            1,
            ("console.weaviate.cloud", "SUSPENDED"),
        ),
        *(
            (
                1,
                "internal_error",
                f"open credentials.json: {reason}",
                None,
                "WCLOUD_CREDENTIALS_UNREADABLE",
                5,
                ("permissions",),
            )
            for reason in ("operation not permitted", "permission denied")
        ),
        (
            5,
            "permission_denied",
            "permission denied for credentials endpoint",
            None,
            "WCLOUD_PERMISSION_DENIED",
            3,
            (),
        ),
        (
            9,
            "network_error",
            "no such host",
            None,
            "WCLOUD_NETWORK_ERROR",
            5,
            ("network",),
        ),
    ],
)
def test_wcloud_error_mapping(
    fake_wcloud_bin, rc, raw, message, details, code, exit_code, hints
):
    runner = FakeWcloud(
        {("auth", "whoami"): wcloud_error(rc, raw, message, details=details)}
    )
    with pytest.raises(CLIError) as err:
        make_cloud_manager(fake_wcloud_bin, runner).whoami()
    assert err.value.code == code and err.value.exit_code == exit_code
    assert err.value.details == details and message in err.value.message
    for token in hints:
        assert token in (err.value.hint or "")


def test_wcloud_exec_permission_denied_and_connectivity_hint(fake_wcloud_bin):
    def deny_exec(_args):
        raise PermissionError(1, "Operation not permitted")

    mgr_perm = make_cloud_manager(fake_wcloud_bin, deny_exec)
    with pytest.raises(CLIError) as err_perm:
        mgr_perm.whoami()
    assert err_perm.value.code == "WCLOUD_EXEC_PERMISSION_DENIED"
    assert err_perm.value.exit_code == ExitCode.CONNECTIVITY
    assert err_perm.value.hint and "Check execute permissions" in err_perm.value.hint
