import json
from types import SimpleNamespace
from unittest.mock import call

import httpx
import pytest
from weaviate.aliases.alias import AliasReturn
from weaviate.exceptions import UnexpectedStatusCodeError

from weaviate_cli.errors import CLIError
from weaviate_cli.managers.alias_manager import update_alias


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
        (409, "conflict", "CONFLICT", 4),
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


def test_alias_delete_requires_confirmation_before_connecting(mock_target, invoke_json):
    _, envelope = invoke_json("alias delete live", expect_exit=2)
    assert envelope["error"]["code"] == "CONFIRMATION_REQUIRED"
    mock_target.config.get_client.assert_not_called()


def test_alias_delete_reports_missing_binding(mock_target, invoke_json):
    mock_target.client.alias.delete.return_value = False
    _, envelope = invoke_json("alias delete missing --yes", expect_exit=4)
    assert envelope["error"]["code"] == "ALIAS_NOT_FOUND"
    assert mock_target.client.alias.method_calls == [call.delete(alias_name="missing")]


def test_update_requires_existing_alias(mock_client):
    client = mock_client
    client.alias.update.return_value = False
    with pytest.raises(CLIError) as exc:
        update_alias(client, "live", "Books")
    assert (exc.value.code, exc.value.exit_code) == ("ALIAS_NOT_FOUND", 4)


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


def test_get_alias_text(mock_target, invoke_cli):
    client = mock_target.client
    client.alias.get.return_value = AliasReturn(alias="live", collection="Books")
    assert "Alias: live -> Books\n" in invoke_cli("--no-json alias get live").stdout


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


def test_alias_dry_run_invalid_name_preserves_command_error(mock_target, invoke_cli):
    result = invoke_cli(["alias", "update", "", "Articles", "--dry-run", "--json"])
    assert result.exit_code == 2
    envelope = json.loads(result.stdout)
    assert envelope["metadata"] == {"command": "alias update", "exit_code": 2}
    assert envelope["error"]["code"] == "USAGE_ERROR"
    assert "literal alias name" in envelope["error"]["message"]
    assert "hint" not in envelope["error"]
    mock_target.factory.assert_not_called()


def test_get_missing_alias(mock_target, invoke_json):
    mock_target.client.alias.get.return_value = None
    _, payload = invoke_json("alias get missing", expect_exit=4)
    assert payload["error"]["code"] == "ALIAS_NOT_FOUND"
