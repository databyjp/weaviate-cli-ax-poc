"""Command admission checks. No connection or mutation is needed."""

import json
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from weaviate_cli.main import main


@pytest.mark.parametrize(
    "argv",
    [
        ["collection", "delete", "two names", "--yes"],
        ["collection", "delete-vector", "Books", "", "--yes"],
        [
            "collection",
            "delete-property-index",
            "Books",
            "two names",
            "--index-type",
            "searchable",
            "--yes",
        ],
        ["alias", "delete", "two names"],
        ["backup", "cancel", "two names"],
        ["backup", "create", "bk", "--include", ""],
        ["backup", "create", "bk", "--include-users", " , "],
        ["backup", "create", "bk", "--include-roles", ""],
        ["backup", "restore", "bk", "--yes", "--include", " , "],
        ["backup", "restore", "bk", "--yes", "--exclude", ""],
        ["backup", "restore", "bk", "--yes", "--exclude", "ns1:Articles"],
        ["export", "cancel", "two names"],
        ["export", "create", "job", "--include", ""],
        ["export", "create", "job", "--exclude", " , "],
        ["export", "create", "job", "--include", "Books,,Articles"],
        ["export", "create", "job", "--exclude", "Books, "],
        ["replication", "delete", "not-a-uuid"],
        ["role", "delete", "two names", "--yes"],
        ["tenant", "get", "valid", "not a name", "--collection", "Books"],
        ["tenant", "create", "valid", "not a name", "--collection", "Books"],
        ["tenant", "delete", "valid", "not a name", "--collection", "Books", "--yes"],
        ["tenant", "update", "a,b", "--state", "cold", "--collection", "Books"],
        ["tenant", "update", " a ", "--state", "cold", "--collection", "Books"],
        ["tenant", "update", "a", "", "--state", "cold", "--collection", "Books"],
        ["user", "create", "two names", "--include-key"],
        ["user", "delete", "two names", "--yes"],
    ],
)
def test_invalid_literal_target_rejected_before_connection(argv):
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = CliRunner(mix_stderr=False).invoke(main, argv)
    assert result.exit_code == 2, result.stdout
    assert json.loads(result.stdout)["error"]["code"] == "USAGE_ERROR"
    config.return_value.get_client.assert_not_called()


@pytest.mark.parametrize(
    "argv",
    [
        ["group", "assign-role", "group:engineering"],
        ["role", "assign", "--group", "group:engineering"],
    ],
)
def test_grant_rejects_internal_group_subject(argv):
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = CliRunner(mix_stderr=False).invoke(main, [*argv, "--role", "reader"])
    assert result.exit_code == 2
    assert "reserved" in result.stdout
    config.return_value.get_client.assert_not_called()


@pytest.mark.parametrize(
    "options,allowed,transfer",
    [
        ([], False, "MOVE"),
        (["--type", "MOVE"], False, "MOVE"),
        (["--yes"], True, "MOVE"),
        (["--type", "COPY"], True, "COPY"),
    ],
)
def test_shard_move_requires_confirmation(options, allowed, transfer):
    args = [
        "replication",
        "create",
        "--collection",
        "Books",
        "--shard",
        "s1",
        "--source-node",
        "n1",
        "--target-node",
        "n2",
        *options,
    ]
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = CliRunner(mix_stderr=False).invoke(main, args)
    client = config.return_value.get_client
    if not allowed:
        assert result.exit_code == 2
        assert json.loads(result.stdout)["error"]["code"] == "CONFIRMATION_REQUIRED"
        client.assert_not_called()
    else:
        assert result.exit_code == 0, result.stdout
        assert (
            client.return_value.cluster.replicate.call_args.kwargs[
                "replication_type"
            ].value
            == transfer
        )


@pytest.mark.parametrize(
    "options,outcome",
    [
        (["--object-ttl-time", "3600"], "reject"),
        (["--object-ttl-time", "3600", "--yes"], "apply"),
        (
            [
                "--from-json",
                '{"objectTtlConfig":{"deleteOn":"_creationTimeUnix","defaultTtl":3600}}',
            ],
            "reject",
        ),
        (["--from-file", "-", "--yes"], "apply"),
        (["--from-file", "-", "--dry-run"], "dry-run"),
        (["--object-ttl-type", "disable"], "apply"),
        (["--from-json", '{"objectTtlConfig":{"enabled":false}}'], "apply"),
    ],
)
def test_ttl_confirmation_before_mutation(options, outcome):
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client
        collection = client.return_value.collections.get.return_value
        collection.config.get.return_value.replication_config.factor = 1
        collection.config.get.return_value.multi_tenancy_config.enabled = False
        result = CliRunner(mix_stderr=False).invoke(
            main,
            ["collection", "update", "Books", *options],
            input='{"objectTtlConfig":{"deleteOn":"_creationTimeUnix","defaultTtl":3600}}',
        )
    if outcome == "dry-run":
        assert result.exit_code == 0, result.stdout
        assert json.loads(result.stdout)["data"]["dry_run"]
        collection.config.get.assert_called_once()
        collection.config.update.assert_not_called()
    elif outcome == "apply":
        assert result.exit_code == 0, result.stdout
        collection.config.update.assert_called_once()
    else:
        assert result.exit_code == 2, result.stdout
        assert json.loads(result.stdout)["error"]["code"] == "CONFIRMATION_REQUIRED"
        client.assert_not_called()


@pytest.mark.parametrize("deleted", [True, False])
def test_user_delete_reports_sdk_outcome(deleted):
    with patch("weaviate_cli.main.ConfigManager") as config:
        delete = config.return_value.get_client.return_value.users.db.delete
        delete.return_value = deleted
        result = CliRunner(mix_stderr=False).invoke(
            main, ["user", "delete", "reader", "--yes"]
        )
    delete.assert_called_once_with(user_id="reader")
    envelope = json.loads(result.stdout)
    if deleted:
        assert result.exit_code == 0 and envelope["data"]["status"] == "success"
    else:
        assert result.exit_code == 4 and envelope["error"]["code"] == "USER_NOT_FOUND"
        assert envelope["data"] is None
