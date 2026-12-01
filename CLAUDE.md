# weaviate-cli

Agent-first CLI for Weaviate cluster lifecycle management (local Docker and Weaviate Cloud), DDL, and operational administration.

See `AGENTS.md` for surface boundaries (CLI vs. native `/v1/mcp` vs. SDKs vs. Agent Skills) and standing design rules, and `TODO.md` for active PoC tasks and progress history.

## Quick Start

```bash
python -m venv .venv && source .venv/bin/activate
make install-dev    # Install deps + pre-commit hooks
make test           # Run unit tests
```

## Development Commands

| Command | What it does |
|---------|--------------|
| `make format` | Ruff formatter on `weaviate_cli/` and `test/` |
| `make lint` | Check Ruff lint rules and formatting without writing files |
| `make typecheck` | Run Pyright on the CLI and tests using the active Python environment |
| `make test` | Run `pytest test/unittests` |
| `make build-all` | Build package + `twine check` |
| `make all` | `format` + `lint` + `test` + `build-all` |

## Architecture

Both `weaviate-cli` and `python -m weaviate_cli` invoke `weaviate_cli.main:main`. Click discovers the groups in `weaviate_cli/commands/` without loading the SDK. Commands use `weaviate_cli/specs/` for input validation and managers for live operations.

- **`weaviate_cli/runtime.py`**: `ConfiguredCommand` resolves output mode and command label, prepares the SDK and target when required, and passes a `CommandContext` to each leaf callback. `AXGroup` uses `ConfiguredCommand` for its leaves.
- **`weaviate_cli/errors.py`**: `ExitCode` (`0` ok, `1` runtime, `2` usage/validation, `3` auth/RBAC, `4` not-found/conflict, `5` connectivity/dependency), `CLIError`, and `classify_exception()`
- **`weaviate_cli/config/`**: `ConfigManager` (created on operational command invocation, stored in `ctx.obj["config"]`), handling precedence: CLI flags (`--url`, `--api-key`, `--grpc-url`) > `--env-file` > `WEAVIATE_*` env vars > `--config-file` > `~/.config/weaviate/config.json` > `localhost:8080`
- **`weaviate_cli/local/`**: `LocalManager` pins a `DockerClient` to one local daemon before verifying ownership and mutating the Compose project.
- **`weaviate_cli/cloud/`**: `CloudManager` delegates binary installation and invocation to `WcloudInstaller` and `WcloudClient`. Cloud and user operations share one-time key file delivery in `weaviate_cli/credentials.py`.
- **`weaviate_cli/commands/`**: `local`, `cloud`, `config`, `mcp`, `status`, `guide`, `collection`, `tenant`, `alias`, `node`, `shard`, `replication`, `backup`, `export`, `role`, `user`, `group`
- **`weaviate_cli/rbac_permissions.py`**: `parse_permissions()` expands permission expressions into SDK permissions. Keep the permission option help here alongside the grammar.

## Key Conventions

- **Grammar & flags**: `noun-verb` subcommands (`<resource> <action>`) and `kebab-case` long options (enforced by `test_cli.py`). Use `cls=AXGroup` for groups and `cls=ConfiguredCommand` for standalone leaves. Both supply `-h`/`--help`.
- **JSON envelope**: `ConfiguredCommand` adds `--json/--no-json` unless the leaf declares its own option. Callbacks take `app: CommandContext` as the first argument. Use `app.ok(data, text_renderer=...)` for ordinary output. Commands choose when to write raw output: `collection create --template` always writes bare JSON, `local template` writes YAML unless JSON is explicit, and `mcp config --raw` writes a bare MCP snippet. `guide` defaults to Markdown even when piped; `guide --schema` always emits an envelope.
- **Manager results**: Return Python values from new manager methods, or `None` when success has no payload. Let the command render text or pass data to `app.ok()` rather than capturing and parsing manager stdout.
- **Stream hygiene**: Keep `stdout` strictly for command output; route all warnings, progress notices, and text-mode errors to `stderr` (`app.warn()` / `click.echo(..., err=True)`).
- **Exit codes**: Managers raise typed `CLIError` for domain and validation failures. Let raw SDK exceptions propagate to `classify_exception()`; `ConfiguredCommand` emits the result with the leaf's label.
- **Safety**: Guard destructive or bulk mutations with `--yes` via `app.require_confirmation()`. Preflight key destinations before issuing, retrieving, or rotating a key. Do not overwrite credentials. Only `--include-key` opts into plaintext stdout on success. If every requested save fails after issuance, exit nonzero and return the key on stdout for recovery, never on stderr.
- **Client lifecycle**: In synchronous SDK commands, validate the target and obtain any required confirmation before entering `with app.sdk_client() as client:`. Consume SDK iterators inside the block so text output can report completed work incrementally. Emit the final JSON envelope after the block so a close failure appears as a warning without changing the operation's exit code.
- **Formatting & typing**: `make lint` checks Ruff rules and formatting (88 columns). The McCabe complexity limit is 15; document any per-function exception. `make typecheck` runs Pyright in standard mode on the package and tests.

## Testing

- **Unit tests**: `test/unittests/` — `CliRunner(mix_stderr=False)` for CLI contract tests (`test_cli.py`, `test_ax_rollout.py`, `test_local.py`, `test_cloud.py`, `test_config_mcp.py`, etc.) and `MagicMock` for manager tests.
- **Integration tests**: `test/integration/` — requires a running Weaviate cluster.
- **CI**: `make lint` + `make typecheck` + build check -> unit tests (Python 3.11–3.13) -> integration tests.

## Self-Documenting CLI & Discovery

The CLI is intentionally self-sufficient — local `.claude/skills/` files were removed to prevent documentation drift (cross-surface routing skills live upstream in `weaviate/agent-skills`). Discovery lives directly in the binary via `-h`/`--help`, `weaviate-cli guide [topic]`, and `weaviate-cli guide --schema [topic]`.

Help, version, and guide introspection must not import the Weaviate SDK or resolve a cluster profile. Click parses operational command arguments before loading the profile, so an invalid argument takes precedence over a malformed profile. Keep SDK-backed imports off the Click declaration path. Collection flag choices are CLI-owned and tested against the installed SDK; declarative JSON validation still uses SDK enums.

When adding or changing commands or options, update the implementation, Click `--help`/epilogs, unit tests, and `weaviate_cli/commands/guide.py` (when topic notes or common workflows change).
