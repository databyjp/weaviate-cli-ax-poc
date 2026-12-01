from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.subprocess_runner import CommandResult
from weaviate_cli.subprocess_runner import CommandRunner as SubprocessRunner

from .installer import WCLOUD_INSTALL_HINT, PromptFn

CommandRunner = SubprocessRunner[[]]
InteractiveRunner = Callable[[Sequence[str]], int]


def _default_command_runner(args: Sequence[str]) -> CommandResult:
    completed = subprocess.run(
        list(args),
        capture_output=True,
        text=True,
        check=False,
    )
    return CommandResult(
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )


def _default_interactive_runner(args: Sequence[str]) -> int:
    completed = subprocess.run(list(args), check=False)
    return completed.returncode


def _map_wcloud_exit_code(rc: int, error_code: str) -> ExitCode:
    code_lower = error_code.lower()
    if rc == 2 or code_lower in ("validation_failed", "invalid_argument"):
        return ExitCode.USAGE
    if rc in (3, 5) or code_lower in (
        "auth_required",
        "permission_denied",
        "access_restricted",
    ):
        return ExitCode.AUTH
    if rc in (4, 6) or "not_found" in code_lower or "already_exists" in code_lower:
        return ExitCode.NOT_FOUND
    if rc == 9 or code_lower in ("service_unavailable", "network_error"):
        return ExitCode.CONNECTIVITY
    return ExitCode.RUNTIME


def _parse_wcloud_envelope(stdout: str) -> dict[str, Any] | None:
    stripped = stdout.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _classify_wcloud_error(
    result: CommandResult, envelope: dict[str, Any] | None
) -> CLIError:
    err_obj = (
        envelope.get("error")
        if isinstance(envelope, dict) and isinstance(envelope.get("error"), dict)
        else None
    )
    raw_code = str(err_obj.get("code") or "") if err_obj else ""
    message = (
        str(err_obj.get("message") or "")
        if err_obj
        else (result.stderr or result.stdout).strip()
        or f"wcloud exited with status {result.returncode}."
    )
    details = (
        err_obj.get("details")
        if err_obj and isinstance(err_obj.get("details"), dict)
        else None
    )
    exit_code = _map_wcloud_exit_code(result.returncode, raw_code)
    normalized_code = (
        "WCLOUD_AUTH_REQUIRED"
        if raw_code.lower() == "auth_required" or result.returncode == 3
        else f"WCLOUD_{raw_code.upper()}"
        if raw_code
        else "WCLOUD_ERROR"
    )
    lower_msg = message.lower()
    is_local_creds_perm_error = (
        normalized_code in {"WCLOUD_INTERNAL_ERROR", "WCLOUD_ERROR"}
        and "credentials" in lower_msg
        and ("operation not permitted" in lower_msg or "permission denied" in lower_msg)
    )
    if is_local_creds_perm_error:
        normalized_code = "WCLOUD_CREDENTIALS_UNREADABLE"
        exit_code = ExitCode.CONNECTIVITY
        hint: str | None = (
            "wcloud could not access its local credentials file. Check file "
            "permissions, or if running inside a restricted shell or agent "
            "sandbox, allow access to wcloud's config directory or run this "
            "command outside the sandbox."
        )
    elif normalized_code == "WCLOUD_AUTH_REQUIRED":
        hint = (
            "Run 'weaviatectl cloud login' (or 'wcloud auth login') in an "
            "interactive terminal with a browser."
        )
    elif normalized_code == "WCLOUD_QUOTA_EXCEEDED":
        hint = (
            "Weaviate Cloud allows 1 free cluster per user across all "
            "organizations (including SUSPENDED clusters). Manage or delete "
            "existing clusters at https://console.weaviate.cloud."
        )
    elif exit_code == ExitCode.CONNECTIVITY:
        hint = (
            "Verify network access to Weaviate Cloud (check connectivity, "
            "proxy/firewall settings, or whether a restricted shell or sandbox "
            "is blocking outbound requests)."
        )
    else:
        hint = None
    return CLIError(
        code=normalized_code,
        message=message,
        exit_code=exit_code,
        hint=hint,
        details=details,
    )


class WcloudClient:
    def __init__(
        self,
        runner: CommandRunner,
        interactive_runner: InteractiveRunner,
        is_interactive: bool,
        confirm: PromptFn,
    ):
        self._runner = runner
        self._interactive_runner = interactive_runner
        self._is_interactive = is_interactive
        self._confirm_tty = confirm

    def invoke_json(self, wcloud_bin: Path, args: Sequence[str]) -> dict[str, Any]:
        cmd = [str(wcloud_bin), *args, "-o", "json"]
        try:
            result = self._runner(cmd)
        except FileNotFoundError as exc:
            raise CLIError(
                code="WCLOUD_NOT_FOUND",
                message=f"Could not execute wcloud at '{wcloud_bin}'.",
                exit_code=ExitCode.CONNECTIVITY,
                hint=WCLOUD_INSTALL_HINT,
            ) from exc
        except PermissionError as exc:
            raise CLIError(
                code="WCLOUD_EXEC_PERMISSION_DENIED",
                message=f"Could not execute wcloud at '{wcloud_bin}': permission denied.",
                exit_code=ExitCode.CONNECTIVITY,
                hint=(
                    "Check execute permissions on the wcloud binary, or if running "
                    "in a restricted shell or agent sandbox, allow execution or run "
                    "outside the sandbox."
                ),
            ) from exc

        envelope = _parse_wcloud_envelope(result.stdout)
        if result.returncode != 0:
            raise _classify_wcloud_error(result, envelope)

        if envelope is None:
            return {"data": result.stdout.strip(), "metadata": {}}
        return envelope

    def ensure_authenticated(self, wcloud_bin: Path) -> None:
        """Pre-check `wcloud auth whoami` to prevent headless OAuth browser hangs."""
        try:
            self.invoke_json(wcloud_bin, ["auth", "whoami"])
        except CLIError as exc:
            if exc.code != "WCLOUD_AUTH_REQUIRED":
                raise
            if self._confirm_tty(
                "Not logged in to Weaviate Cloud. Launch browser OAuth login now?"
            ):
                self.run_interactive_login(wcloud_bin)
                self.invoke_json(wcloud_bin, ["auth", "whoami"])
                return
            raise

    def run_interactive_login(
        self,
        wcloud_bin: Path,
        *,
        no_launch_browser: bool = False,
        timeout: str | None = None,
    ) -> None:
        if not self._is_interactive:
            raise CLIError(
                code="WCLOUD_AUTH_INTERACTIVE_REQUIRED",
                message=(
                    "Weaviate Cloud login uses a browser OAuth 2.0 loopback on 127.0.0.1 "
                    "and cannot run in a non-interactive shell."
                ),
                exit_code=ExitCode.AUTH,
                hint=(
                    "Ask the user to run 'weaviatectl cloud login' (or 'wcloud auth login') "
                    "in an interactive terminal with a local browser."
                ),
            )
        cmd = [str(wcloud_bin), "auth", "login"]
        if no_launch_browser:
            cmd.append("--no-launch-browser")
        if timeout:
            cmd.extend(["--timeout", timeout])
        try:
            rc = self._interactive_runner(cmd)
        except PermissionError as exc:
            raise CLIError(
                code="WCLOUD_EXEC_PERMISSION_DENIED",
                message=f"Could not execute wcloud at '{wcloud_bin}': permission denied.",
                exit_code=ExitCode.CONNECTIVITY,
                hint=(
                    "Check execute permissions on the wcloud binary, or if running "
                    "in a restricted shell or agent sandbox, allow execution or run "
                    "outside the sandbox."
                ),
            ) from exc
        if rc != 0:
            raise CLIError(
                code="WCLOUD_AUTH_FAILED",
                message=f"wcloud auth login exited with status {rc}.",
                exit_code=ExitCode.AUTH,
                hint="Retry 'weaviatectl cloud login' and complete sign-in in your browser.",
            )
