# weaviatectl (weaviate-cli AX PoC)

This repo is a PoC fork of `weaviate/weaviate-cli` (originally a Weaviate QA tool) being rebuilt as `weaviatectl`, an agent-first CLI for Weaviate cluster lifecycle management (local Docker and Weaviate Cloud), DDL, and operational administration.

See `TODO.md` for active PoC tasks, detailed command specs, and the chronological progress log.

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
| `make lint` | Check Ruff rules, formatting, and the Import Linter contracts in `pyproject.toml` without changing source files |
| `make typecheck` | Run BasedPyright on the CLI and tests using the active Python environment |
| `make deadcode` | Report possibly unused code in the CLI and tests with Vulture (advisory) |
| `make depcheck` | Check imports in the shipped `weaviate_cli` package against declared dependencies with deptry (optional) |
| `make test` | Run `pytest test/unittests` |
| `make build-all` | Build package + `twine check` |
| `make all` | `format` + `lint` + `test` + `build-all` |

Run `make deadcode` after rerouting or removing commands to look for code left unused. Before deleting a finding, trace its uses, including framework dispatch (such as Click callbacks) and supported Python APIs that callers may use outside this repo.

## Architecture

Both `weaviatectl` and `python -m weaviate_cli` invoke `weaviate_cli.main:main`. Click discovers the groups in `weaviate_cli/commands/` without loading the SDK. Commands use `weaviate_cli/specs/` for input validation and managers for live operations.

- **`weaviate_cli/runtime.py`**: `ConfiguredCommand` resolves output mode and command label, prepares the SDK and target when required, and passes a `CommandContext` to each leaf callback. `AXGroup` uses `ConfiguredCommand` for its leaves.
- **`weaviate_cli/errors.py`**: `ExitCode` (`0` ok, `1` runtime, `2` usage/validation, `3` auth/RBAC, `4` not-found/conflict, `5` connectivity/dependency), `CLIError`, and `classify_exception()`
- **`weaviate_cli/version.py`**: Checks the server's major and minor version using the SDK handshake. `sdk_client` and `wait_for_job` refuse series older than `1.41` with `UNSUPPORTED_SERVER_VERSION` (exit `5`) and warn on series newer than the CI pin in `server_versions.json`. Role and collection completion use the same check but return no matches on refusal and never print the version warning.
- **`weaviate_cli/config/`**: `ConfigManager` (created on operational command invocation, stored in `ctx.obj["config"]`), handling precedence: CLI flags (`--url`, `--api-key`, `--grpc-url`) > `--env-file` > `WEAVIATE_*` env vars > `--config-file` > `~/.config/weaviate/config.json` > `localhost:8080`
- **`weaviate_cli/local/`**: `LocalManager` pins a `DockerClient` to one local daemon before verifying ownership and mutating the Compose project.
- **`weaviate_cli/cloud/`**: `CloudManager` delegates binary installation and invocation to `WcloudInstaller` and `WcloudClient`. Cloud and user operations share one-time key file delivery in `weaviate_cli/credentials.py`.
- **`weaviate_cli/commands/`**: `local`, `cloud`, `config`, `mcp`, `status`, `guide`, `collection`, `tenant`, `alias`, `node`, `shard`, `replication`, `backup`, `export`, `role`, `user`, `group`
- **`weaviate_cli/specs/role.py`**: Reads native REST role definitions and permission arrays. Reject unknown or misplaced scope fields because a server can ignore them and apply a broader grant. `--allow-unknown-fields` warns and forwards unknown fields unchanged; do not mirror server permission semantics.

## Key Conventions

- **Grammar & flags**: `noun-verb` subcommands (`<resource> <action>`) and `kebab-case` long options (enforced by `test_cli_contracts.py`). Use `cls=AXGroup` for groups and `cls=ConfiguredCommand` for standalone leaves. Both supply `-h`/`--help`.
- **JSON envelope**: `ConfiguredCommand` adds `--json/--no-json` unless the leaf declares its own option. Callbacks take `app: CommandContext` as the first argument. Use `app.ok(data, text_renderer=...)` for ordinary output. Commands choose when to write raw output: `collection create --template` always writes bare JSON, `local template` writes YAML unless JSON is explicit, and `mcp config --raw` writes a bare MCP snippet. `guide` defaults to Markdown even when piped; `guide --schema` always emits an envelope.
- **Manager results**: Return Python values from new manager methods, or `None` when success has no payload. Let the command render text or pass data to `app.ok()` rather than capturing and parsing manager stdout.
- **Stream hygiene**: Keep `stdout` strictly for command output; route all warnings, progress notices, and text-mode errors to `stderr` (`app.warn()` / `click.echo(..., err=True)`).
- **Exit codes**: Managers raise typed `CLIError` for domain and validation failures. Let raw SDK exceptions propagate to `classify_exception()`; `ConfiguredCommand` emits the result with the leaf's label.
- **Safety**: Guard destructive, bulk, or credential-invalidating mutations with `--yes` via `app.require_confirmation()`. Preflight key destinations before issuing, retrieving, or rotating a key. Do not overwrite credentials. Only `--include-key` opts into plaintext stdout on success. If every requested save fails after issuance, exit nonzero and return the key on stdout for recovery, never on stderr.
- **Client lifecycle**: In synchronous SDK commands, validate the target and obtain any required confirmation before entering `with app.sdk_client() as client:`. Consume SDK iterators inside the block so text output can report completed work incrementally. Emit the final JSON envelope after the block so a close failure appears as a warning without changing the operation's exit code.
- **Formatting & typing**: `make lint` checks Ruff rules and formatting (88 columns). The McCabe complexity limit is 15; document any per-function exception. `make typecheck` runs BasedPyright in recommended mode on the package and tests, using the project baseline.

## Glossary

- **Collection definition**: Includes everything defined in a collection, including index settings, replication settings and so on. A JSON input for collection creation would be a "collection definition". A Weaviate "Class" is the legacy name for a collection.

- **Collection schema** (or class schema): Old name for "collection definition". More precisely, a "schema" in modern Weaviate nomenclature is the data schema definition. In other words - what properties a collection has, their data types, and so on.

Where there are references to the old language, update it for clarity.

## CLI validation responsibilities

Each command has up to three layers of validation, through the CLI, the Python SDK and the Weaviate server. These guides determine what are the CLI's responsibilites and what are not.

Generally speaking, the CLI's validation layer is to provide an additional layer of protection against undesirable behaviour. Providing a duplicative behaviour is wasteful, and brittle, as a server change will cause it to have errors.

**The CLI owns how it interprets input and what it sends. The target server decides whether to accept the request.** Decide per command and input form, not per field name. `collection create --from-json` passes a collection definition dictionary to the SDK; `add-vector` adds named entries under `vectorConfig` in the fetched definition. It needs the vector names to detect conflicts, not the index settings to decide what Weaviate accepts.

The CLI checks that the JSON is well formed but does not check that every field and value meets the server's requirements. If the CLI drops a supplied setting, fix the CLI translation. If the SDK or server drops it, report the limitation rather than adding a CLI check, except where a safeguard below applies.

- **Check what the command needs to understand.** Reject malformed JSON, ambiguous input sources, and shapes the command cannot interpret. Keep safeguards such as target checks and destructive-action confirmation independent of schema validity.
- **Delegate server semantics by default.** If the command forwards a value unchanged and the target rejects it clearly before mutation, do not mirror the server's allowed values or combinations. A newer server should not need a CLI release to accept a value the CLI does not interpret. A failure during shard initialization is not equivalent to rejection before creation.
- **RBAC scope safeguard.** Reject a supplied selector or scope when supported servers are known to ignore it or reinterpret it in a way that can broaden a grant or make a permission check report success for a different scope. This exception does not validate actions, patterns, or resource names. `--allow-unknown-fields` only relaxes field recognition; it does not bypass known scope safeguards.

`--validate` runs the command's local checks without loading a target profile or connecting. `--dry-run` previews the same request apply would make; it may read target state but must not write, even temporarily. Neither promises that apply will succeed. On apply, preserve the server's rejection in the structured CLI error rather than replacing it with a local guess.

## Self-Documenting CLI & Discovery

The CLI is intentionally self-sufficient — local `.claude/skills/` files were removed to prevent documentation drift (cross-surface routing skills live upstream in `weaviate/agent-skills`). Discovery lives directly in the binary via `-h`/`--help`, `weaviatectl guide [topic]`, and `weaviatectl guide --schema [topic]`.

Help, version, and guide introspection must not import the Weaviate SDK or resolve a cluster profile. Click parses operational command arguments before loading the profile, so an invalid argument takes precedence over a malformed profile. Keep SDK-backed imports off the Click declaration path. Collection definition inputs use native REST field names. `collection update` accepts a complete definition via `--definition-file` or `--definition-json`, not a patch.

When adding or changing commands or options, update the implementation, Click `--help`/epilogs, unit tests, and `weaviate_cli/commands/guide.py` (when topic notes or common workflows change).

## Testing

- Run `make test` or `pytest test/unittests` for unit tests. Unscoped pytest can run live mutations and exports against the configured cluster. Use `pytest test/integration --collect-only` to check collection without executing them.
- Keep unit tests flat by CLI resource, with separate files for shared contracts and lifecycle behavior. Keep a regression with the behavior it protects rather than in a one-off file.
- Test parsing, schemas, and config precedence with direct parametrized cases. Test version gates, recovery, and error mapping on managers. Use CLI tests for flag dispatch, envelopes, and streams; combine flags only when their interaction matters.
- Use `mock_target`, `invoke_cli`, and `invoke_json` from `test/unittests/conftest.py`. Use `FakeDocker`, `FakeWcloud`, or explicit data records from `test/unittests/fakes.py` rather than `MagicMock` for records. Use `tmp_path` instead of globally patching `Path.exists`.
- Assert error and exit codes, structured payloads, and meaningful tokens such as flags, URLs, or IDs. Avoid assertions on incidental wording and table spacing.
- Batch fresh-process checks in `test_cold_start_and_completion.py`. Inject clocks or mock sleeps so unit tests never wait for polling intervals.
- **CI**: `make lint` + `make typecheck` + build check -> unit tests (Python 3.11–3.13) -> integration tests.

## Surface boundaries

- **CLI (`weaviatectl` + `wcloud`)**: Cluster lifecycle (local Docker and Weaviate Cloud), DDL, and operational administration for shell, CI, and terminal coding agents (zero upfront prompt token cost).
- **Native Weaviate MCP (`/v1/mcp`)**: Focused live schema/tenant read, hybrid search, and RBAC-scoped object upsert for coding agents and web/non-shell agents.
- **SDKs**: Persistent user-facing applications, robust data ingestion/ETL pipelines, and code-managed schemas.
- **Agent Skills (`weaviate/agent-skills`)**: Progressive-disclosure playbooks and the routing contract between CLI, MCP, and SDK (removing helper scripts that duplicate CLI or MCP).

## Standing design rules for this fork

- **Grammar and flags:** Use `noun-verb` commands (`<resource> <action>`) and `kebab-case` flags to align with `wcloud` and improve agent `--help` discovery. Do not keep `verb-noun` aliases.
- **AX contracts:** Route all errors, warnings, and progress notices strictly to `stderr`; keep `stdout` strictly for command output. Provide global `--json` (auto-enabled when `!isatty()`) with a `data`/`error`/`metadata` envelope matching `wcloud`. Support `WEAVIATE_URL`, `WEAVIATE_API_KEY`, and `WEAVIATE_GRPC_URL` (precedence: CLI flags > `--env-file` > env vars > `--config-file` > default config > `localhost`). Use semantic exit codes (`0` ok, `1` runtime/server, `2` usage/validation, `3` auth/RBAC, `4` not found/conflict, `5` connectivity/missing dependency) and require `--yes` on destructive/bulk/credential-invalidating operations.
- **DDL scope:** Keep `collection` and `tenant` commands without QA fixtures (`collection create` uses declarative JSON-only `/v1/schema` via `--from-file`/`--from-json` backed by `weaviate-client` v4 `create_from_dict(...)`, plus `--template`, `--validate`, `--dry-run`, and `--if-not-exists`; schema evolution uses `collection add-property`, `add-vector`, `delete-vector`, `delete-property-index`, and `update`; `tenant` commands require explicit names). Defer demo datasets (`demo load movies`) to post-PoC.
- **Cloud delegation (`wcloud`):** Resolve `wcloud` user-first (`WEAVIATE_WCLOUD_PATH` > `$PATH` > managed cache). Never silently auto-download or hang in non-TTY / `--json` mode: prompt only in a TTY, otherwise require explicit `--install-wcloud` or `cloud install-wcloud` (with SHA-256 verification) or fail fast with `WCLOUD_NOT_FOUND`. Pre-check `wcloud auth whoami` and capture `wcloud`'s one-time admin API key into CLI profile / `.env`.
- **Local Docker lifecycle:** Keep `local` minimal and opinionated (`start`, `template`, `stop`, `status`, `logs`, `destroy`) wrapping Docker + Docker Compose v2 under a single dedicated project (`weaviate-cli-local`) so external containers are never touched. Easy mode (`local start [--vectorizer transformers|none]`) pulls `cr.weaviate.io/semitechnologies/weaviate:latest` + `/v1/mcp` enabled + `ENABLE_API_BASED_MODULES=true` + multi-arch `cr.weaviate.io/semitechnologies/transformers-inference:snowflake-snowflake-arctic-embed-m-v1.5-onnx` sidecar. Advanced mode (`local template` -> edit -> `local start --compose-file <path>`) pins a concrete Weaviate release version and includes commented-out RBAC/API-key settings. Both modes enable the MCP endpoint; the exported template leaves MCP writes off, while easy mode enables them.

## Ecosystem context and rationale

Non-obvious facts about surrounding Weaviate surfaces and this fork that newly instantiated agents should know:

- **Native Weaviate MCP (`/v1/mcp`):** Built into the Weaviate server binary and served over Streamable HTTP on port `8080`. Enabled by default on WCD; opt-in self-hosted via `MCP_SERVER_ENABLED=true`. Inherits cluster authentication and RBAC. Exposes `weaviate-collections-get-config`, `weaviate-tenants-list`, and `weaviate-query-hybrid`; `MCP_SERVER_WRITE_ACCESS_ENABLED=true` also permits `weaviate-objects-upsert`. Because it cannot create collections/tenants, mutate operational configs, or offload tenants (`hot`/`cold`/`frozen`), the CLI owns DDL and operational admin so `CLI -> MCP` works without throwaway SDK scripts.
- **Weaviate Cloud CLI (`wcloud`, `github.com/weaviate/weaviate-cloud`):** A separate **Go** agent-first CLI (`brew install weaviate/tap/weaviate-cloud`, `npm install -g weaviate-cloud`, `go install`) using `noun-verb` commands (`auth`, `region`, `cluster`, `guide`, `skill`) and a `data`/`error`/`metadata` JSON envelope.
  - `wcloud auth login` uses a local browser OAuth 2.0 PKCE loopback (`127.0.0.1`), which hangs in headless/sandboxed agents if called blindly; always pre-check `wcloud auth whoami` and fail fast with `WCLOUD_AUTH_REQUIRED` in non-TTY mode.
  - `wcloud cluster create --wait` prints a **one-time admin API key** that `wcloud` never stores; capturing it into CLI profile / `.env` is a primary DX/AX win.
  - Wrapping Go `wcloud` from this Python fork is an intentional PoC bridge to test single-CLI AX before deciding whether to consolidate into the Go `wcloud` binary post-PoC.
- **Why no silent `wcloud` auto-download:** Coding agent sandboxes frequently block outbound downloads or writes outside the workspace, and fetching unverified binaries at runtime is a supply-chain risk.
- **`weaviate/agent-skills` alignment:** Existing skills standardize on `WEAVIATE_URL` / `WEAVIATE_API_KEY` and Python Client v4. Matching those env vars keeps credentials consistent across surfaces and avoids failing when a sandbox blocks writes to `~/.config/weaviate/`.
- **Why `snowflake-snowflake-arctic-embed-m-v1.5-onnx` for `local start`:** `/v1/mcp` upsert and hybrid search take text rather than raw vectors, so local clusters need a default vectorizer for offline semantic search. `Snowflake/snowflake-arctic-embed-m-v1.5` matches Weaviate Embeddings on WCD (`text2vec-weaviate`) for smoother local-to-cloud migration (do not confuse it with the older `v1.0` `snowflake-snowflake-arctic-embed-m-onnx` tag, which has an incompatible vector space; migrating a collection to WCD still swaps `text2vec-transformers` to `text2vec-weaviate`). Emit a `stderr` pull notice on first run and keep `--vectorizer none` for fast admin-only/CI runs.
- **QA-era pitfalls in the original fork (do not carry forward):**
  - `collection_manager.py` hardcoded a 16-property `Movies` schema unless `--force_auto_schema` was passed, and `defaults.py` defaulted `--collection` to `"Movies"` (even on `delete collection`) and `--replication_factor` to `3`.
  - Commands echoed `Error:` to `stdout` instead of `stderr`, and `ConfigManager` printed gRPC fallback warnings to `stdout`, corrupting `--json`.
  - Destructive commands (`delete collection --all`, `delete all-replications`) lacked `--yes` guards, and all errors exited with code `1`.
