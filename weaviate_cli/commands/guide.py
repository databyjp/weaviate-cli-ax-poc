"""One-shot CLI self-documentation (`guide`) and machine-readable command schema."""

from __future__ import annotations

from importlib.resources import files
from typing import Any

import click

from weaviate_cli import __version__
from weaviate_cli.cloud import FREE_TIER_LIMITS_SUMMARY
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.help_text import (
    CONNECTION_PRECEDENCE_TEXT,
    OUTPUT_AND_EXIT_CODES_TEXT,
    connection_precedence,
    exit_codes,
)
from weaviate_cli.local.templates import WEAVIATE_PINNED_VERSION
from weaviate_cli.runtime import (
    CommandContext,
    ConfiguredCommand,
    RuntimeContext,
    emit_success,
)
from weaviate_cli.version import minimum_server_version, tested_server_versions


def _param_type_label(param: click.Parameter) -> str:
    ptype = param.type
    if isinstance(ptype, click.Choice):
        return f"choice({', '.join(ptype.choices)})"
    return getattr(ptype, "name", str(ptype)).lower()


def _serialize_param(param: click.Parameter, ctx: click.Context) -> dict[str, object]:
    info: dict[str, object] = {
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
        info["metavar"] = param.make_metavar(ctx)
    return info


def introspect_command(
    cmd: click.Command,
    *,
    path: str = "weaviatectl",
) -> dict[str, Any]:
    """Build a drift-free, machine-readable schema for a Click command or group."""
    ctx = click.Context(cmd)
    arguments: list[dict[str, object]] = []
    options: list[dict[str, object]] = []
    for param in cmd.params:
        if isinstance(param, click.Argument):
            arguments.append(_serialize_param(param, ctx))
        elif isinstance(param, click.Option):
            if param.name == "help":
                continue
            options.append(_serialize_param(param, ctx))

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
    ctx = click.Context(cmd)
    arg_parts = [
        param.make_metavar(ctx)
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


def _job_notes(topic: str) -> tuple[str, ...]:
    lookup = f"weaviatectl {topic} get <id> --backend <backend> --wait-seconds 60"
    notes = [
        "For a local filesystem backend, see `weaviatectl guide local` for the Compose setup.",
        "",
        "## Check an existing job",
        f"- Run `{lookup}` with the original job ID and backend. The wait limits polling; client cleanup has a separate one-second timeout. Omit `--wait-seconds` to check once.",
    ]
    if topic == "backup":
        notes.append(
            "- For a restore, add `--restore`. Repeat any `--bucket` and `--path` used at submission so the lookup uses the original storage location."
        )
    notes.extend(
        [
            "- `WAIT_TIMEOUT` means the CLI did not observe completion, not that the job failed. Repeat the same `get` command; do not resubmit the job.",
            "",
        ]
    )
    return tuple(notes)


_TOPIC_NOTES: dict[str, tuple[str, ...]] = {
    "role": (
        "## Work with native role definitions",
        "- Export with `weaviatectl role get NAME --raw > role.json`. Edit the name and permissions before creating another role with `weaviatectl role create --definition-file role.json`.",
        "- For `role add-permission`, `role revoke-permission`, and `role check-permission`, pass the `permissions` array on its own via `--permissions-file` or `--permissions-json`. The `-p` shorthand is no longer accepted.",
        "- `--validate` checks the same local rules without connecting. Unknown fields fail by default; `--allow-unknown-fields` warns and passes them through unchanged. A server that ignores a scope field can apply a broader grant.",
        "- Use `*` for an unrestricted selector; an empty string is rejected. If you supply `roles.scope`, also supply `roles.role` (use `*` for all roles). Otherwise Weaviate ignores the supplied scope and a check can succeed for a different permission.",
        "- `role check-permission` exits 0 when the query completes. In scripts, read `data.has_permissions` from `--json`; false can also mean the named role does not exist.",
        "- The default anonymous local stack does not enable RBAC. Use the RBAC setup in `weaviatectl guide local` before trying the role or group commands.",
        "- `role get` and `role list` show assigned permissions, not effective access. `manage_namespaces` requires an explicit `namespaces.namespace` selector. Granting it does not enable or license namespaces.",
        "",
    ),
    "alias": (
        "## Alias best practices",
        "- **Zero-downtime migrations:** For incompatible schema or quantization changes, create and backfill a new collection, then atomically repoint traffic with `weaviatectl alias update <alias> <new-collection>`.",
        "- **Scope:** Use aliases for application queries and object access, not schema administration (`collection` DDL targets the underlying collection).",
        "- `alias delete NAME --yes` removes the binding, not its collection or data. Clients using that name can no longer reach the collection through it.",
        "",
    ),
    "backup": _job_notes("backup"),
    "cloud": (
        "## Important notes for Weaviate Cloud",
        f"- **Free-tier limits:** {FREE_TIER_LIMITS_SUMMARY} Creating a second collection fails with HTTP 429 (`USAGE_LIMIT_EXCEEDED`), and `SUSPENDED` free clusters still count toward the 1-cluster-per-user limit across all organizations.",
        "- **One-time admin API key:** `cloud create --wait` and `cloud get` require `--write-env`, `--write-config`, or `--include-key`. Choose a new file at a durable, gitignored path, not in `.venv/`. An existing file blocks the call before key retrieval. Use `cloud status` for polling without consuming a key.",
        "- If every file save fails after issuance, recover the key from stdout even on exit 1. Do not log the output or repeat provisioning.",
        "- **Browser OAuth login:** `cloud login` requires an interactive terminal with a local browser (`127.0.0.1` loopback). Run `cloud whoami` first; in non-TTY shells, fail fast and ask the user to run `weaviatectl cloud login`.",
        "- **Credentials & network access:** `wcloud` reads its credentials from `~/Library/Application Support/wcloud` (macOS) or `~/.config/wcloud` (Linux) and requires outbound network access. In restricted shells or agent sandboxes, allow access to those or run `cloud` commands outside the sandbox.",
        "- **`wcloud` binary resolution:** `WEAVIATE_WCLOUD_PATH` > `$PATH` > `~/.cache/weaviate-cli/bin/wcloud`. No silent auto-downloads in non-TTY mode; pass `--install-wcloud` or run `weaviatectl cloud install-wcloud` for SHA-256 verified install.",
        "",
    ),
    "collection": (
        "## Schema & indexing best practices",
        "- `collection list` and `status` count only the collections Weaviate returns to your identity. A successful result can be empty because the cluster has no collections or Weaviate filtered them out.",
        "- To update a collection, run `collection get NAME --no-json` to export the complete definition. Edit it, then use `collection update NAME --definition-file PATH --dry-run` to preview or omit `--dry-run` to submit it. The CLI does not merge a patch. `--validate` checks input and target naming, not server acceptance.",
        "- For `collection add-vector --from-json` or `--from-file`, pass the contents of `vectorConfig`, not the outer object. With an explicit VECTOR_NAME, pass only that vector's config.",
        '- **Named vectors (`vectorConfig`):** Weaviate ignores `DEFAULT_VECTORIZER_MODULE`. Always configure vectors per collection in `vectorConfig` rather than legacy top-level `vectorizer`. If mixing body-only precomputed vectors with managed `text2vec-transformers`, set `"vectorizeClassName": false` (`properties`/`source_properties` alone still prepends the collection name).',
        '- **Property indexes & tokenization:** On `text`, Weaviate enables `indexFilterable` and `indexSearchable` by default. Use `"tokenization": "field"` (with `"indexSearchable": false` if not BM25-searched) for IDs, SKUs, and categories; `"lowercase"` to preserve punctuation; and disable both on display-only or vector-only properties. Weaviate leaves `indexRangeFilters` off (`false`) by default — enable it on scalar `int`, `number`, and `date` properties used with `<`, `<=`, `>`, `>=` (not `*_array`).',
        "- **Vector indexes, quantization & filtered HNSW:** Use `flat` for small collections/tenants, `hnsw` + `rq` (`bits: 8`, or `bits: 4` for HNSW only) for larger in-RAM indexes, and `hfresh` (disk postings; uses 1-bit RQ; cosine or L2) when RAM is tight with SSD I/O. Once enabled, quantization cannot be disabled in place and RQ bit width cannot change. Weaviate defaults HNSW filtering to `acorn`; switch to `pathseer` in place via `collection update` without reindexing for heavy or low-selectivity filters.",
        "- **In-place evolution, TTL & aliases:** Drop unused inverted indexes via `collection delete-property-index`. `collection add-vector` does not backfill existing objects. `collection delete-vector` irreversibly deletes the index and stored embeddings in the background — wait until `collection get` no longer lists the vector before reusing its name. Configure `objectTtlConfig` at creation (requires `OBJECTS_TTL_DELETE_SCHEDULE` on the server). For incompatible schema changes, backfill a new collection and swap with `weaviatectl alias update`.",
        "",
    ),
    "export": _job_notes("export"),
    "local": (
        "## Local Docker best practices",
        f"- **Managed Compose & pinned image:** Use `weaviatectl local start` (`cr.weaviate.io/semitechnologies/weaviate:latest` + multi-arch `snowflake-snowflake-arctic-embed-m-v1.5-onnx`, or `--vectorizer none`) or `weaviatectl local template` (pinned to `{WEAVIATE_PINNED_VERSION}`) rather than hand-writing legacy Docker Hub Compose files.",
        "- **Staying on the latest release:** By default, `weaviatectl local start` only pulls missing images, so a previously cached `:latest` tag can be stale. Pass `weaviatectl local start --pull` to refresh images, or check the [release matrix](https://docs.weaviate.io/weaviate/release-notes#weaviate-database-and-client-releases) and [GitHub releases](https://github.com/weaviate/weaviate/releases) to pin the latest compatible server + SDK pair in `local template`.",
        "- **Server env notes:** Weaviate ignores `DEFAULT_VECTORIZER_MODULE`. Set `AUTOSCHEMA_ENABLED=false` for explicit schemas (Weaviate enables auto-schema by default; `weaviatectl local template` sets it to `false`). Self-hosted Weaviate defaults `DEFAULT_QUANTIZATION` to `none` (set `rq-8` or `rq-4` to opt new HNSW indexes in). `LIMIT_RESOURCES=true` can override `GOMEMLIMIT` and sets a soft Go runtime cap only (not sidecars or OS page cache).",
        "- **Local access:** Both defaults publish only to host loopback and allow anonymous access. Both enable `/v1/mcp`; easy `local start` enables MCP writes, while `local template` leaves them off. That switch does not restrict REST or gRPC writes. See `weaviatectl guide mcp` to opt in.",
        "",
        "## Configure a fresh local stack",
        "",
        "These recipes are for fresh stacks. For either managed recipe, run `weaviatectl local status` first. If a managed stack already exists, keep it if you need its data. `local stop` preserves the stack and does not let you switch from the default mode to `--compose-file`. `local destroy --yes` deletes the managed volumes; it is not a reconfiguration step.",
        "",
        "### Use an existing Docker network with ordinary Compose",
        "",
        "Generate `weaviatectl local template > compose.yaml`. Remove the entire `ports:` block under `weaviate`, then add these settings at the indicated levels, keeping the rest of the template:",
        "",
        "```yaml",
        "services:",
        "  weaviate:",
        "    networks:",
        "      - default",
        "      - app_net",
        "networks:",
        "  app_net:",
        "    external: true",
        "    name: my-app-network",
        "```",
        "",
        "Replace `my-app-network` with the existing network name; attach the app service to that same external network in its Compose file. Leave `vectorizer` on the implicit default network only, so it is not reachable over `app_net`. From the directory containing `compose.yaml`, run `docker compose -f compose.yaml up -d`; this stack is managed by ordinary Compose, not `weaviatectl local`.",
        "",
        "From the app container use REST `http://weaviate:8080` and gRPC `weaviate:50051` (service DNS, not `localhost`). Use a unique service name on the shared network. No published ports does not mean no access: any peer on that network can reach Weaviate. Plaintext and anonymous access are only for an isolated, trusted development network without credentials. Otherwise disable anonymous access, configure authentication and RBAC, and use TLS on both transports before sending credentials.",
        "",
        "See `weaviatectl guide collection` for a named-vector definition and an explicitly targeted create/read-back workflow.",
        "",
        "### Enable RBAC",
        "",
        "Generate a Compose file with `weaviatectl local template`. Set `AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED` to `false`, uncomment the API-key and RBAC settings, and replace the example key. Start with `local start --compose-file PATH` and configure the CLI to target that instance with the matching key. The default anonymous stack does not enable RBAC. An empty role list or generic server error alone does not tell you whether RBAC is enabled.",
        "",
        "### Enable local filesystem backups and exports",
        "",
        "The default stack has no backup backend and leaves export off. On a single-node local cluster:",
        "",
        "1. Run `weaviatectl local template > compose.yaml` and create `backups` and `exports` directories next to it. Ensure the container can write to both.",
        "2. Merge these settings into the template's `weaviate` service. Keep the data volume and other environment settings; append `backup-filesystem` to the existing `ENABLE_MODULES` list (or set it to `backup-filesystem` if you removed the vectorizer). Omit the export mount and both `EXPORT_*` settings if you only need backups.",
        "",
        "   ```yaml",
        "       volumes:",
        "         - weaviate_data:/var/lib/weaviate",
        "         - ./backups:/backups",
        "         - ./exports:/exports",
        "       environment:",
        '         ENABLE_MODULES: "text2vec-transformers,backup-filesystem"',
        '         BACKUP_FILESYSTEM_PATH: "/backups"',
        '         EXPORT_ENABLED: "true"',
        '         EXPORT_DEFAULT_PATH: "/exports"',
        "   ```",
        "",
        "3. Run `weaviatectl local start --compose-file compose.yaml` and confirm `weaviatectl config show` points to that stack. With a collection in place, run `weaviatectl backup create demo-backup --backend filesystem` or `weaviatectl export create demo-export --backend filesystem`.",
        "4. Run `weaviatectl backup get demo-backup --backend filesystem --wait-seconds 60` or `weaviatectl export get demo-export --backend filesystem --wait-seconds 60`. Check for `SUCCESS` before looking for artifacts in the host directories. `local destroy --yes` retains those bind-mounted files and the Docker images, but removes managed volumes.",
        "",
    ),
    "mcp": (
        "## Native Weaviate MCP (`/v1/mcp`)",
        "- **Built-in server:** Built into Weaviate, served via Streamable HTTP at `<WEAVIATE_URL>/v1/mcp` (off by default on bare self-hosted Weaviate; enabled by default on Weaviate Cloud, easy `weaviatectl local start`, and the exported `local template`).",
        "- **Exposed tools:** `weaviate-collections-get-config`, `weaviate-tenants-list`, `weaviate-query-hybrid`, and, with MCP write access, `weaviate-objects-upsert`.",
        '- **Auth & write access:** `/v1/mcp` inherits cluster auth and RBAC. The exported `local template` sets `MCP_SERVER_WRITE_ACCESS_ENABLED: "false"`; easy `local start` sets it to `"true"`. If MCP clients need object writes, change the template setting to `"true"` before startup, or recreate the Weaviate container with the updated Compose file. Turning off MCP writes does not secure anonymous access or restrict REST/gRPC writes.',
        "- **Secret safety (`weaviatectl` default):** When auth comes from the `WEAVIATE_API_KEY` environment variable, `weaviatectl mcp config` emits `${WEAVIATE_API_KEY}` (or `${env:WEAVIATE_API_KEY}` for Cursor and VS Code) so credentials are not printed or committed. When auth comes from `--env-file`, `--config-file`, or `--api-key`, the default snippet omits `Authorization` (with a warning on `stderr`) so clients do not substitute an unrelated ambient key; pass `--include-key` only when explicitly embedding a key into a gitignored client config.",
        "- **File-ready export (`--raw`):** Pass `--raw` to emit only the bare MCP config JSON snippet to `stdout` for direct redirection (e.g., `weaviatectl mcp config --client claude-code --raw > .mcp.json`); warnings and client prerequisites are written to `stderr`. Mutually exclusive with explicit `--json`.",
        '- **Claude Desktop (`--client claude-desktop`):** Bridges Streamable HTTP over stdio using `mcp-proxy` (not bundled with `weaviatectl`). Install it separately (`uv tool install mcp-proxy`, `pipx install mcp-proxy`, or `pip install mcp-proxy`) and, if Claude Desktop\'s GUI `PATH` cannot locate it, set `"command"` to the absolute path from `which mcp-proxy` (macOS/Linux) or `where mcp-proxy` (Windows).',
        "",
    ),
    "node": (
        "## Async indexing & node readiness",
        "- **Draining `ASYNC_INDEXING=true`:** Write completion and `/v1/.well-known/ready` (`weaviatectl status`) do not prove vectors are indexed. `weaviatectl node list --collection <name>` sums `vector_queue_length` across reporting replicas of each shard, but shows `loaded` and `status` from only the first reporting replica. Even `vector_queue_length == 0` with `READY` does not establish readiness on every replica. To check each replica, inspect every expected node and shard in `GET /v1/nodes/<collection>?output=verbose`.",
        "",
    ),
    "tenant": (
        "## Multi-tenancy best practices",
        "- **Collection layout:** When tenants share a schema, enable multi-tenancy on one collection rather than creating a collection per tenant.",
        "- **Tenant states:** `ACTIVE` serves requests, `INACTIVE` keeps data on local disk, and `OFFLOADED` stores data in object storage. Allow reactivation time before serving requests from `INACTIVE` or `OFFLOADED` tenants.",
        "",
    ),
}


def render_guide_markdown(
    root: click.Group,
    *,
    topic: str | None = None,
) -> str:
    """Render a compact Markdown reference dynamically from the live Click command tree."""
    if topic is not None:
        target_cmd = root.commands[topic]
        extra_notes = list(_TOPIC_NOTES.get(topic, ()))
        if topic == "collection":
            example = files("weaviate_cli").joinpath("named-vector-example.md")
            extra_notes.extend((example.read_text(encoding="utf-8").rstrip(), ""))
        lines = [
            f"# weaviatectl guide: {topic}",
            "",
            *_render_command_detail_markdown(target_cmd, f"weaviatectl {topic}"),
            *extra_notes,
            "Run `weaviatectl guide` for the full overview, or `weaviatectl guide --schema "
            f"{topic}` for machine-readable JSON.",
        ]
        return "\n".join(lines).rstrip() + "\n"

    tested_minor = minimum_server_version().rsplit(".", 1)[0]
    lines: list[str] = [
        f"# weaviatectl guide (v{__version__})",
        "",
        "Agent-first CLI for Weaviate cluster lifecycle, DDL, and operational administration.",
        "",
        f"**Requires Weaviate {tested_minor}+** (tested against {tested_minor}.x). "
        "The check compares major and minor versions, so prereleases of the target series pass. "
        "SDK commands on older series exit 5 with "
        "`UNSUPPORTED_SERVER_VERSION`; upgrade the cluster rather than downgrading the CLI.",
        "",
        "## Scope & surface boundaries",
        "- **CLI (`weaviatectl`)**: Local Docker (`local`) and Weaviate Cloud (`cloud`, via `wcloud`) lifecycle, cluster status, collections, tenants, aliases, nodes, shards, replication, backups, exports, roles, users, and OIDC groups.",
        "- **Native MCP (`/v1/mcp`) or SDKs**: Querying, searching, or upserting object data.",
        "",
        "## Modern Weaviate baseline",
        "- **Versions & live docs:** Check the running server with `weaviatectl status` before choosing APIs. For new deployments or upgrades, check the [release matrix](https://docs.weaviate.io/weaviate/release-notes#weaviate-database-and-client-releases) (or [GitHub releases](https://github.com/weaviate/weaviate/releases)) for the latest stable server + SDK pair, pull from `cr.weaviate.io/semitechnologies/weaviate` (not Docker Hub), and use [Hosted Docs MCP](https://docs.weaviate.io/weaviate/mcp/docs-mcp-server) when available.",
        f"- **Local images:** Use `weaviatectl local start` (`:latest`; pass `--pull` to refresh a cached tag) or `weaviatectl local template` (pinned `{WEAVIATE_PINNED_VERSION}`) with native `/v1/mcp` enabled rather than legacy Docker Hub Compose files.",
        "- **Named vectors (`vectorConfig`):** Weaviate ignores `DEFAULT_VECTORIZER_MODULE`; configure vectors per collection in `vectorConfig` instead of legacy top-level `vectorizer`. See `weaviatectl guide collection` for a REST JSON and Python SDK example.",
        "- **Indexing & filters:** Prefer `hnsw` + Rotational Quantization (`rq` 8-bit, or 4-bit on HNSW) for larger RAM-backed indexes, `hfresh` (1-bit RQ) for disk-backed workloads, and `pathseer` (switchable in place) for heavy/low-selectivity HNSW filters.",
        "- **Topic best practices:** Run `weaviatectl guide <topic>` (`collection`, `local`, `tenant`, `alias`, `node`, `mcp`, `cloud`, `backup`) for version-current rules and gotchas.",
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
            "weaviatectl cloud create --wait --write-env .env.cloud",
            "weaviatectl --env-file .env.cloud status",
            "",
            "# Inspect resolved config (offline, redacted) or live cluster status & /v1/mcp",
            "weaviatectl --env-file .env.cloud config show",
            "weaviatectl --env-file .env.cloud status",
            "weaviatectl --env-file .env.cloud mcp config --client claude-code --check",
            "",
            "# Declarative collection creation (JSON-only /v1/schema)",
            "weaviatectl collection create --template > schema.json",
            "# Validate offline, then preview against the resolved cluster. Neither command writes.",
            "weaviatectl collection create --from-file schema.json --validate",
            "weaviatectl --env-file .env.cloud collection create --from-file schema.json --dry-run",
            "weaviatectl --env-file .env.cloud collection create --from-file schema.json",
            "weaviatectl --env-file .env.cloud collection get Articles",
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
            "minimum_server_version": minimum_server_version(),
            "tested_server_versions": list(tested_server_versions()),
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
