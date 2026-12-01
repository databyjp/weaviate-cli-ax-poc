import json
from unittest.mock import MagicMock

import pytest
from weaviate.aliases.alias import AliasReturn

from weaviate_cli.errors import CLIError
from weaviate_cli.managers.alias_manager import update_alias


def test_update_requires_existing_alias():
    client = MagicMock()
    client.alias.update.return_value = False
    with pytest.raises(CLIError) as exc:
        update_alias(client, "live", "Books")
    assert (exc.value.code, exc.value.exit_code) == ("ALIAS_NOT_FOUND", 4)


@pytest.mark.parametrize("collection", [None, "Books"])
def test_alias_list_target(cli_stdout, collection):
    client = MagicMock()
    options = f" --collection {collection}" if collection else ""
    client.alias.list_all.return_value = {
        "live": AliasReturn(alias="live", collection="Books")
    }
    data = json.loads(cli_stdout(client, f"--json alias list{options}"))["data"]
    assert data["aliases"] == [{"alias": "live", "collection": "Books"}]
    client.alias.list_all.assert_called_once_with(collection=collection)


def test_get_alias_text(cli_stdout):
    client = MagicMock()
    client.alias.get.return_value = AliasReturn(alias="live", collection="Books")
    assert "Alias: live -> Books\n" in cli_stdout(client, "--no-json alias get live")


@pytest.mark.parametrize("mode", ["--json", "--no-json"])
@pytest.mark.parametrize(
    "args,message",
    [
        (
            "alias create live Books",
            "Alias 'live' to collection 'Books' created successfully.",
        ),
        (
            "alias update live Books",
            "Alias 'live' to collection 'Books' updated successfully.",
        ),
        ("alias delete live", "Alias 'live' deleted successfully."),
    ],
)
def test_alias_mutation_output(cli_stdout, mode, args, message):
    client = MagicMock()
    client.alias.update.return_value = True
    stdout = cli_stdout(client, f"{mode} {args}")
    if args.startswith("alias create"):
        client.alias.create.assert_called_once_with(
            alias_name="live", target_collection="Books"
        )
    elif args.startswith("alias update"):
        client.alias.update.assert_called_once_with(
            alias_name="live", new_target_collection="Books"
        )
    else:
        client.alias.delete.assert_called_once_with(alias_name="live")
    if mode == "--json":
        assert json.loads(stdout)["data"] == {"status": "success", "message": message}
    else:
        assert stdout == message + "\n"
