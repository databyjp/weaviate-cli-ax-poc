import pytest

from weaviate_cli.specs.async_replication import (
    ASYNC_REPLICATION_CONFIG_DEPRECATED_KEYS,
    ASYNC_REPLICATION_CONFIG_HELP,
    ASYNC_REPLICATION_CONFIG_KEYS,
    parse_async_replication_config,
)


def test_parse_async_replication_config_none():
    assert parse_async_replication_config(None) is None


def test_parse_async_replication_config_empty():
    assert parse_async_replication_config(()) is None


def test_parse_async_replication_config_multiple_keys():
    result = parse_async_replication_config(
        ("max_workers=10", "frequency=60", "propagation_concurrency=4")
    )
    assert result == {"max_workers": 10, "frequency": 60, "propagation_concurrency": 4}


def test_parse_async_replication_config_all_keys():
    all_keys = (
        "max_workers=1",
        "hashtree_height=2",
        "frequency=3",
        "frequency_while_propagating=4",
        "alive_nodes_checking_frequency=5",
        "logging_frequency=6",
        "diff_batch_size=7",
        "diff_per_node_timeout=8",
        "pre_propagation_timeout=9",
        "propagation_timeout=10",
        "propagation_limit=11",
        "propagation_delay=12",
        "propagation_concurrency=13",
        "propagation_batch_size=14",
    )
    result = parse_async_replication_config(all_keys)
    assert result is not None
    assert len(result) == 14
    assert result["max_workers"] == 1
    assert result["propagation_batch_size"] == 14


def test_parse_async_replication_config_invalid_key():
    with pytest.raises(ValueError, match="Unknown async replication config key"):
        parse_async_replication_config(("invalid_key=10",))


def test_parse_async_replication_config_invalid_value():
    with pytest.raises(ValueError, match="Must be an integer"):
        parse_async_replication_config(("max_workers=abc",))


def test_parse_async_replication_config_missing_equals():
    with pytest.raises(ValueError, match="Expected key=value"):
        parse_async_replication_config(("max_workers",))


def test_parse_async_replication_config_reset():
    result = parse_async_replication_config(("reset",))
    assert result == {}


def test_parse_async_replication_config_reset_case_insensitive():
    assert parse_async_replication_config(("Reset",)) == {}
    assert parse_async_replication_config(("RESET",)) == {}
    assert parse_async_replication_config((" reset ",)) == {}


def test_parse_async_replication_config_reset_with_other_keys():
    with pytest.raises(ValueError, match="Expected key=value"):
        parse_async_replication_config(("reset", "max_workers=10"))


def test_deprecated_async_replication_keys():
    assert {
        "max_workers",
        "alive_nodes_checking_frequency",
    } == ASYNC_REPLICATION_CONFIG_DEPRECATED_KEYS


@pytest.mark.parametrize("key", ["max_workers", "alive_nodes_checking_frequency"])
def test_deprecated_async_replication_keys_still_accepted(key):
    """Deprecated keys must keep parsing, so older servers are not broken."""
    assert key in ASYNC_REPLICATION_CONFIG_KEYS
    assert parse_async_replication_config((f"{key}=10",)) == {key: 10}


@pytest.mark.parametrize("key", ["max_workers", "alive_nodes_checking_frequency"])
def test_async_replication_help_flags_deprecated_keys(key):
    assert "Deprecated keys, ignored by Weaviate >= v1.37.3" in (
        ASYNC_REPLICATION_CONFIG_HELP
    )
    assert key in ASYNC_REPLICATION_CONFIG_HELP
