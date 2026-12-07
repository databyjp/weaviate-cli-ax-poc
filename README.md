# weaviatectl

Use `weaviatectl` with a shell-capable coding agent to manage Weaviate clusters, define collections and tenants, and administer access, backups and replication. You can run the same commands yourself. The first prompt below needs neither a cluster nor credentials.

This PoC targets the Weaviate `1.41` series. See [server compatibility](#check-server-compatibility) for how it handles older, newer, and prerelease servers.

`weaviatectl` installs under its own binary name so it coexists cleanly with legacy `weaviate-cli`.

## Install this fork

Install with [uv](https://docs.astral.sh/uv/) and Python 3.11 or later — either directly from GitHub or from a local checkout:

```bash
# Directly from GitHub
uv tool install git+https://github.com/databyjp/weaviate-cli-ax-poc

# Or from a local checkout
uv tool install .

weaviatectl --version
weaviatectl collection create --help
```

To remove it later, run `uv tool uninstall weaviatectl`.

Start your agent in a shell where those commands work. If it needs syntax, point it to `weaviatectl guide` or a command's `--help`. Commands use resource-first names: `collection get`, not `get collection`.

## Usage examples

### Try it without a cluster: prepare a collection definition

Paste this into your agent:

> I'm preparing a Weaviate collection called `PilotNotes` with one text property called `body` and no vectorizer. Use `weaviatectl` to validate this JSON locally: `{"name":"PilotNotes","vectorizer":"none","properties":[{"name":"body","dataType":["text"]}]}`. If the CLI rejects it, correct the JSON and run the validation again. Show me the schema that passed and tell me what the check establishes. Don't connect to a cluster or create anything.

The CLI needs `class` to identify the collection. After correcting `name` to `class`, look for `valid: true` and `cluster_checked: false`. That means the CLI could prepare the definition. It did not check Weaviate field names, values, or name availability.

### Check server compatibility

`weaviatectl` checks the major and minor version from the SDK handshake. A `1.41` prerelease such as `1.41.0-rc.1` passes the check; CI tests the stable patch named in `status`, not prerelease builds.

On an older series, SDK commands fail with `UNSUPPORTED_SERVER_VERSION` (exit `5`), and shell completion returns no role or collection names. On a newer series such as `1.42`, SDK commands warn on stderr and in JSON `metadata.warnings` without changing the exit code. Shell completion stays silent.

`weaviatectl status` reports the connected server version, the minimum required version, and the tested patch pin.

`role get` and `role list` report assigned permissions, not effective access. Granting `manage_namespaces` does not enable or license namespaces.

### Validate input or preview a change

`--validate` checks input without loading cluster configuration. `--dry-run` checks live state on the resolved cluster and reports what the CLI would do without writing. Choose one mode per invocation. A preview may require read permissions that a write doesn't need. It is not approval, a test of write permissions, or a guarantee about a later write.

| Command | `--validate` | `--dry-run` |
|---|---|---|
| `collection create` | Collection schema | Create, skip an existing name, or report a conflict |
| `collection update` | Definition is a JSON object and `class` matches NAME | Target and complete definition to submit |
| `collection delete` | | Named collection to delete; no object scan |
| `collection add-property`, `collection add-vector` | JSON or flag-based definition | Names to add or skip, or a conflict |
| `alias update` | | Current and proposed collection |
| `role create`, `role add-permission`, `role revoke-permission`, `role check-permission` | Native REST role JSON or permission array | |

Use native REST field names in collection definitions. `create` and `update` read `class` case-insensitively without rewriting the document. Supply one spelling only. Offline validation reports the name you submitted; a successful create reports the canonical collection name for subsequent commands.

See the [named-vector example](weaviate_cli/named-vector-example.md), also available in `weaviatectl guide collection`, for REST JSON and equivalent typed Python SDK code, plus a targeted validate, preview, create, and read-back workflow.

For `collection update`, export the complete definition, edit it, then submit it. The CLI does not merge patches or accept individual update flags. If the definition enables object TTL, apply requires `--yes` because it can delete objects.

```bash
weaviatectl collection get Articles --no-json > articles.json
# Edit articles.json, preserving settings you want to keep.
weaviatectl collection update Articles --definition-file articles.json --dry-run
weaviatectl collection update Articles --definition-file articles.json
```

For example, `weaviatectl collection delete PilotNotes --dry-run` checks that `PilotNotes` is a collection, not an alias. Deleting it still requires a separate `collection delete PilotNotes --yes` invocation.

### Create a role from a native definition

```bash
weaviatectl role get reader --raw > role.json
# Edit the name and permissions before creating a new role.
weaviatectl role create --definition-file role.json --validate
weaviatectl role create --definition-file role.json
```

For `role add-permission`, `role revoke-permission`, or `role check-permission`, pass a JSON array of permission objects rather than a whole role. See `weaviatectl guide role` for the input options and the unknown-field safeguard.

### Try it on a disposable cluster: create and read back

**Choose the target first.** If you already have a disposable cluster, set `WEAVIATE_URL` to its REST endpoint and, if needed, `WEAVIATE_API_KEY` and `WEAVIATE_GRPC_URL` in the agent's environment. Keep the key out of the prompt. If you use an env file instead, tell the agent to pass `--env-file <path>` before the command on every invocation; the CLI does not automatically load a project `.env`.

```bash
weaviatectl config show    # Show the resolved target with credentials redacted; no connection
weaviatectl status         # Inspect the live cluster
```

Check **both** endpoints in `config show`. Changing the REST origin, REST path, or gRPC peer drops inherited authentication and headers; supplying a replacement API key also drops lower-layer headers. With `--config-file`, a shell or `--env-file` `WEAVIATE_API_KEY` requires `WEAVIATE_URL` in the same source unless `--api-key` explicitly replaces it; overriding the REST URL with `WEAVIATE_URL` (or `--url` + `--api-key`) resets any lower-layer gRPC peer unless you also set `WEAVIATE_GRPC_URL` or `--grpc-url`. When using credentials, both transports require TLS unless the respective endpoint is loopback. Use `grpcs://` for a TLS gRPC endpoint on a custom port.

**Need a local target?** With Docker and Compose v2 running, first run `weaviatectl local status`. If the CLI project `weaviate-cli-local` already exists, don't stop or reuse it without its owner's approval: changing directories does not create a separate stack. Otherwise, `weaviatectl local start --vectorizer none` starts an admin-only stack for this exercise. Check that `config show` points to the REST and gRPC endpoints reported by `local start` before continuing.

Once you've confirmed the disposable target, give your agent this prompt:

> Use `weaviatectl` on the disposable cluster I've configured. First check whether `PilotNotes` exists. If it does, stop and ask me before changing it. If the CLI confirms it's missing, create it with one text property called `body` and no vectorizer. Read the schema back from the server and tell me the property name, its type and the vectorizer. Leave the collection in place. Don't start, stop or destroy any clusters.

The evidence is the schema returned by `weaviatectl collection get PilotNotes`, not the create command's success message. Expect `body` with `dataType: ["text"]` and `vectorizer: "none"`. If you started the local stack for this task, `weaviatectl local stop` stops it and keeps its data. `local destroy --yes` removes its managed volumes and retains the Docker images, which other projects may use.

The default local stack does not enable RBAC, backups, or exports. Run `weaviatectl guide local` for fresh-stack Compose recipes, including how to join an app's existing Docker network without publishing host ports. The exported `local template` enables the MCP endpoint but leaves MCP writes off; easy `local start` still enables them. See `weaviatectl guide mcp` for how to opt in on an edited template.

### Other tasks to give your agent

- **Inspect without changing anything:** "Use `weaviatectl` to show me which cluster I'm targeting, whether it's ready, and which collections my identity can see. Report explicit permission errors. Don't assume an empty list means the cluster has no collections. Don't change anything."
- **Prepare a Cloud sandbox:** "Use `weaviatectl guide cloud` and check whether I'm signed in. Show me the proposed region and where you'll save the one-time admin key. Ask before provisioning anything, and don't print the key." Cloud provisioning delegates to `wcloud`. Complete `cloud login` in an interactive terminal if needed. Use a new, gitignored file with `--wait --write-env <path>` to capture the key. This fork provisions sandboxes; it does not delete Cloud clusters.
- **Inspect backups:** "Use `weaviatectl` to list backups on the filesystem backend and report the most recent successful backup you can find. If that backend isn't configured, tell me. Don't start a backup or restore one."

The `collection list` total and `status` collection count cover only the collections Weaviate returns to your identity. In `status` JSON, `collections.accessible: true` means the list request succeeded, not that the list is complete.

`backup create`, `backup restore` and `export create` submit the job once. To observe it, use `backup get` (add `--restore` for a restore) or `export get` with the original ID, backend and storage location. By default `get` checks once; `--wait-seconds 60` polls for up to 60 seconds, then allows one extra second for client cleanup. Cleanup warnings do not change the job result. `WAIT_TIMEOUT` means the CLI did not observe completion, not that the remote job failed. Retry `get`, not the mutation.

## Running inside sandboxed harnesses

Many coding agents run shell commands inside a filesystem and network sandbox:

- **Works fully offline and sandboxed:** `guide`, `config show`, `--validate`, `local template`, and `mcp config` (without `--check`).
- **Needs cluster network access:** `status` and all live cluster DDL/admin commands (`collection`, `tenant`, `role`, `user`, `backup`, etc.).
- **Needs host/sandbox permissions:** `local` needs access to the local Docker socket; `cloud` needs outbound network access plus access to `wcloud`'s credentials directory (`~/Library/Application Support/wcloud` on macOS, `~/.config/wcloud` on Linux).

## Which tool should the agent use?

| Task | Tool |
| --- | --- |
| Manage clusters, schemas, tenants, aliases, roles, users, groups, shards, backups or exports | **CLI (`weaviatectl`).** `weaviatectl guide <topic>` lists the relevant commands; `weaviatectl guide --schema <topic>` returns the topic's command tree as JSON (prefer passing `<topic>` — the full `--schema` output is large). |
| Search or upsert objects from an agent | **Native Weaviate MCP** (`/v1/mcp`). Use `weaviatectl mcp config` to generate the client configuration. |
| Build an application or a repeatable ingestion pipeline | **Weaviate SDK** in the application's language. |

For scripts, use `--json` for structured command results (`data`, `error`, `metadata`) and check the process exit code. Run `weaviatectl --help` for exit codes and connection precedence. For development setup and tests, see [Contributing](CONTRIBUTING.md).

## Reporting feedback

Share feedback in internal Slack **`#proj-ax`**. The most useful reports include:
- The CLI version (`weaviatectl --version`).
- Which agent harness and model you used (e.g. Claude Code, Cursor, Codex, etc.).
- What task or prompt you gave it.
- Anywhere the agent got stuck, retried flags, hit unclear error messages, or needed extra nudging.

[BSD 3-Clause License](LICENSE)
