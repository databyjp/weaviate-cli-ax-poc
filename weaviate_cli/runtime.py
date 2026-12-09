"""Shared CLI runtime: JSON envelope, TTY detection, stream hygiene, and error handling."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Generator, MutableMapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    NoReturn,
    NotRequired,
    TypedDict,
    TypeVar,
)

import click
from click.decorators import pass_meta_key

from weaviate_cli.error_types import ErrorPayload
from weaviate_cli.errors import CLIError, ExitCode, classify_exception
from weaviate_cli.sdk_warnings import prepare_sdk
from weaviate_cli.version import check_connected_server_version

if TYPE_CHECKING:
    from weaviate import WeaviateClient

    from weaviate_cli.config import ConfigManager

HELP_OPTION_NAMES = ["-h", "--help"]
DEFAULT_CONTEXT_SETTINGS: dict[str, Any] = {"help_option_names": HELP_OPTION_NAMES}


def yes_option(help_text: str):
    """Declare the standard confirmation flags with operation-specific help."""
    return click.option("-y", "--yes", is_flag=True, default=False, help=help_text)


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

    if "config" not in ctx.obj and "load_config" in ctx.obj:
        ctx.obj["config"] = ctx.obj["load_config"]()
    client = ctx.obj["config"].get_client()
    try:
        if warning := check_connected_server_version(client):
            emit_warning(runtime, warning)
        yield client
    finally:
        try:
            client.close()
        except Exception:
            emit_warning(runtime, "Could not close the Weaviate client.")


class EnvelopeMetadata(TypedDict):
    command: str
    exit_code: int
    warnings: NotRequired[list[str]]


_DataT = TypeVar("_DataT")


class Envelope(TypedDict, Generic[_DataT]):
    data: _DataT
    error: ErrorPayload | None
    metadata: EnvelopeMetadata


def build_envelope(
    *,
    data: _DataT,
    error: ErrorPayload | None,
    command: str,
    exit_code: ExitCode,
    warnings: Sequence[str] = (),
) -> Envelope[_DataT]:
    """Construct the standard data/error/metadata JSON envelope matching wcloud."""
    metadata: EnvelopeMetadata = {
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
    data: object,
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
    data: object = None,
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
        return "weaviatectl"
    parts: list[str] = []
    cur: click.Context | None = ctx
    while cur is not None:
        if cur.info_name:
            parts.append(cur.info_name)
        cur = cur.parent
    parts.reverse()
    if len(parts) > 1:
        return " ".join(parts[1:])
    return parts[0] if parts else "weaviatectl"


def _root_option_names(ctx: click.Context | None) -> set[str]:
    if ctx is None:
        return set()
    root = ctx.find_root()
    if root is ctx:
        return set()
    names: set[str] = set()
    for param in root.command.params:
        if isinstance(param, click.Option):
            names.update(param.opts)
            names.update(param.secondary_opts)
    return names


def _usage_error_hint(exc: click.UsageError, *, cmd_label: str, help_cmd: str) -> str:
    if isinstance(exc, click.NoSuchOption):
        root_opts = _root_option_names(exc.ctx)
        if exc.option_name in root_opts:
            example_cmd = (
                cmd_label if cmd_label and cmd_label != "weaviatectl" else "<command>"
            )
            return (
                f"Global option '{exc.option_name}' must be passed before the subcommand "
                f"(e.g. 'weaviatectl {exc.option_name} ... {example_cmd}'). "
                f"Run 'weaviatectl --help' for global options or '{help_cmd}' for command options."
            )
    return f"Run '{help_cmd}' for usage and options."


@dataclass
class CommandContext:
    """Leaf invocation with resolved output mode, command label, and lazy target access.

    Commands choose when to emit results. Emit a final envelope after leaving
    sdk_client() so it includes any close warning; text output can stream inside it.
    """

    click_ctx: click.Context
    runtime: RuntimeContext
    command: str

    @property
    def json_output(self) -> bool:
        return self.runtime.json_output

    @property
    def explicit_json(self) -> bool | None:
        return self.runtime.explicit_json

    @property
    def config(self) -> ConfigManager:
        obj = self.click_ctx.obj
        if "config" not in obj:
            obj["config"] = obj["load_config"]()
        return obj["config"]

    def warn(self, message: str) -> None:
        emit_warning(self.runtime, message)

    def drain_warnings(self, result: dict[str, Any]) -> None:
        """Move manager warnings from the result into stderr and envelope metadata."""
        for warning in result.pop("warnings", ()):
            self.warn(warning)

    def sdk_client(self) -> AbstractContextManager[WeaviateClient]:
        return sdk_client(self.click_ctx, self.runtime)

    def ok(
        self, data: object, *, text_renderer: Callable[[], None] | None = None
    ) -> None:
        emit_success(
            self.runtime, data, command=self.command, text_renderer=text_renderer
        )

    def ok_message(self, message: str) -> None:
        emit_success_message(self.runtime, self.command, message)

    def valid_input(self, **details: Any) -> None:
        emit_valid_input(self.runtime, self.command, **details)

    def dry_run(
        self,
        *,
        action: str,
        message: str,
        text_details: dict[str, Any] | None = None,
        **details: Any,
    ) -> None:
        emit_dry_run(
            self.click_ctx,
            self.runtime,
            self.command,
            action=action,
            message=message,
            text_details=text_details,
            **details,
        )

    def require_confirmation(
        self, *, yes: bool, message: str, hint: str = CONFIRMATION_HINT
    ) -> None:
        require_confirmation(
            self.runtime, yes=yes, command=self.command, message=message, hint=hint
        )

    def fail(self, error: CLIError, *, data: object = None) -> NoReturn:
        emit_error(self.runtime, error, command=self.command, data=data)


class ConfiguredCommand(click.Command):
    """Dispatch a leaf with its CommandContext and classify setup and callback errors."""

    def __init__(
        self,
        *args: Any,
        requires_sdk: bool = True,
        loads_config: bool = True,
        **kwargs: Any,
    ) -> None:
        kwargs["context_settings"] = {
            **DEFAULT_CONTEXT_SETTINGS,
            **(kwargs.get("context_settings") or {}),
        }
        super().__init__(*args, **kwargs)
        if self.callback is not None:
            self.callback = pass_meta_key("app")(self.callback)
        if not any(param.name == "json_output" for param in self.params):
            self.params.append(
                click.Option(
                    ["--json/--no-json", "json_output"],
                    default=None,
                    help="Output JSON envelope (auto-enabled when stdout is not a TTY).",
                )
            )
        self.requires_sdk = requires_sdk
        self.loads_config = loads_config

    def invoke(self, ctx: click.Context) -> Any:
        runtime = get_runtime(ctx, json_override=ctx.params.pop("json_output", None))
        app = CommandContext(ctx, runtime, _command_label_from_ctx(ctx))
        ctx.meta["app"] = app
        try:
            offline = ctx.params.get("validate", False)
            if offline and ctx.params.get("dry_run"):
                raise CLIError(
                    "CONFLICTING_OPTIONS",
                    "Choose either --validate or --dry-run, not both.",
                    exit_code=ExitCode.USAGE,
                )
            if isinstance(ctx.obj, dict) and "load_config" in ctx.obj:
                if self.requires_sdk:
                    prepare_sdk()
                # Templates and validation need no target. Previews resolve it in sdk_client().
                if self.loads_config and not any(
                    (offline, ctx.params.get("dry_run"), ctx.params.get("template"))
                ):
                    ctx.obj["config"] = ctx.obj["load_config"]()
            return super().invoke(ctx)
        except (click.exceptions.Exit, click.Abort, click.UsageError):
            raise
        except Exception as exc:
            handle_command_error(ctx, runtime, exc, command=app.command)


class AXGroup(click.Group):
    """Click Group that enables -h/--help and emits structured JSON on usage errors."""

    command_class = ConfiguredCommand

    def __init__(
        self,
        name: str | None = None,
        commands: MutableMapping[str, click.Command]
        | Sequence[click.Command]
        | None = None,
        invoke_without_command: bool = False,
        no_args_is_help: bool | None = None,
        subcommand_metavar: str | None = None,
        chain: bool = False,
        result_callback: Callable[..., object] | None = None,
        *,
        default_requires_sdk: bool = True,
        default_loads_config: bool = True,
        **kwargs: Any,
    ) -> None:
        self.default_requires_sdk = default_requires_sdk
        self.default_loads_config = default_loads_config
        context_settings = dict(DEFAULT_CONTEXT_SETTINGS)
        if kwargs.get("context_settings"):
            context_settings.update(kwargs["context_settings"])
        kwargs["context_settings"] = context_settings
        super().__init__(
            name=name,
            commands=commands,
            invoke_without_command=invoke_without_command,
            no_args_is_help=no_args_is_help,
            subcommand_metavar=subcommand_metavar,
            chain=chain,
            result_callback=result_callback,
            **kwargs,
        )

    def format_epilog(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        super().format_epilog(ctx, formatter)
        if ctx.parent is not None and ctx.parent.parent is None and self.name:
            with formatter.indentation():
                formatter.write_paragraph()
                formatter.write_text(
                    f"Tip: run 'weaviatectl guide {self.name}' for all subcommand "
                    "flags and topic best practices."
                )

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
                command="weaviatectl",
            )
        except click.UsageError as exc:
            runtime = RuntimeContext(json_output=_infer_json_from_argv(raw_args))
            cmd_label = _command_label_from_ctx(exc.ctx)
            help_cmd = (
                f"weaviatectl {cmd_label} --help"
                if cmd_label and cmd_label != "weaviatectl"
                else "weaviatectl --help"
            )
            emit_error(
                runtime,
                CLIError(
                    code="USAGE_ERROR",
                    message=exc.format_message(),
                    exit_code=ExitCode.USAGE,
                    hint=_usage_error_hint(exc, cmd_label=cmd_label, help_cmd=help_cmd),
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
                command="weaviatectl",
            )
        except CLIError as exc:
            runtime = RuntimeContext(json_output=_infer_json_from_argv(raw_args))
            emit_error(runtime, exc, command="weaviatectl")
