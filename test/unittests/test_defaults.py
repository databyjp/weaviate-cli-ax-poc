import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from weaviate_cli.main import main


@pytest.mark.parametrize(
    "command, sdk_method",
    [("backup create bk-2026", "create"), ("backup restore bk-2026 --yes", "restore")],
)
def test_backup_job_defaults(cli_stdout, command, sdk_method):
    client = MagicMock()
    client.get_meta.return_value = {"version": "1.26.0"}
    submit = getattr(client.backup, sdk_method)
    submit.return_value.status.value = "STARTED"

    cli_stdout(client, command)

    submit.assert_called_once()
    kwargs = submit.call_args.kwargs
    assert kwargs["backup_id"] == "bk-2026" and kwargs["backend"] == "s3"
    assert kwargs["wait_for_completion"] is False
    assert (
        kwargs["include_collections"] is None and kwargs["exclude_collections"] is None
    )
    if sdk_method == "create":
        assert kwargs["config"].CPUPercentage == 40


def test_shard_list_defaults_to_all_collections(cli_stdout):
    client = MagicMock()
    client.collections.list_all.return_value = {"Books": None, "Articles": None}
    client.collections.get.return_value.config.get_shards.return_value = []

    cli_stdout(client, "shard list")

    client.collections.list_all.assert_called_once_with()
    assert [args.args[0] for args in client.collections.get.call_args_list] == [
        "Books",
        "Articles",
    ]


@pytest.mark.parametrize(
    "options, code",
    [
        ("", "CONFIRMATION_REQUIRED"),
        ("--shards a,b", "CONFIRMATION_REQUIRED"),
        ('--shards "" --yes', "INVALID_INPUT"),
    ],
)
def test_shard_update_refuses_unconfirmed_or_empty_selection(cli_runner, options, code):
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = cli_runner.invoke(main, f"shard update --collection Books {options}")
    assert result.stderr == ""
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["code"] == code
    config.return_value.get_client.assert_not_called()


def test_confirmed_shard_update_defaults_to_ready(cli_stdout):
    client = MagicMock()
    config = client.collections.get.return_value.config
    config.get_shards.return_value = [SimpleNamespace(name="shard-0")]

    cli_stdout(client, "shard update --collection Books --yes")

    client.collections.get.assert_called_once_with("Books")
    config.update_shards.assert_called_once_with("READY", ["shard-0"])
