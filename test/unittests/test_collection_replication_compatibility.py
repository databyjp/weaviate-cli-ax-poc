import json
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from cli import main


@pytest.mark.parametrize("version", ["1.37.9", "1.38.0", "1.41.0"])
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize(
    "mode", ["create", "check-cluster", "patch", "patch-snake", "flags"]
)
def test_explicit_async_replication_setting_respects_server_version(
    version, enabled, mode
):
    key = "async_enabled" if mode == "patch-snake" else "asyncEnabled"
    spec = {
        "description": "Other requested change",
        "replicationConfig": {key: enabled},
    }
    creating = mode in ("create", "check-cluster")
    if creating:
        args = [
            "collection",
            "create",
            "--from-json",
            json.dumps({"class": "Books", **spec}),
        ]
        if mode == "check-cluster":
            args += ["--dry-run", "--check-cluster"]
    elif mode == "flags":
        args = [
            "collection",
            "update",
            "Books",
            "--description",
            spec["description"],
            "--async-enabled",
            str(enabled),
        ]
    else:
        args = ["collection", "update", "Books", "--from-json", json.dumps(spec)]

    with patch("cli.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        client.get_meta.return_value = {"version": version, "modules": {}}
        client.collections.exists.return_value = not creating
        collection = client.collections.get.return_value.config
        current = collection.get.return_value
        current.replication_config.factor = 1
        current.multi_tenancy_config.enabled = False
        result = CliRunner().invoke(main, args)

    if version != "1.37.9":
        assert result.exit_code == 2, result.output
        assert (
            json.loads(result.output)["error"]["code"]
            == "UNSUPPORTED_REPLICATION_SETTING"
        )
        client.collections.create_from_dict.assert_not_called()
        collection.update.assert_not_called()
    else:
        assert result.exit_code == 0, result.output
        if mode == "check-cluster":
            assert json.loads(result.output)["data"]["cluster_checked"] is True
            client.collections.create_from_dict.assert_not_called()
        elif mode == "create":
            client.collections.create_from_dict.assert_called_once_with(
                {"class": "Books", **spec}
            )
        else:
            sent = collection.update.call_args.kwargs
            assert sent["description"] == spec["description"]
            assert sent["replication_config"].asyncEnabled is enabled


@pytest.mark.parametrize("action", ["create", "update"])
def test_offline_dry_run_does_not_guess_replication_compatibility(action):
    spec = {"replicationConfig": {"asyncEnabled": False}}
    with patch("cli.ConfigManager") as config:
        result = CliRunner().invoke(
            main,
            [
                "collection",
                action,
                "Books",
                "--from-json",
                json.dumps(spec),
                "--dry-run",
            ],
        )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["data"]["valid"] is True
    config.return_value.get_client.assert_not_called()
