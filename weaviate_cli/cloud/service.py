from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from weaviate_cli.credentials import (
    KeyDestination,
    deliver_one_time_key,
    is_git_ignored,
    require_key_destination,
    reserve_key_file,
)
from weaviate_cli.errors import CLIError, ExitCode

from .installer import (
    Downloader,
    ProgressFn,
    PromptFn,
    WcloudInstaller,
    WhichFn,
    _default_downloader,
    detect_platform,
)
from .wcloud import (
    CommandRunner,
    InteractiveRunner,
    WcloudClient,
    _default_command_runner,
    _default_interactive_runner,
)

FREE_TIER_LIMITS: dict[str, Any] = {
    "max_collections": 1,
    "max_tenants_per_collection": 3,
    "max_objects": 100_000,
    "vector_index": "hfresh",
    "region": "eu-central-1",
    "cloud_provider": "aws",
    "backups": False,
    "high_availability": False,
    "max_free_clusters_per_user": 1,
    "delete_or_wake": "console_only",
    "console_url": "https://console.weaviate.cloud",
}

FREE_TIER_LIMITS_SUMMARY = (
    "1 collection, 3 tenants/collection, 100,000 objects, hfresh vector index only, "
    "no backups or HA, 1 free cluster/user; delete/wake at https://console.weaviate.cloud."
)


def _attach_tier_limits(cluster: dict[str, Any]) -> dict[str, Any]:
    """Attach free-tier limits metadata when wcloud does not return structured limits."""
    tier = str(cluster.get("tier") or "").strip().lower()
    if tier == "free" and "limits" not in cluster and "tier_limits" not in cluster:
        return {**cluster, "tier_limits": dict(FREE_TIER_LIMITS)}
    return cluster


GitIgnoredChecker = Callable[[Path], bool | None]


def _normalize_https_endpoint(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip().rstrip("/")
    if not cleaned:
        return None
    if "://" not in cleaned:
        return f"https://{cleaned}"
    return cleaned


def extract_cluster_credentials(
    cluster: Mapping[str, Any],
) -> tuple[str | None, str | None, str | None]:
    """Extract (url, grpc_url, one_time_api_key) from a wcloud cluster payload."""
    url = _normalize_https_endpoint(cluster.get("endpoint") or cluster.get("url"))
    raw_grpc = cluster.get("grpc_endpoint") or cluster.get("grpc_url")
    grpc_url = (
        str(raw_grpc).strip()
        if isinstance(raw_grpc, str) and raw_grpc.strip()
        else None
    )

    raw_key = cluster.get("api_key")
    api_key: str | None = None
    if isinstance(raw_key, dict):
        val = raw_key.get("value")
        if isinstance(val, str) and val.strip():
            api_key = val.strip()
    elif isinstance(raw_key, str) and raw_key.strip():
        api_key = raw_key.strip()

    return url, grpc_url, api_key


class CloudManager:
    """Delegate Weaviate Cloud operations to `wcloud` with safe install, auth, and key capture."""

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        runner: CommandRunner | None = None,
        interactive_runner: InteractiveRunner | None = None,
        downloader: Downloader | None = None,
        which_fn: WhichFn = shutil.which,
        platform_fn: Callable[[], tuple[str, str]] = detect_platform,
        is_interactive: bool | None = None,
        prompt_fn: PromptFn | None = None,
        progress_callback: ProgressFn | None = None,
        git_ignored_checker: GitIgnoredChecker | None = None,
    ) -> None:
        self._is_interactive = (
            (sys.stdin.isatty() and sys.stdout.isatty())
            if is_interactive is None
            else is_interactive
        )
        self._installer = WcloudInstaller(
            os.environ if env is None else env,
            which_fn,
            platform_fn,
            downloader or _default_downloader,
            self._confirm_tty,
            self._emit_progress,
        )
        self._client = WcloudClient(
            runner or _default_command_runner,
            interactive_runner or _default_interactive_runner,
            self._is_interactive,
            self._confirm_tty,
        )
        self._prompt_fn = prompt_fn
        self._progress = progress_callback
        self._git_ignored_checker: GitIgnoredChecker = (
            is_git_ignored if git_ignored_checker is None else git_ignored_checker
        )

    def _emit_progress(self, message: str) -> None:
        if self._progress is not None:
            self._progress(message)

    def _confirm_tty(self, prompt_text: str) -> bool:
        if not self._is_interactive or self._prompt_fn is None:
            return False
        return bool(self._prompt_fn(prompt_text))

    def resolve_wcloud_binary(self) -> tuple[Path, str] | None:
        return self._installer.resolve_wcloud_binary()

    def install_wcloud(
        self, *, install_dir: str | Path | None = None, force: bool = False
    ) -> dict[str, Any]:
        return self._installer.install_wcloud(install_dir=install_dir, force=force)

    def ensure_wcloud(self, *, allow_install: bool = False) -> tuple[Path, str]:
        return self._installer.ensure_wcloud(allow_install=allow_install)

    def login(
        self,
        *,
        no_launch_browser: bool = False,
        timeout: str | None = None,
        allow_install: bool = False,
    ) -> dict[str, Any]:
        wcloud_bin, source = self.ensure_wcloud(allow_install=allow_install)
        self._client.run_interactive_login(
            wcloud_bin,
            no_launch_browser=no_launch_browser,
            timeout=timeout,
        )
        whoami = self._client.invoke_json(wcloud_bin, ["auth", "whoami"]).get("data")
        return {
            "authenticated": True,
            "identity": whoami if isinstance(whoami, dict) else {},
            "wcloud_path": str(wcloud_bin),
            "wcloud_source": source,
        }

    def whoami(self, *, allow_install: bool = False) -> dict[str, Any]:
        wcloud_bin, source = self.ensure_wcloud(allow_install=allow_install)
        envelope = self._client.invoke_json(wcloud_bin, ["auth", "whoami"])
        data = envelope.get("data")
        result = dict(data) if isinstance(data, dict) else {"identity": data}
        result["wcloud_path"] = str(wcloud_bin)
        result["wcloud_source"] = source
        return result

    def logout(self, *, allow_install: bool = False) -> dict[str, Any]:
        wcloud_bin, _ = self.ensure_wcloud(allow_install=allow_install)
        envelope = self._client.invoke_json(wcloud_bin, ["auth", "logout"])
        data = envelope.get("data")
        if isinstance(data, dict):
            return {"logged_out": True, **data}
        return {"logged_out": True}

    def list_regions(self, *, allow_install: bool = False) -> dict[str, Any]:
        wcloud_bin, _ = self.ensure_wcloud(allow_install=allow_install)
        self._client.ensure_authenticated(wcloud_bin)
        envelope = self._client.invoke_json(wcloud_bin, ["region", "list"])
        regions = envelope.get("data")
        region_list = regions if isinstance(regions, list) else []
        return {"regions": region_list, "count": len(region_list)}

    def _attach_credential_handling(
        self,
        cluster: dict[str, Any],
        *,
        destinations: list[KeyDestination],
        include_key: bool,
        waited: bool,
    ) -> tuple[dict[str, Any], list[str]]:
        warnings: list[str] = []
        url, grpc_url, api_key = extract_cluster_credentials(cluster)
        enriched = _attach_tier_limits(dict(cluster))
        if url:
            enriched["url"] = url
        if grpc_url:
            enriched["grpc_url"] = grpc_url

        saved_paths: list[str] = []
        if api_key is not None:
            delivery = deliver_one_time_key(
                api_key, destinations, url=url, grpc_url=grpc_url
            )
            failed_paths = [str(destination.path) for destination in delivery.failed]
            for destination in destinations:
                if destination.retained_original:
                    warnings.append(
                        f"Previous file retained at '{destination.retained_original}'."
                    )
                if destination in delivery.failed:
                    continue
                written = destination.path
                saved_paths.append(str(written))
                if destination.kind == "env":
                    enriched["next_step"] = f"weaviatectl --env-file {written} status"
                if self._git_ignored_checker(written) is False:
                    warnings.append(
                        f"'{written}' is inside a Git repository and is not ignored by "
                        ".gitignore. Add it to .gitignore before committing so your API "
                        "key is not exposed."
                    )

            if failed_paths:
                enriched["credential_save_failures"] = failed_paths
            enriched["credentials_saved_to"] = saved_paths
            if saved_paths:
                joined = ", ".join(saved_paths)
                enriched["one_time_api_key_notice"] = (
                    f"One-time admin API key was saved to {joined} (mode 0600). "
                    "Weaviate Cloud displays this key only once — keep that file "
                    "secret (gitignored) and back it up if needed."
                )
                if not include_key:
                    enriched.pop("api_key", None)
            else:
                notice = (
                    "IMPORTANT: This admin API key is displayed ONCE by Weaviate Cloud "
                    "and is NOT stored by wcloud or weaviatectl. Prompt the user to "
                    "save WEAVIATE_URL and WEAVIATE_API_KEY immediately (for example, "
                    "in a gitignored .env file or password manager) — it cannot be "
                    "retrieved again."
                )
                enriched["action_required"] = "SAVE_ONE_TIME_API_KEY"
                enriched["one_time_api_key_notice"] = notice
                warnings.append(notice)
        elif not waited and cluster.get("id"):
            cid = cluster["id"]
            enriched["next_step"] = (
                f"Poll 'weaviatectl cloud status {cid}' until READY, then run "
                f"'weaviatectl cloud get {cid} --write-env .env.cloud' to retrieve and "
                "save the one-time admin API key."
            )

        return enriched, warnings

    def _key_bearing_cluster_call(
        self,
        args: list[str],
        *,
        write_env: str | None,
        write_config: str | None,
        include_key: bool,
        allow_install: bool,
        waited: bool,
    ) -> dict[str, Any]:
        if waited:
            require_key_destination(
                bool(write_env or write_config or include_key),
                "--write-env, --write-config or --include-key",
            )
        with ExitStack() as reservations:
            destinations = []
            if write_env:
                destinations.append(
                    reservations.enter_context(reserve_key_file(write_env, "env"))
                )
            if write_config:
                destinations.append(
                    reservations.enter_context(reserve_key_file(write_config, "config"))
                )
            wcloud_bin, _ = self.ensure_wcloud(allow_install=allow_install)
            self._client.ensure_authenticated(wcloud_bin)
            if args[:2] == ["cluster", "create"] and waited:
                self._emit_progress(
                    "Creating Weaviate Cloud cluster and waiting for READY (this may take several minutes)..."
                )
            envelope = self._client.invoke_json(wcloud_bin, args)
            raw_cluster = envelope.get("data")
            enriched, warnings = self._attach_credential_handling(
                raw_cluster if isinstance(raw_cluster, dict) else {},
                destinations=destinations,
                include_key=include_key,
                waited=waited,
            )
            enriched["warnings"] = warnings
            return enriched

    def create_cluster(
        self,
        *,
        name: str | None = None,
        region: str | None = None,
        tier: str | None = None,
        wait: bool = False,
        timeout: str | None = None,
        include_key: bool = False,
        write_env: str | None = None,
        write_config: str | None = None,
        allow_install: bool = False,
    ) -> dict[str, Any]:
        if timeout and not wait:
            raise CLIError(
                code="USAGE_ERROR",
                message="--timeout requires --wait.",
                exit_code=ExitCode.USAGE,
                hint="Use --wait with a key destination, for example --wait --timeout 15m --write-env .env.cloud.",
            )
        if (write_env or write_config or include_key) and not wait:
            raise CLIError(
                code="USAGE_ERROR",
                message="Key destination options require --wait on 'cloud create'.",
                exit_code=ExitCode.USAGE,
                hint=(
                    "Pass --wait to capture the one-time API key upon creation, or "
                    "omit --write-env and later run 'weaviatectl cloud get <id> --write-env .env.cloud' "
                    "once the cluster is READY."
                ),
            )

        args = ["cluster", "create"]
        if name:
            args.extend(["--name", name])
        if region:
            args.extend(["--region", region])
        if tier:
            args.extend(["--tier", tier])
        if wait:
            args.append("--wait")
        if timeout:
            args.extend(["--timeout", timeout])

        return self._key_bearing_cluster_call(
            args,
            write_env=write_env,
            write_config=write_config,
            include_key=include_key,
            allow_install=allow_install,
            waited=wait,
        )

    def list_clusters(self, *, allow_install: bool = False) -> dict[str, Any]:
        wcloud_bin, _ = self.ensure_wcloud(allow_install=allow_install)
        self._client.ensure_authenticated(wcloud_bin)
        envelope = self._client.invoke_json(wcloud_bin, ["cluster", "list"])
        clusters = envelope.get("data")
        cluster_list = (
            [_attach_tier_limits(c) if isinstance(c, dict) else c for c in clusters]
            if isinstance(clusters, list)
            else []
        )
        return {"clusters": cluster_list, "count": len(cluster_list)}

    def get_cluster(
        self,
        cluster_id: str,
        *,
        write_env: str | None = None,
        write_config: str | None = None,
        include_key: bool = False,
        allow_install: bool = False,
    ) -> dict[str, Any]:
        return self._key_bearing_cluster_call(
            ["cluster", "get", cluster_id],
            write_env=write_env,
            write_config=write_config,
            include_key=include_key,
            allow_install=allow_install,
            waited=True,
        )

    def cluster_status(
        self, cluster_id: str, *, allow_install: bool = False
    ) -> dict[str, Any]:
        wcloud_bin, _ = self.ensure_wcloud(allow_install=allow_install)
        self._client.ensure_authenticated(wcloud_bin)
        envelope = self._client.invoke_json(
            wcloud_bin, ["cluster", "status", cluster_id]
        )
        data = envelope.get("data")
        if isinstance(data, dict):
            return {"id": cluster_id, **data}
        return {"id": cluster_id, "status": data}
