"""Compatibility imports for connection configuration."""

from weaviate_cli.config import (
    ConfigManager,
    ResolvedConnection,
    connection_options,
    parse_env_file,
    resolve_connection,
)

__all__ = [
    "ConfigManager",
    "ResolvedConnection",
    "connection_options",
    "parse_env_file",
    "resolve_connection",
]
