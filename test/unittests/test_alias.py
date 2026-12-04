from types import SimpleNamespace
from unittest.mock import call

import httpx
import pytest
from weaviate.aliases.alias import AliasReturn
from weaviate.exceptions import UnexpectedStatusCodeError


@pytest.mark.parametrize(
    "command,sdk_call",
    [
        (
            "create live Books",
            call.create(alias_name="live", target_collection="Books"),
        ),
        (
            "update live Books",
            call.update(alias_name="live", new_target_collection="Books"),
        ),
        ("delete live --yes", call.delete(alias_name="live")),
    ],
)
def test_alias_mutates_only_selected_binding(
    mock_target, invoke_json, command, sdk_call
):
    mock_target.client.alias.update.return_value = True
    mock_target.client.alias.delete.return_value = True
    invoke_json(f"alias {command}")
    assert mock_target.client.alias.method_calls == [sdk_call]


@pytest.mark.parametrize(
    "status,message,code,exit_code",
    [
        (
            422,
            "validation: updating schema: TYPE_CREATE_ALIAS: create alias: Live, alias already exists",
            "CONFLICT",
            4,
        ),
        (
            500,
            "rpc error: code = Internal desc = updating schema: TYPE_CREATE_ALIAS: create alias: Live, alias already exists",
            "CONFLICT",
            4,
        ),
        (422, "collection already exists", "SERVER_VALIDATION_ERROR", 2),
        (
            500,
            "rpc error: code = Internal desc = updating schema: TYPE_CREATE_ALIAS: create alias: Live, class already exists",
            "SERVER_ERROR",
            1,
        ),
    ],
)
def test_alias_create_classifies_duplicate_without_reading(
    mock_target, invoke_json, status, message, code, exit_code
):
    alias = mock_target.client.alias
    alias.create.side_effect = UnexpectedStatusCodeError(
        "create aliases", httpx.Response(status, json={"error": [{"message": message}]})
    )
    _, envelope = invoke_json("alias create Live Books", expect_exit=exit_code)
    assert envelope["error"]["code"] == code
    assert message in envelope["error"]["message"]
    assert alias.method_calls == [
        call.create(alias_name="Live", target_collection="Books")
    ]


@pytest.mark.parametrize(
    "command,sdk_call",
    [
        ("get missing", call.get(alias_name="missing")),
        (
            "update missing Books",
            call.update(alias_name="missing", new_target_collection="Books"),
        ),
        ("delete missing --yes", call.delete(alias_name="missing")),
    ],
)
def test_alias_missing_binding_reports_not_found(
    mock_target, invoke_json, command, sdk_call
):
    alias = mock_target.client.alias
    alias.get.return_value = None
    alias.update.return_value = False
    alias.delete.return_value = False
    _, envelope = invoke_json(f"alias {command}", expect_exit=4)
    assert envelope["error"]["code"] == "ALIAS_NOT_FOUND"
    assert alias.method_calls == [sdk_call]


@pytest.mark.parametrize("collection", [None, "Books"])
def test_alias_list_target(mock_target, invoke_json, collection):
    client = mock_target.client
    options = f" --collection {collection}" if collection else ""
    client.alias.list_all.return_value = {
        "live": AliasReturn(alias="live", collection="Books")
    }
    _, envelope = invoke_json(f"alias list{options}")
    data = envelope["data"]
    assert data["aliases"] == [{"alias": "live", "collection": "Books"}]
    client.alias.list_all.assert_called_once_with(collection=collection)


def test_get_alias_renders_binding(mock_target, invoke_cli, invoke_json):
    mock_target.client.alias.get.return_value = AliasReturn(
        alias="live", collection="Books"
    )
    _, envelope = invoke_json("alias get live")
    assert envelope["data"] == {"alias": "live", "collection": "Books"}

    text = invoke_cli("--no-json alias get live")
    assert text.exit_code == 0 and text.stderr == ""
    assert "live" in text.stdout and "Books" in text.stdout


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


def test_alias_dry_run_invalid_name_preserves_command_error(mock_target, invoke_json):
    _, envelope = invoke_json(
        ["alias", "update", "", "Articles", "--dry-run", "--json"], expect_exit=2
    )
    assert envelope["metadata"] == {"command": "alias update", "exit_code": 2}
    assert envelope["error"]["code"] == "USAGE_ERROR"
    assert "hint" not in envelope["error"]
    mock_target.factory.assert_not_called()
