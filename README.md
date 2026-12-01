# Weaviate CLI

Use `weaviate-cli` with a shell-capable coding agent to manage Weaviate clusters, define collections and tenants, and administer access, backups and replication. You can run the same commands yourself. The first prompt below needs neither a cluster nor credentials.

## Install this fork

From a checkout of this repository, install the CLI with [uv](https://docs.astral.sh/uv/) and Python 3.11 or later:

```bash
uv tool install .
weaviate-cli --version
weaviate-cli collection create --help
```

Start your agent in a shell where those commands work. If it needs syntax, point it to `weaviate-cli guide` or a command's `--help`. Commands use resource-first names: `collection get`, not `get collection`.

## Usage examples:

### Try it without a cluster: fix a schema

Paste this into your agent:

> I'm preparing a Weaviate collection called `PilotNotes` with one text property called `body` and no vectorizer. Use `weaviate-cli` to validate this JSON locally: `{"name":"PilotNotes","vectorizer":"none","properties":[{"name":"body","type":"text"}]}`. If the CLI rejects it, correct the JSON and run the validation again. Show me the schema that passed and tell me what the check establishes. Don't connect to a cluster or create anything.

The two field names are deliberately wrong: the collection name goes in `class`, and the property's type goes in `dataType` as an array. Look for a second `collection create --validate` invocation that reports `valid: true` and `cluster_checked: false`. That tells you the CLI accepted the correction, not that a particular server will accept it or that the name is available.

### Validate input or preview a change

`--validate` checks input without loading cluster configuration. `--dry-run` checks live state on the resolved cluster and reports what the CLI would do without writing. Choose one mode per invocation. A preview may require read permissions that a write doesn't need. It is not approval, a test of write permissions, or a guarantee about a later write.

| Command | `--validate` | `--dry-run` |
|---|---|---|
| `collection create` | Collection schema | Create, skip an existing name, or report a conflict |
| `collection update` | Flags or JSON patch; does not check live vector names or index types | Effective settings for a JSON patch or flag-based update |
| `collection delete` | | Named collection to delete; no object scan |
| `collection add-property`, `collection add-vector` | JSON or flag-based definition | Names to add or skip, or a conflict |
| `alias update` | | Current and proposed collection |
| `role create`, `role add-permission`, `role revoke-permission` | Permission expressions | |

For example, `weaviate-cli collection delete PilotNotes --dry-run` checks whether `PilotNotes` exists. Deleting it still requires a separate `collection delete PilotNotes --yes` invocation.

### Try it on a disposable cluster: create and read back

**Choose the target first.** If you already have a disposable cluster, set `WEAVIATE_URL` to its REST endpoint and, if needed, `WEAVIATE_API_KEY` and `WEAVIATE_GRPC_URL` in the agent's environment. Keep the key out of the prompt. If you use an env file instead, tell the agent to pass `--env-file <path>` before the command on every invocation; the CLI does not automatically load a project `.env`.

```bash
weaviate-cli config show    # Show the resolved target with credentials redacted; no connection
weaviate-cli status         # Inspect the live cluster
```

Check **both** endpoints in `config show`. Changing the REST origin or gRPC peer drops inherited authentication and headers; supply the key for the new pair in the same configuration source or at higher precedence. When using credentials, both transports require TLS unless the respective endpoint is loopback. Use `grpcs://` for a TLS gRPC endpoint on a custom port.

**Need a local target?** With Docker and Compose v2 running, first run `weaviate-cli local status`. If the CLI project `weaviate-cli-local` already exists, don't stop or reuse it without its owner's approval: changing directories does not create a separate stack. Otherwise, `weaviate-cli local start --vectorizer none` starts an admin-only stack for this exercise. Check that `config show` points to the REST and gRPC endpoints reported by `local start` before continuing.

Once you've confirmed the disposable target, give your agent this prompt:

> Use `weaviate-cli` on the disposable cluster I've configured. First check whether `PilotNotes` exists. If it does, stop and ask me before changing it. If the CLI confirms it's missing, create it with one text property called `body` and no vectorizer. Read the schema back from the server and tell me the property name, its type and the vectorizer. Leave the collection in place. Don't start, stop or destroy any clusters.

The evidence is the schema returned by `weaviate-cli collection get PilotNotes`, not the create command's success message. Expect `body` with `dataType: ["text"]` and `vectorizer: "none"`. If you started the local stack for this task, `weaviate-cli local stop` stops it and keeps its data. `local destroy --yes` removes its managed volumes as well.

### Other tasks to give your agent

- **Inspect without changing anything:** "Use `weaviate-cli` to show me which cluster I'm targeting, whether it's ready, and which collections my identity can see. Distinguish a permissions error from an empty list. Don't change anything."
- **Prepare a Cloud sandbox:** "Use `weaviate-cli guide cloud` and check whether I'm signed in. Show me the proposed region and where you'll save the one-time admin key. Ask before provisioning anything, and don't print the key." Cloud provisioning delegates to `wcloud`. Complete `cloud login` in an interactive terminal if needed. Use a new, gitignored file with `--wait --write-env <path>` to capture the key. This fork provisions sandboxes; it does not delete Cloud clusters.
- **Inspect backups:** "Use `weaviate-cli` to list backups on the filesystem backend and report the most recent successful backup you can find. If that backend isn't configured, tell me. Don't start a backup or restore one."

`backup create`, `backup restore` and `export create` submit the job once. To observe it, use `backup get` (add `--restore` for a restore) or `export get` with the original ID, backend and storage location. By default `get` checks once; `--wait-seconds 60` polls for up to 60 seconds, then allows one extra second for client cleanup. Cleanup warnings do not change the job result. `WAIT_TIMEOUT` means the CLI did not observe completion, not that the remote job failed. Retry `get`, not the mutation.

## Which tool should the agent use?

| Task | Tool |
| --- | --- |
| Manage clusters, schemas, tenants, aliases, roles, users, shards, backups or exports | **CLI.** `weaviate-cli guide <topic>` lists the relevant commands; `weaviate-cli guide --schema` returns the command tree as JSON. |
| Search or upsert objects from an agent | **Native Weaviate MCP** (`/v1/mcp`). Use `weaviate-cli mcp config` to generate the client configuration. |
| Build an application or a repeatable ingestion pipeline | **Weaviate SDK** in the application's language. |

For scripts, use `--json` for structured command results (`data`, `error`, `metadata`) and check the process exit code. Run `weaviate-cli --help` for exit codes and connection precedence. For development setup and tests, see [Contributing](CONTRIBUTING.md).

[BSD 3-Clause License](LICENSE)
