"""One-shot CLI self-documentation (`guide`) and machine-readable command schema."""

from __future__ import annotations

from typing import Any

import click

from weaviate_cli import __version__
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.help_text import (
    CONNECTION_PRECEDENCE_TEXT,
    OUTPUT_AND_EXIT_CODES_TEXT,
    connection_precedence,
    exit_codes,
)
from weaviate_cli.managers.cloud_manager import FREE_TIER_LIMITS_SUMMARY
from weaviate_cli.runtime import (
    CommandContext,
    ConfiguredCommand,
    RuntimeContext,
    emit_success,
)


def _param_type_label(param: click.Parameter) -> str:
    ptype = param.type
    if isinstance(ptype, click.Choice):
        return f"choice({', '.join(ptype.choices)})"
    return getattr(ptype, "name", str(ptype)).lower()


def _serialize_param(param: click.Parameter) -> dict[str, Any]:
    info: dict[str, Any] = {
        "name": param.name,
        "required": bool(param.required),
        "multiple": bool(param.multiple),
        "type": _param_type_label(param),
    }
    if isinstance(param, click.Option):
        info["opts"] = list(param.opts)
        if param.secondary_opts:
            info["secondary_opts"] = list(param.secondary_opts)
        info["is_flag"] = bool(param.is_flag)
        if param.help:
            info["help"] = param.help
    elif isinstance(param, click.Argument):
        info["metavar"] = param.make_metavar()
    return info


def introspect_command(
    cmd: click.Command,
    *,
    path: str = "weaviatectl",
) -> dict[str, Any]:
    """Build a drift-free, machine-readable schema for a Click command or group."""
    arguments: list[dict[str, Any]] = []
    options: list[dict[str, Any]] = []
    for param in cmd.params:
        if isinstance(param, click.Argument):
            arguments.append(_serialize_param(param))
        elif isinstance(param, click.Option):
            if param.name == "help":
                continue
            options.append(_serialize_param(param))

    node: dict[str, Any] = {
        "name": cmd.name or path,
        "path": path,
        "summary": _first_line(cmd.help),
        "arguments": arguments,
        "options": options,
    }
    if isinstance(cmd, click.Group):
        subcommands: dict[str, dict[str, Any]] = {}
        for sub_name in sorted(cmd.commands.keys()):
            sub_cmd = cmd.commands[sub_name]
            subcommands[sub_name] = introspect_command(
                sub_cmd,
                path=f"{path} {sub_name}",
            )
        node["subcommands"] = subcommands
    return node


def _first_line(text: str | None) -> str:
    if not text:
        return ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and stripped != "\b":
            return stripped
    return ""


def _format_command_signature(cmd: click.Command, path: str) -> str:
    arg_parts = [
        param.make_metavar()
        for param in cmd.params
        if isinstance(param, click.Argument)
    ]
    if arg_parts:
        return f"{path} {' '.join(arg_parts)}"
    return path


def _render_command_detail_markdown(cmd: click.Command, path: str) -> list[str]:
    lines: list[str] = [f"## `{path}`", ""]
    summary = _first_line(cmd.help)
    if summary:
        lines.append(summary)
        lines.append("")

    if isinstance(cmd, click.Group):
        for sub_name in sorted(cmd.commands.keys()):
            sub_cmd = cmd.commands[sub_name]
            sub_path = f"{path} {sub_name}"
            sig = _format_command_signature(sub_cmd, sub_path)
            lines.append(f"### `{sig}`")
            sub_summary = _first_line(sub_cmd.help)
            if sub_summary:
                lines.append(sub_summary)
            opts = [
                p
                for p in sub_cmd.params
                if isinstance(p, click.Option) and p.name != "help"
            ]
            if opts:
                lines.append("")
                for opt in opts:
                    flags = ", ".join(opt.opts + opt.secondary_opts)
                    desc = opt.help or ""
                    lines.append(f"- `{flags}` ({_param_type_label(opt)}): {desc}")
            lines.append("")
    else:
        sig = _format_command_signature(cmd, path)
        lines.append(f"Usage: `{sig}`")
        opts = [
            p for p in cmd.params if isinstance(p, click.Option) and p.name != "help"
        ]
        if opts:
            lines.append("")
            for opt in opts:
                flags = ", ".join(opt.opts + opt.secondary_opts)
                desc = opt.help or ""
                lines.append(f"- `{flags}` ({_param_type_label(opt)}): {desc}")
        lines.append("")
    return lines


def render_guide_markdown(
    root: click.Group,
    *,
    topic: str | None = None,
) -> str:
    """Render a compact Markdown reference dynamically from the live Click command tree."""
    if topic is not None:
        target_cmd = root.commands[topic]
        extra_notes: list[str] = []
        if topic == "cloud":
            extra_notes = [
                "## Important notes for Weaviate Cloud",
                f"- **Free-tier limits:** {FREE_TIER_LIMITS_SUMMARY} Creating a second collection fails with HTTP 429 (`USAGE_LIMIT_EXCEEDED`), and `SUSPENDED` free clusters still count toward the 1-cluster-per-user limit across all organizations.",
                "- **One-time admin API key:** `cloud create --wait` and `cloud get` require `--write-env`, `--write-config`, or `--include-key`. Use a durable path in `.gitignore`, not `.venv/`. Existing credentials block the call. Use `cloud status` for polling without consuming a key.",
                "- If every file save fails after issuance, recover the key from stdout even on exit 1. Do not log the output or repeat provisioning.",
                "- **Browser OAuth login:** `cloud login` requires an interactive terminal with a local browser (`127.0.0.1` loopback). Run `cloud whoami` first; in non-TTY shells, fail fast and ask the user to run `weaviatectl cloud login`.",
                "- **Credentials & network access:** `wcloud` reads its credentials from `~/Library/Application Support/wcloud` (macOS) or `~/.config/wcloud` (Linux) and requires outbound network access. In restricted shells or agent sandboxes, allow access to those or run `cloud` commands outside the sandbox.",
                "- **`wcloud` binary resolution:** `WEAVIATE_WCLOUD_PATH` > `$PATH` > `~/.cache/weaviate-cli/bin/wcloud`. No silent auto-downloads in non-TTY mode; pass `--install-wcloud` or run `weaviatectl cloud install-wcloud` for SHA-256 verified install.",
                "",
            ]
        elif topic in {"backup", "export"}:
            lookup = (
                f"weaviatectl {topic} get <id> --backend <backend> --wait-seconds 60"
            )
            extra_notes = [
                "## Check an existing job",
                f"- Run `{lookup}` with the original job ID and backend. The wait limits polling; client cleanup has a separate one-second timeout. Omit `--wait-seconds` to check once.",
            ]
            if topic == "backup":
                extra_notes.append(
                    "- For a restore, add `--restore`. Repeat any `--bucket` and `--path` used at submission so the lookup uses the original storage location."
                )
            extra_notes.extend(
                [
                    "- `WAIT_TIMEOUT` means the CLI did not observe completion, not that the job failed. Repeat the same `get` command; do not resubmit the job.",
                    "",
                ]
            )
        elif topic == "mcp":
            extra_notes = [
                "## Native Weaviate MCP (`/v1/mcp`)",
                "- **Built-in server:** Available directly on Weaviate v1.37.1+ via Streamable HTTP at `<WEAVIATE_URL>/v1/mcp` (enabled by default on Weaviate Cloud and by `weaviatectl local start`).",
                "- **Exposed tools:** `weaviate-collections-get-config`, `weaviate-tenants-list`, `weaviate-query-hybrid`, and `weaviate-objects-upsert` (authenticated with your Bearer API key under standard RBAC).",
                "- **Secret safety:** `mcp config` references `${WEAVIATE_API_KEY}` (or `${env:WEAVIATE_API_KEY}` for VS Code) by default so credentials are not printed or committed; pass `--include-key` only when explicitly embedding a key into a gitignored client config.",
                "- **File-ready export (`--raw`):** Pass `--raw` to emit only the bare MCP config JSON snippet to `stdout` for direct redirection (e.g., `weaviatectl --env-file .env mcp config --client claude-code --raw > .mcp.json`); warnings and client prerequisites are written to `stderr`. Mutually exclusive with explicit `--json`.",
                '- **Claude Desktop (`--client claude-desktop`):** Bridges Streamable HTTP over stdio using `mcp-proxy` (not bundled with `weaviatectl`). Install it separately (`uv tool install mcp-proxy`, `pipx install mcp-proxy`, or `pip install mcp-proxy`) and, if Claude Desktop\'s GUI `PATH` cannot locate it, set `"command"` to the absolute path from `which mcp-proxy` (macOS/Linux) or `where mcp-proxy` (Windows).',
                "",
            ]
        lines = [
            f"# weaviatectl guide: {topic}",
            "",
            *_render_command_detail_markdown(target_cmd, f"weaviatectl {topic}"),
            *extra_notes,
            "Run `weaviatectl guide` for the full overview, or `weaviatectl guide --schema "
            f"{topic}` for machine-readable JSON.",
        ]
        return "\n".join(lines).rstrip() + "\n"

    lines: list[str] = [
        f"# weaviatectl guide (v{__version__})",
        "",
        "Agent-first CLI for Weaviate cluster lifecycle, DDL, and operational administration.",
        "",
        "## Scope & surface boundaries",
        "- **CLI (`weaviatectl`)**: Local Docker (`local`) and Weaviate Cloud (`cloud`, via `wcloud`) lifecycle, cluster status, collections, tenants, aliases, nodes, shards, replication, backups, exports, roles, users, and OIDC groups.",
        "- **Native MCP (`/v1/mcp`) or SDKs**: Querying, searching, or upserting object data.",
        "",
        f"## {CONNECTION_PRECEDENCE_TEXT}",
        *connection_precedence(markdown=True),
        "",
        f"## {OUTPUT_AND_EXIT_CODES_TEXT}",
        "- Non-TTY stdout automatically emits a `data`/`error`/`metadata` JSON envelope (override with `--json` / `--no-json`).",
        "- Errors and warnings go to `stderr` in text mode; `stdout` stays clean.",
        f"- Exit codes: {exit_codes(markdown=True)}.",
        "- Destructive actions require `--yes` (e.g. `collection delete Articles --yes`, `collection delete-vector Articles vec --yes`, `tenant delete t1 --collection Articles --yes`, `role delete <name> --yes`).",
        "",
        "## Command map",
    ]

    for cmd_name in sorted(root.commands.keys()):
        cmd = root.commands[cmd_name]
        summary = _first_line(cmd.help)
        if isinstance(cmd, click.Group):
            subs = ", ".join(sorted(cmd.commands.keys()))
            lines.append(f"- **`{cmd_name}`** (`{subs}`): {summary}")
        else:
            lines.append(f"- **`{cmd_name}`**: {summary}")

    lines.extend(
        [
            "",
            "## Common workflows",
            "```bash",
            "# Start a local Docker Weaviate cluster (or customize via Compose template)",
            "weaviatectl local start",
            "weaviatectl local template > docker-compose.yml",
            "weaviatectl local start --compose-file docker-compose.yml",
            "",
            "# Provision a Weaviate Cloud cluster and save its one-time key to an unused destination",
            "weaviatectl cloud whoami                     # pre-check auth (interactive 'cloud login' requires a browser)",
            "weaviatectl cloud create --wait --write-env .env",
            "weaviatectl --env-file .env status",
            "",
            "# Inspect resolved config (offline, redacted) or live cluster status & /v1/mcp",
            "weaviatectl --env-file .env config show",
            "weaviatectl --env-file .env status",
            "weaviatectl --env-file .env mcp config --client claude-code --check",
            "",
            "# Declarative collection creation (JSON-only /v1/schema)",
            "weaviatectl collection create --template > schema.json",
            "# Validate offline, then preview against the resolved cluster. Neither command writes.",
            "weaviatectl collection create --from-file schema.json --validate",
            "weaviatectl --env-file .env collection create --from-file schema.json --dry-run",
            "weaviatectl --env-file .env collection create --from-file schema.json",
            "weaviatectl --env-file .env collection get Articles",
            "",
            "# Drill into one group (prefer a topic with --schema; full --schema is large)",
            "weaviatectl guide collection",
            "weaviatectl guide --schema collection",
            "```",
        ]
    )
    return "\n".join(lines) + "\n"


def _resolve_root_group(ctx: click.Context) -> click.Group:
    root_ctx = ctx.find_root()
    if not isinstance(root_ctx.command, click.Group):
        raise CLIError(
            code="INTERNAL_ERROR",
            message="Could not locate root CLI command group.",
            exit_code=ExitCode.RUNTIME,
        )
    return root_ctx.command


@click.command(
    "guide",
    cls=ConfiguredCommand,
    requires_sdk=False,
    loads_config=False,
    epilog=(
        "\b\n"
        "Examples:\n"
        "  weaviatectl guide\n"
        "  weaviatectl guide collection\n"
        "  weaviatectl guide --schema collection\n"
        "  weaviatectl guide --schema"
    ),
)
@click.argument("topic", required=False, default=None)
@click.option(
    "--schema",
    "emit_schema",
    is_flag=True,
    default=False,
    help="Emit a machine-readable JSON schema of commands, arguments, and options (pass TOPIC to scope output; full tree is large).",
)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Emit JSON envelope (implies --schema when --json is explicitly set).",
)
def guide_command(
    app: CommandContext,
    topic: str | None,
    emit_schema: bool,
) -> None:
    """Print a compact CLI guide (Markdown) or machine-readable command --schema."""
    root = _resolve_root_group(app.click_ctx)

    if topic is not None and topic not in root.commands:
        available = ", ".join(sorted(root.commands.keys()))
        app.fail(
            CLIError(
                code="UNKNOWN_TOPIC",
                message=f"Unknown guide topic '{topic}'.",
                exit_code=ExitCode.USAGE,
                hint=f"Available topics: {available}.",
            )
        )

    # Emit structured JSON when --schema is passed or --json is explicitly requested.
    # Otherwise print raw Markdown directly (even when piped) so agents can read it
    # in one shot without JSON-escaping overhead.
    if emit_schema or app.explicit_json is True:
        target_cmd: click.Command = root.commands[topic] if topic else root
        target_path = f"weaviatectl {topic}" if topic else "weaviatectl"
        schema_data = {
            "version": __version__,
            "topic": topic,
            "schema": introspect_command(target_cmd, path=target_path),
        }
        emit_success(
            RuntimeContext(json_output=True),
            schema_data,
            command=app.command,
        )
        return

    click.echo(render_guide_markdown(root, topic=topic), nl=False)
