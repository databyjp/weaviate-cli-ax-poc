import inspect
from functools import partial

import click

from weaviate_cli import __version__
from weaviate_cli.commands.alias import alias_group
from weaviate_cli.commands.backup import backup_group
from weaviate_cli.commands.cloud import cloud_group
from weaviate_cli.commands.collection import collection_group
from weaviate_cli.commands.config import config_group
from weaviate_cli.commands.export import export_group
from weaviate_cli.commands.group import group_group
from weaviate_cli.commands.guide import guide_command
from weaviate_cli.commands.local import local_group
from weaviate_cli.commands.mcp import mcp_group
from weaviate_cli.commands.node import node_group
from weaviate_cli.commands.replication import replication_group
from weaviate_cli.commands.role import role_group
from weaviate_cli.commands.shard import shard_group
from weaviate_cli.commands.status import status_command
from weaviate_cli.commands.tenant import tenant_group
from weaviate_cli.commands.user import user_group
from weaviate_cli.help_text import (
    CONNECTION_PRECEDENCE_TEXT,
    OUTPUT_AND_EXIT_CODES_TEXT,
    connection_precedence,
    exit_codes,
)
from weaviate_cli.managers.config_manager import ConfigManager, connection_options
from weaviate_cli.runtime import (
    AXGroup,
    RuntimeContext,
    resolve_json_output,
)
from weaviate_cli.version import minimum_server_version

_CONNECTION_HELP = "\n".join(connection_precedence(markdown=False))
ROOT_HELP = f"""Weaviate CLI for cluster lifecycle (local Docker & Weaviate Cloud), DDL, and admin.

Requires Weaviate {{tested_minor}}+ (tested against {{tested_minor}}.x). The check compares
major and minor versions, so prereleases of the target series pass.

Scope: manages local Docker clusters, Weaviate Cloud provisioning (via wcloud),
collections, tenants, aliases, nodes, shards, replication, backups, exports,
roles, users, and OIDC groups. For querying or upserting object data, use
Weaviate's native MCP endpoint (/v1/mcp) or an SDK.

\b
{CONNECTION_PRECEDENCE_TEXT}:
{_CONNECTION_HELP}

\b
{OUTPUT_AND_EXIT_CODES_TEXT}:
  Structured JSON envelope (data/error/metadata) is enabled automatically when
  stdout is not a TTY; override with --json or --no-json.
  Exit codes: {exit_codes(markdown=False)}.
  Tip: run 'weaviatectl status' to inspect connectivity/modules, or 'weaviatectl guide [topic]' for workflows, full syntax, and Weaviate best practices.
"""


class _RootGroup(AXGroup):
    """Fill the server requirement into root help when help is rendered."""

    def format_help_text(
        self, ctx: click.Context, formatter: click.HelpFormatter
    ) -> None:
        minimum = minimum_server_version()
        text = (
            inspect.cleandoc(self.help or "")
            .partition("\f")[0]
            .replace("{tested_minor}", minimum.rsplit(".", 1)[0])
        )
        formatter.write_paragraph()
        with formatter.indentation():
            formatter.write_text(text)


def print_version(ctx: click.Context, param: click.Parameter, value: bool) -> None:
    if not value or ctx.resilient_parsing:
        return
    click.echo(
        f"weaviatectl version {__version__} (Weaviate {minimum_server_version()}+)"
    )
    ctx.exit()


@click.group(cls=_RootGroup, help=ROOT_HELP)
@click.option(
    "--url",
    required=False,
    type=str,
    default=None,
    help="Weaviate REST endpoint URL (overrides WEAVIATE_URL). SDK commands require a cluster URL without a path prefix.",
)
@click.option(
    "--api-key",
    required=False,
    type=str,
    default=None,
    help="Weaviate API key (overrides WEAVIATE_API_KEY).",
)
@click.option(
    "--grpc-url",
    required=False,
    type=str,
    default=None,
    help="Weaviate gRPC endpoint URL (overrides WEAVIATE_GRPC_URL).",
)
@click.option(
    "--env-file",
    required=False,
    type=click.Path(dir_okay=False),
    default=None,
    help="Load WEAVIATE_URL, WEAVIATE_API_KEY, and WEAVIATE_GRPC_URL from a .env file.",
)
@click.option(
    "--config-file",
    required=False,
    type=click.Path(exists=True),
    is_flag=False,
    help="Path to a JSON config file (default: ~/.config/weaviate/config.json). With this option, WEAVIATE_API_KEY requires WEAVIATE_URL in the same source unless --api-key overrides it.",
)
@click.option(
    "--user",
    required=False,
    type=str,
    help="User key inside the config file when auth.type is 'user'.",
)
@click.option(
    "--json/--no-json",
    "json_output",
    default=None,
    help="Emit data/error/metadata JSON envelope (auto-enabled when stdout is not a TTY).",
)
@click.option(
    "--version",
    is_flag=True,
    callback=print_version,
    expose_value=False,
    is_eager=True,
    help="Print the CLI version and exit.",
)
@click.pass_context
def main(
    ctx: click.Context,
    json_output: bool | None,
    **root_options: str | None,
) -> None:
    runtime = RuntimeContext(
        json_output=resolve_json_output(json_output),
        explicit_json=json_output,
    )
    ctx.obj = {
        "runtime": runtime,
        "load_config": partial(ConfigManager, **connection_options(root_options)),
    }


main.add_command(status_command)
main.add_command(guide_command)
main.add_command(config_group)
main.add_command(mcp_group)
main.add_command(local_group)
main.add_command(cloud_group)
main.add_command(collection_group)
main.add_command(tenant_group)
main.add_command(alias_group)
main.add_command(node_group)
main.add_command(shard_group)
main.add_command(replication_group)
main.add_command(backup_group)
main.add_command(export_group)
main.add_command(role_group)
main.add_command(user_group)
main.add_command(group_group)

if __name__ == "__main__":
    main()
