ASYNC_REPLICATION_CONFIG_KEYS = {
    "max_workers",
    "hashtree_height",
    "frequency",
    "frequency_while_propagating",
    "alive_nodes_checking_frequency",
    "logging_frequency",
    "diff_batch_size",
    "diff_per_node_timeout",
    "pre_propagation_timeout",
    "propagation_timeout",
    "propagation_limit",
    "propagation_delay",
    "propagation_concurrency",
    "propagation_batch_size",
}


# Removed from the Weaviate server schema in v1.37.3. Still accepted by the CLI so
# that users targeting older servers are not broken, but ignored by newer servers.
ASYNC_REPLICATION_CONFIG_DEPRECATED_KEYS = {
    "max_workers",
    "alive_nodes_checking_frequency",
}

ASYNC_REPLICATION_CONFIG_REMOVED_VERSION = "1.37.3"

ASYNC_REPLICATION_CONFIG_RESET = "reset"

ASYNC_REPLICATION_CONFIG_HELP = (
    "Async replication config as key=value pairs. Can be specified multiple times. "
    "Valid keys: " + ", ".join(sorted(ASYNC_REPLICATION_CONFIG_KEYS)) + ". "
    "All values must be integers. "
    'Use "reset" to revert all async replication settings to server defaults (update only). '
    "Requires Weaviate >= v1.36.0. From v1.38 onward the server controls async replication. "
    "Deprecated keys, ignored by Weaviate >= v"
    + ASYNC_REPLICATION_CONFIG_REMOVED_VERSION
    + ": "
    + ", ".join(sorted(ASYNC_REPLICATION_CONFIG_DEPRECATED_KEYS))
    + "."
)


def parse_async_replication_config(
    config_tuples: tuple | None,
) -> dict | None:
    """Parse async replication config key=value tuples into a dict.

    Args:
        config_tuples: Tuple of "key=value" strings, e.g. ("max_workers=10", "frequency=60"),
            or a single "reset" to revert all settings to server defaults.

    Returns:
        Dict mapping parameter names to integer values, empty dict for "reset",
        or None if empty/None.

    Raises:
        ValueError: If a key is unknown or a value is not a valid integer.
    """
    if not config_tuples:
        return None

    if (
        len(config_tuples) == 1
        and config_tuples[0].strip().lower() == ASYNC_REPLICATION_CONFIG_RESET
    ):
        return {}

    result = {}
    for item in config_tuples:
        if "=" not in item:
            raise ValueError(
                f"Invalid async replication config format: '{item}'. Expected key=value."
            )
        key, value = item.split("=", 1)
        key = key.strip()
        value = value.strip()

        if key not in ASYNC_REPLICATION_CONFIG_KEYS:
            raise ValueError(
                f"Unknown async replication config key: '{key}'. "
                f"Valid keys: {', '.join(sorted(ASYNC_REPLICATION_CONFIG_KEYS))}"
            )

        try:
            result[key] = int(value)
        except ValueError as exc:
            raise ValueError(
                f"Invalid value for '{key}': '{value}'. Must be an integer."
            ) from exc

    return result
