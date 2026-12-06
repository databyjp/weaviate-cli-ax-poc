"""Complete existing role and collection names against the selected CLI target."""

from contextlib import closing

import click
from click.core import ParameterSource

from weaviate_cli.errors import CLIError
from weaviate_cli.managers.config_manager import ConfigManager, connection_options
from weaviate_cli.sdk_warnings import prepare_sdk
from weaviate_cli.version import ensure_supported_server_version


def _completion_config(ctx: click.Context) -> ConfigManager | None:
    root = ctx.find_root()
    options = connection_options(root.params)
    # Click's resilient parser turns invalid values (e.g. a missing --config-file)
    # into None. Don't interpret an invalid explicit target as the default target.
    if any(
        value is None and root.get_parameter_source(name) is ParameterSource.COMMANDLINE
        for name, value in options.items()
    ):
        return None
    try:
        return ConfigManager(**options)
    except (CLIError, OSError, ValueError):
        return None


def role_name_complete(
    ctx: click.Context, param: click.Parameter, incomplete: str
) -> list[str]:
    try:
        config = _completion_config(ctx)
        if config is None:
            return []
        prepare_sdk()

        with closing(config.get_client()) as client:
            ensure_supported_server_version(client)
            roles = client.roles.list_all().values()
            return [
                role.name for role in roles if incomplete.lower() in role.name.lower()
            ]
    except Exception:
        return []


def collection_name_complete(
    ctx: click.Context, param: click.Parameter, incomplete: str
) -> list[str]:
    try:
        config = _completion_config(ctx)
        if config is None:
            return []
        prepare_sdk()
        from weaviate_cli.managers.collection_manager import CollectionManager

        with closing(config.get_client()) as client:
            ensure_supported_server_version(client)
            names = CollectionManager(client).get_all_collections()
            return [name for name in names if incomplete.lower() in name.lower()]
    except Exception:
        return []
