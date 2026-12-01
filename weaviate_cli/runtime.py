"""Shared CLI runtime: JSON envelope, TTY detection, stream hygiene, and error handling."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NoReturn

import click

from weaviate_cli.errors import CLIError, ExitCode, classify_exception
from weaviate_cli.sdk_warnings import prepare_sdk

if TYPE_CHECKING:
    from weaviate import WeaviateClient

HELP_OPTION_NAMES = ["-h", "--help"]
DEFAULT_CONTEXT_SETTINGS: dict[str, Any] = {"help_option_names": HELP_OPTION_NAMES}
leaf_json_option = click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
)


dry_run_option = click.option(
    "--dry-run",
    is_flag=True,
    help="Preview the change on the resolved cluster without writing.",
)
validate_option = click.option(
    "--validate",
    is_flag=True,
    help="Validate the supplied definition locally without connecting.",
)


@dataclass
class RuntimeContext:
    """Per-invocation output configuration and accumulated warnings."""

    json_output: bool
    warnings: list[str] = field(default_factory=list)
    explicit_json: bool | None = None


def resolve_json_output(explicit: bool | None) -> bool:
    """Resolve JSON mode: explicit flag wins, otherwise auto-enable when stdout is not a TTY."""
    if explicit is not None:
        return explicit
    return not sys.stdout.isatty()


def get_runtime(
    ctx: click.Context | None, *, json_override: bool | None = None
) -> RuntimeContext:
    """Fetch the RuntimeContext from Click context, applying any subcommand override."""
    if ctx is not None and isinstance(ctx.obj, dict) and "runtime" in ctx.obj:
        runtime: RuntimeContext = ctx.obj["runtime"]
        if json_override is not None:
            return RuntimeContext(
                json_output=json_override,
                warnings=runtime.warnings,
                explicit_json=json_override,
            )
        return runtime
    return RuntimeContext(
        json_output=resolve_json_output(json_override),
        explicit_json=json_override,
    )


def emit_warning(runtime: RuntimeContext, message: str) -> None:
    """Record a warning and route it strictly to stderr."""
    runtime.warnings.append(message)
    click.echo(f"Warning: {message}", err=True)


@contextmanager
def sdk_client(
    ctx: click.Context, runtime: RuntimeContext
) -> Generator[WeaviateClient, None, None]:
    """Yield a client and report close failures as warnings, preserving operation errors.

    Emit the final result after leaving the block so it includes any cleanup warning.
    """
    from weaviate_cli.utils import get_client_from_context

    if "config" not in ctx.obj and "load_config" in ctx.obj:
        ctx.obj["config"] = ctx.obj["load_config"]()
    client = get_client_from_context(ctx)
    try:
        yield client
    finally:
        try:
            client.close()
        except Exception:
            emit_warning(runtime, "Could not close the Weaviate client.")


def build_envelope(
    *,
    data: Any,
    error: dict[str, Any] | None,
    command: str,
    exit_code: ExitCode,
    warnings: Sequence[str] = (),
) -> dict[str, Any]:
    """Construct the standard data/error/metadata JSON envelope matching wcloud."""
    metadata: dict[str, Any] = {
        "command": command,
        "exit_code": int(exit_code),
    }
    if warnings:
        metadata["warnings"] = list(warnings)
    return {
        "data": data,
        "error": error,
        "metadata": metadata,
    }


def emit_success(
    runtime: RuntimeContext,
    data: Any,
    *,
    command: str,
    text_renderer: Callable[[], None] | None = None,
) -> None:
    """Write successful command output to stdout (JSON envelope or human text)."""
    if runtime.json_output:
        envelope = build_envelope(
            data=data,
            error=None,
            command=command,
            exit_code=ExitCode.OK,
            warnings=runtime.warnings,
        )
        click.echo(json.dumps(envelope, indent=2, default=str))
        return

    if text_renderer is not None:
        text_renderer()
    else:
        click.echo(json.dumps(data, indent=2, default=str))


def emit_valid_input(runtime: RuntimeContext, command: str, **details: Any) -> None:
    """Report local validation without implying cluster compatibility."""
    message = "Input valid; cluster not checked"
    emit_success(
        runtime,
        {"valid": True, "cluster_checked": False, "message": message, **details},
        command=command,
        text_renderer=lambda: click.echo(message),
    )


def emit_dry_run(
    ctx: click.Context,
    runtime: RuntimeContext,
    command: str,
    *,
    action: str,
    message: str,
    text_details: dict[str, Any] | None = None,
    **details: Any,
) -> None:
    """Report a read-only observation with the resolved REST endpoint and prospective action."""
    target = ctx.obj["config"].rest_base_url

    def render() -> None:
        click.echo(f"{target}: {message}")
        if text_details is not None:
            click.echo(json.dumps(text_details, indent=2, ensure_ascii=False))

    emit_success(
        runtime,
        {
            "dry_run": True,
            "cluster_checked": True,
            "target": target,
            "action": action,
            "message": message,
            **details,
        },
        command=command,
        text_renderer=render,
    )


def emit_success_message(runtime: RuntimeContext, command: str, message: str) -> None:
    """Emit a mutation's success message, or its status and message in JSON mode."""
    emit_success(
        runtime,
        {"status": "success", "message": message},
        command=command,
        text_renderer=lambda: click.echo(message),
    )


def emit_error(
    runtime: RuntimeContext,
    error: CLIError,
    *,
    command: str,
    data: Any = None,
) -> NoReturn:
    """Emit an error and exit. JSON output can retain data from a completed operation."""
    if runtime.json_output:
        envelope = build_envelope(
            data=data,
            error=error.to_dict(),
            command=command,
            exit_code=error.exit_code,
            warnings=runtime.warnings,
        )
        click.echo(json.dumps(envelope, indent=2, default=str))
        sys.exit(int(error.exit_code))

    click.echo(f"Error [{error.code}]: {error.message}", err=True)
    for issue in error.issues:
        line = f"  - {issue.path}: {issue.message}"
        if issue.hint:
            line += f" ({issue.hint})"
        click.echo(line, err=True)
    if error.hint:
        click.echo(f"Hint: {error.hint}", err=True)
    sys.exit(int(error.exit_code))


def get_config_meta(ctx: click.Context | None) -> tuple[str | None, str | None]:
    """Return (target_description, config_source) from Click context if present."""
    config = (
        ctx.obj.get("config") if ctx is not None and isinstance(ctx.obj, dict) else None
    )
    if config is None:
        return None, None
    return getattr(config, "target_description", None), getattr(config, "source", None)


def handle_command_error(
    ctx: click.Context | None,
    runtime: RuntimeContext,
    exc: Exception,
    *,
    command: str,
) -> NoReturn:
    """Classify any command exception with target context and emit a structured error."""
    target, source = get_config_meta(ctx)
    cli_err = classify_exception(exc, target=target, config_source=source)
    emit_error(runtime, cli_err, command=command)


CONFIRMATION_HINT = "Repeat the same invocation with --yes before any -- argument separator. Keep all connection and scope options."


def require_confirmation(
    runtime: RuntimeContext,
    *,
    yes: bool,
    command: str,
    message: str,
    hint: str,
) -> None:
    """Enforce --yes confirmation on destructive or bulk-mutating operations."""
    if not yes:
        emit_error(
            runtime,
            CLIError(
                code="CONFIRMATION_REQUIRED",
                message=message,
                exit_code=ExitCode.USAGE,
                hint=hint,
            ),
            command=command,
        )


def _infer_json_from_argv(args: Sequence[str] | None) -> bool:
    """Determine JSON mode from raw argv when Click fails before invoking main()."""
    if args is not None:
        explicit: bool | None = None
        for token in args:
            if token == "--json":
                explicit = True
            elif token == "--no-json":
                explicit = False
        if explicit is not None:
            return explicit
    return not sys.stdout.isatty()


def _command_label_from_ctx(ctx: click.Context | None) -> str:
    if ctx is None:
        return "weaviate-cli"
    parts: list[str] = []
    cur: click.Context | None = ctx
    while cur is not None:
        if cur.info_name:
            parts.append(cur.info_name)
        cur = cur.parent
    parts.reverse()
    if len(parts) > 1:
        return " ".join(parts[1:])
    return parts[0] if parts else "weaviate-cli"


class ConfiguredCommand(click.Command):
    """Prepare the SDK and resolve the target on invocation, with independent opt-outs."""

    def __init__(
        self,
        *args: Any,
        requires_sdk: bool = True,
        loads_config: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.requires_sdk = requires_sdk
        self.loads_config = loads_config

    def invoke(self, ctx: click.Context) -> Any:
        offline = ctx.params.get("validate", False)
        if offline and ctx.params.get("dry_run"):
            emit_error(
                get_runtime(ctx, json_override=ctx.params.get("json_output")),
                CLIError(
                    "CONFLICTING_OPTIONS",
                    "Choose either --validate or --dry-run, not both.",
                    exit_code=ExitCode.USAGE,
                ),
                command=_command_label_from_ctx(ctx),
            )
        if isinstance(ctx.obj, dict) and "load_config" in ctx.obj:
            try:
                if self.requires_sdk:
                    prepare_sdk()
                # Preview commands validate input before resolving a target in sdk_client.
                if self.loads_config and not offline and not ctx.params.get("dry_run"):
                    ctx.obj["config"] = ctx.obj["load_config"]()
            except Exception as exc:
                emit_error(
                    get_runtime(ctx, json_override=ctx.params.get("json_output")),
                    classify_exception(exc),
                    command=_command_label_from_ctx(ctx),
                )
        return super().invoke(ctx)


class AXGroup(click.Group):
    """Click Group that enables -h/--help and emits structured JSON on usage errors."""

    command_class = ConfiguredCommand

    def __init__(
        self,
        *args: Any,
        default_requires_sdk: bool = True,
        default_loads_config: bool = True,
        **kwargs: Any,
    ) -> None:
        self.default_requires_sdk = default_requires_sdk
        self.default_loads_config = default_loads_config
        context_settings = dict(DEFAULT_CONTEXT_SETTINGS)
        if "context_settings" in kwargs and kwargs["context_settings"]:
            context_settings.update(kwargs["context_settings"])
        kwargs["context_settings"] = context_settings
        super().__init__(*args, **kwargs)

    def command(self, *args: Any, **kwargs: Any) -> Any:
        """Apply the group's setup defaults unless the leaf overrides them."""
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return self.command()(args[0])
        command_class = kwargs.get("cls") or self.command_class
        if command_class is not None and issubclass(command_class, ConfiguredCommand):
            kwargs.setdefault("requires_sdk", self.default_requires_sdk)
            kwargs.setdefault("loads_config", self.default_loads_config)
        return super().command(*args, **kwargs)

    def main(  # type: ignore[override]
        self,
        args: Sequence[str] | None = None,
        prog_name: str | None = None,
        complete_var: str | None = None,
        standalone_mode: bool = True,
        windows_expand_args: bool = True,
        **extra: Any,
    ) -> Any:
        if not standalone_mode:
            return super().main(
                args=args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=False,
                windows_expand_args=windows_expand_args,
                **extra,
            )

        raw_args = list(args) if args is not None else sys.argv[1:]
        try:
            return super().main(
                args=raw_args,
                prog_name=prog_name,
                complete_var=complete_var,
                standalone_mode=False,
                windows_expand_args=windows_expand_args,
                **extra,
            )
        except click.exceptions.Exit as exc:
            sys.exit(exc.exit_code)
        except click.Abort:
            runtime = RuntimeContext(json_output=_infer_json_from_argv(raw_args))
            emit_error(
                runtime,
                CLIError(
                    code="ABORTED",
                    message="Operation aborted.",
                    exit_code=ExitCode.RUNTIME,
                ),
                command="weaviate-cli",
            )
        except click.UsageError as exc:
            runtime = RuntimeContext(json_output=_infer_json_from_argv(raw_args))
            cmd_label = _command_label_from_ctx(exc.ctx)
            help_cmd = (
                f"weaviate-cli {cmd_label} --help"
                if cmd_label and cmd_label != "weaviate-cli"
                else "weaviate-cli --help"
            )
            emit_error(
                runtime,
                CLIError(
                    code="USAGE_ERROR",
                    message=exc.format_message(),
                    exit_code=ExitCode.USAGE,
                    hint=f"Run '{help_cmd}' for usage and options.",
                ),
                command=cmd_label,
            )
        except click.ClickException as exc:
            runtime = RuntimeContext(json_output=_infer_json_from_argv(raw_args))
            emit_error(
                runtime,
                CLIError(
                    code="CLI_ERROR",
                    message=exc.format_message(),
                    exit_code=ExitCode.RUNTIME,
                ),
                command="weaviate-cli",
            )
        except CLIError as exc:
            runtime = RuntimeContext(json_output=_infer_json_from_argv(raw_args))
            emit_error(runtime, exc, command="weaviate-cli")
