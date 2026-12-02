from __future__ import annotations

import contextlib
import hashlib
import io
import os
import platform
import tarfile
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import httpx

from weaviate_cli.errors import CLIError, ExitCode

WCLOUD_VERSION = "0.1.4"
WCLOUD_RELEASE_BASE_URL = (
    f"https://github.com/weaviate/weaviate-cloud/releases/download/v{WCLOUD_VERSION}"
)

# Pinned release archive names and SHA-256 digests from wcloud v0.1.4 checksums.txt.
WCLOUD_ASSETS: dict[tuple[str, str], tuple[str, str]] = {
    ("darwin", "amd64"): (
        f"weaviate-cloud_{WCLOUD_VERSION}_darwin_amd64.tar.gz",
        "69723755903052d713e2707d0e56e96d707b841020e929f54a2cff416053cf8e",
    ),
    ("darwin", "arm64"): (
        f"weaviate-cloud_{WCLOUD_VERSION}_darwin_arm64.tar.gz",
        "c23aebc03c8e5c639d5da5749ddede2ca39966bf66b29e10086f9d167c51735f",
    ),
    ("linux", "amd64"): (
        f"weaviate-cloud_{WCLOUD_VERSION}_linux_amd64.tar.gz",
        "83aabc2b742012172e23cebef524ec41a776e88e43ba55e5d4240fc822525724",
    ),
    ("linux", "arm64"): (
        f"weaviate-cloud_{WCLOUD_VERSION}_linux_arm64.tar.gz",
        "540bce2c319c1d1c0450b02d2126d20fec689e5425d6b575d55c6a855d7dff7e",
    ),
    ("windows", "amd64"): (
        f"weaviate-cloud_{WCLOUD_VERSION}_windows_amd64.zip",
        "c4348bfd3d201f70e72f407c3d0a5b90493186f78e6a2d1132103cbd2e3f24d0",
    ),
}

WCLOUD_INSTALL_HINT = (
    "Install wcloud via 'weaviatectl cloud install-wcloud' (SHA-256 verified), "
    "'brew install weaviate/tap/weaviate-cloud', 'npm install -g weaviate-cloud', "
    "or point WEAVIATE_WCLOUD_PATH to an existing binary."
)

Downloader = Callable[[str], bytes]
PromptFn = Callable[[str], bool]
ProgressFn = Callable[[str], None]
WhichFn = Callable[[str], str | None]


def _default_downloader(url: str) -> bytes:
    try:
        response = httpx.get(url, follow_redirects=True, timeout=60.0)
        response.raise_for_status()
        return response.content
    except httpx.HTTPError as exc:
        raise CLIError(
            code="WCLOUD_DOWNLOAD_FAILED",
            message=f"Failed to download wcloud from '{url}': {exc}",
            exit_code=ExitCode.CONNECTIVITY,
            hint=(
                "Verify outbound network access to github.com, or install wcloud "
                "manually via Homebrew ('brew install weaviate/tap/weaviate-cloud') "
                "or npm ('npm install -g weaviate-cloud')."
            ),
        ) from exc


def detect_platform() -> tuple[str, str]:
    """Return normalized (os, arch) matching wcloud GitHub release asset naming."""
    sys_name = platform.system().lower()
    if sys_name.startswith("darwin"):
        os_name = "darwin"
    elif sys_name.startswith("linux"):
        os_name = "linux"
    elif sys_name.startswith("win"):
        os_name = "windows"
    else:
        os_name = sys_name

    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        arch = "amd64"
    elif machine in ("arm64", "aarch64"):
        arch = "arm64"
    else:
        arch = machine
    return os_name, arch


def default_wcloud_cache_dir(env: Mapping[str, str] | None = None) -> Path:
    """Return the managed cache directory for `wcloud`."""
    source_env = os.environ if env is None else env
    explicit = source_env.get("WEAVIATE_CLI_CACHE_DIR", "").strip()
    if explicit:
        return Path(explicit) / "bin"
    xdg = source_env.get("XDG_CACHE_HOME", "").strip()
    if xdg:
        return Path(xdg) / "weaviate-cli" / "bin"
    home = source_env.get("HOME") or str(Path.home())
    return Path(home) / ".cache" / "weaviate-cli" / "bin"


def _binary_filename(os_name: str) -> str:
    return "wcloud.exe" if os_name == "windows" else "wcloud"


def _extract_wcloud_binary(
    archive_bytes: bytes, *, asset_name: str, binary_name: str
) -> bytes:
    """Safely extract the `wcloud` binary bytes from a .tar.gz or .zip release archive."""
    if asset_name.endswith(".tar.gz"):
        try:
            with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    if Path(member.name).name == binary_name:
                        extracted = tf.extractfile(member)
                        if extracted is not None:
                            return extracted.read()
        except (tarfile.TarError, EOFError) as exc:
            raise CLIError(
                code="WCLOUD_EXTRACT_FAILED",
                message=f"Failed to extract '{asset_name}': {exc}",
                exit_code=ExitCode.RUNTIME,
            ) from exc
    elif asset_name.endswith(".zip"):
        try:
            with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    if Path(info.filename).name == binary_name:
                        return zf.read(info)
        except zipfile.BadZipFile as exc:
            raise CLIError(
                code="WCLOUD_EXTRACT_FAILED",
                message=f"Failed to extract '{asset_name}': {exc}",
                exit_code=ExitCode.RUNTIME,
            ) from exc

    raise CLIError(
        code="WCLOUD_EXTRACT_FAILED",
        message=f"Release archive '{asset_name}' did not contain '{binary_name}'.",
        exit_code=ExitCode.RUNTIME,
    )


class WcloudInstaller:
    def __init__(
        self,
        env: Mapping[str, str],
        which: WhichFn,
        platform_fn: Callable[[], tuple[str, str]],
        downloader: Downloader,
        confirm: PromptFn,
        progress: ProgressFn,
    ):
        self._env = env
        self._which = which
        self._platform_fn = platform_fn
        self._downloader = downloader
        self._confirm_tty = confirm
        self._emit_progress = progress

    def resolve_wcloud_binary(self) -> tuple[Path, str] | None:
        """Resolve `wcloud` user-first: WEAVIATE_WCLOUD_PATH > $PATH > managed cache."""
        override = self._env.get("WEAVIATE_WCLOUD_PATH", "").strip()
        if override:
            override_path = Path(override)
            if override_path.is_file() and os.access(override_path, os.X_OK):
                return override_path, "env_override"
            raise CLIError(
                code="WCLOUD_NOT_FOUND",
                message=f"WEAVIATE_WCLOUD_PATH points to '{override}', which is missing or not executable.",
                exit_code=ExitCode.CONNECTIVITY,
                hint="Fix WEAVIATE_WCLOUD_PATH or unset it to let weaviatectl resolve wcloud automatically.",
            )

        from_path = self._which("wcloud")
        if from_path:
            return Path(from_path), "path"

        os_name, _ = self._platform_fn()
        cached = default_wcloud_cache_dir(self._env) / _binary_filename(os_name)
        if cached.is_file() and os.access(cached, os.X_OK):
            return cached, "managed_cache"

        return None

    def install_wcloud(
        self, *, install_dir: str | Path | None = None, force: bool = False
    ) -> dict[str, Any]:
        """Download, SHA-256 verify, and install pinned `wcloud` binary into the cache dir."""
        os_name, arch = self._platform_fn()
        asset_entry = WCLOUD_ASSETS.get((os_name, arch))
        if asset_entry is None:
            raise CLIError(
                code="WCLOUD_UNSUPPORTED_PLATFORM",
                message=f"No prebuilt wcloud v{WCLOUD_VERSION} binary is available for {os_name}/{arch}.",
                exit_code=ExitCode.USAGE,
                hint="Install wcloud from source via 'go install github.com/weaviate/weaviate-cloud/cmd/wcloud@latest'.",
            )

        asset_name, expected_sha256 = asset_entry
        binary_name = _binary_filename(os_name)
        target_dir = (
            Path(install_dir)
            if install_dir is not None
            else default_wcloud_cache_dir(self._env)
        )
        dest_path = target_dir / binary_name

        if dest_path.is_file() and os.access(dest_path, os.X_OK) and not force:
            return {
                "version": WCLOUD_VERSION,
                "path": str(dest_path),
                "platform": f"{os_name}/{arch}",
                "sha256": expected_sha256,
                "already_installed": True,
            }

        download_url = f"{WCLOUD_RELEASE_BASE_URL}/{asset_name}"
        self._emit_progress(
            f"Downloading wcloud v{WCLOUD_VERSION} ({os_name}/{arch})..."
        )
        archive_bytes = self._downloader(download_url)

        actual_sha256 = hashlib.sha256(archive_bytes).hexdigest()
        if actual_sha256.lower() != expected_sha256.lower():
            raise CLIError(
                code="WCLOUD_CHECKSUM_MISMATCH",
                message=(
                    f"SHA-256 verification failed for '{asset_name}': "
                    f"expected {expected_sha256}, got {actual_sha256}."
                ),
                exit_code=ExitCode.CONNECTIVITY,
                hint=(
                    "Refusing to install unverified binary. Try again or install via "
                    "'brew install weaviate/tap/weaviate-cloud'."
                ),
            )

        binary_bytes = _extract_wcloud_binary(
            archive_bytes, asset_name=asset_name, binary_name=binary_name
        )

        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                dir=target_dir, prefix=".wcloud-", delete=False
            ) as tmp:
                tmp.write(binary_bytes)
                tmp_path = Path(tmp.name)
            with contextlib.suppress(OSError):
                os.chmod(tmp_path, 0o755)
            os.replace(tmp_path, dest_path)
        except OSError as exc:
            raise CLIError(
                code="WCLOUD_INSTALL_FAILED",
                message=f"Failed to write wcloud binary to '{dest_path}': {exc}",
                exit_code=ExitCode.RUNTIME,
                hint="Pass --dir <writable-path> or install wcloud on $PATH.",
            ) from exc

        return {
            "version": WCLOUD_VERSION,
            "path": str(dest_path),
            "platform": f"{os_name}/{arch}",
            "sha256": actual_sha256,
            "already_installed": False,
        }

    def ensure_wcloud(self, *, allow_install: bool = False) -> tuple[Path, str]:
        """Resolve `wcloud`, optionally installing via --install-wcloud or interactive TTY prompt."""
        resolved = self.resolve_wcloud_binary()
        if resolved is not None:
            return resolved

        if allow_install:
            installed = self.install_wcloud()
            return Path(installed["path"]), "managed_cache"

        if self._confirm_tty(
            f"wcloud was not found. Download and install wcloud v{WCLOUD_VERSION} "
            "(SHA-256 verified) into cache now?"
        ):
            installed = self.install_wcloud()
            return Path(installed["path"]), "managed_cache"

        raise CLIError(
            code="WCLOUD_NOT_FOUND",
            message="The 'wcloud' CLI binary was not found on PATH or in the managed cache.",
            exit_code=ExitCode.CONNECTIVITY,
            hint=WCLOUD_INSTALL_HINT,
        )
