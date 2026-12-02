"""CLI contracts for offline validation and read-only mutation previews."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from weaviate_cli.main import main


@pytest.mark.parametrize(
    "command",
    [
        ["collection", "create", "Books", "--from-json", "{}"],
        ["collection", "update", "Books", "--from-json", '{"description":"new"}'],
        ["collection", "update", "Books", "--auto-tenant-creation", "true"],
        [
            "collection",
            "update",
            "Books",
            "--vector-index",
            "hnsw",
            "--vector-name",
            "unknown",
        ],
        [
            "collection",
            "add-property",
            "Books",
            "--name",
            "title",
            "--data-type",
            "text",
        ],
        ["collection", "add-vector", "Books", "title", "--vectorizer", "none"],
        *(
            ["role", action, "reader", "-p", "read_mcp"]
            for action in ("create", "add-permission", "revoke-permission")
        ),
    ],
)
def test_validate_never_loads_target(cli_runner, command):
    with patch(
        "weaviate_cli.main.ConfigManager", side_effect=AssertionError("offline")
    ) as config:
        result = cli_runner.invoke(main, [*command, "--validate"])
        text = cli_runner.invoke(main, [*command, "--validate", "--no-json"])
    assert result.exit_code == text.exit_code == 0, result.stdout
    assert result.stderr == text.stderr == ""
    data = json.loads(result.stdout)["data"]
    assert data["valid"] and not data["cluster_checked"]
    assert text.stdout.strip() == data["message"] == "Input valid; cluster not checked"
    config.assert_not_called()


@pytest.mark.parametrize(
    "command",
    [
        ["collection", action, "Books", "--validate", "--dry-run"]
        for action in ("create", "update", "add-property", "add-vector")
    ]
    + [
        ["collection", "create", "--template", "--dry-run"],
        ["collection", "create", "--check-cluster"],
        ["collection", "get", "Books", "--dry-run"],
        ["collection", "delete", "Books", "--validate"],
        ["collection", "create", "--dry-run", "--from-json", '{"name":"Books"}'],
        [
            "collection",
            "update",
            "Books",
            "--from-json",
            '{"class":"Renamed"}',
            "--dry-run",
        ],
        ["collection", "update", "Books", "--vector-name", "x", "--dry-run"],
        ["collection", "update", "Books", "--rq-bits", "3", "--dry-run"],
        ["collection", "add-vector", "Books", "title", "--rq-bits", "3", "--dry-run"],
        ["collection", "add-property", "Books", "--from-json", "{}", "--validate"],
        ["role", "create", "reader", "-p", "read_mcp", "-p", "invalid", "--validate"],
    ],
)
def test_mode_and_input_errors_precede_target_resolution(cli_runner, command):
    with patch(
        "weaviate_cli.main.ConfigManager",
        side_effect=AssertionError("unexpected config load"),
    ) as config:
        result = cli_runner.invoke(main, command)
    assert result.stderr == ""
    assert result.exit_code == 2, result.stdout
    assert json.loads(result.stdout)["error"]
    config.assert_not_called()


def test_alias_preview_fails_if_destination_is_missing(reads, invoke_preview):
    reads.client.alias.get.return_value = SimpleNamespace(collection="Books")
    reads.client._connection.get.return_value = httpx.Response(404)
    assert (
        invoke_preview("alias", "update", "Search", "Missing", exit_code=4)["code"]
        == "COLLECTION_NOT_FOUND"
    )


def test_alias_preview_reads_current_binding_and_qualified_destination(
    reads, invoke_preview
):
    reads.client.alias.get.return_value = SimpleNamespace(collection="book:Old")
    data = invoke_preview("alias", "update", "book:Search", "book:New")
    assert (data["current_collection"], data["collection"]) == ("book:Old", "book:New")
    reads.client.alias.get.assert_called_once_with(alias_name="book:Search")
    assert reads.client._connection.get.call_args.kwargs["path"] == "/schema/book:New"
