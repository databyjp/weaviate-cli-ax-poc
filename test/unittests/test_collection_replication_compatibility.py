import json
from unittest.mock import patch

import pytest

from weaviate_cli.main import main


@pytest.mark.filterwarnings("ignore:Dep030:DeprecationWarning")
@pytest.mark.parametrize("version", ["1.37.9", "1.38.0", "1.41.0"])
@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("mode", ["create", "dry-run", "patch", "patch-snake", "flags"])
def test_explicit_async_replication_setting_respects_server_version(
    cli_runner, version, enabled, mode
):
    key = "async_enabled" if mode == "patch-snake" else "asyncEnabled"
    spec = {
        "description": "Other requested change",
        "replicationConfig": {key: enabled},
    }
    creating = mode in ("create", "dry-run")
    if creating:
        args = [
            "collection",
            "create",
            "--from-json",
            json.dumps({"class": "Books", **spec}),
        ]
        if mode == "dry-run":
            args.append("--dry-run")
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

    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        client.get_meta.return_value = {"version": version, "modules": {}}
        client.collections.exists.return_value = not creating
        collection = client.collections.get.return_value.config
        current = collection.get.return_value
        current.replication_config.factor = 1
        current.multi_tenancy_config.enabled = False
        result = cli_runner.invoke(main, args)

    assert result.stderr == ""
    if version != "1.37.9":
        assert result.exit_code == 2, result.stdout
        assert (
            json.loads(result.stdout)["error"]["code"]
            == "UNSUPPORTED_REPLICATION_SETTING"
        )
        client.collections.create_from_dict.assert_not_called()
        collection.update.assert_not_called()
    else:
        assert result.exit_code == 0, result.stdout
        if mode == "dry-run":
            assert json.loads(result.stdout)["data"]["cluster_checked"] is True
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
def test_validation_does_not_guess_replication_compatibility(cli_runner, action):
    spec = {"replicationConfig": {"asyncEnabled": False}}
    with patch("weaviate_cli.main.ConfigManager") as config:
        result = cli_runner.invoke(
            main,
            [
                "collection",
                action,
                "Books",
                "--from-json",
                json.dumps(spec),
                "--validate",
            ],
        )
    assert result.stderr == ""
    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout)["data"]["valid"] is True
    config.return_value.get_client.assert_not_called()


@pytest.mark.parametrize("version", ["1.37.2", "1.37.3"])
@pytest.mark.parametrize("mode", ["--json", "--no-json"])
def test_removed_async_replication_key_warning(cli_runner, version, mode):
    with patch("weaviate_cli.main.ConfigManager") as config:
        client = config.return_value.get_client.return_value
        client.get_meta.return_value = {"version": version}
        current = client.collections.get.return_value.config.get.return_value
        current.replication_config.factor = 1
        current.multi_tenancy_config.enabled = False
        with pytest.warns(DeprecationWarning, match="Dep029"):
            result = cli_runner.invoke(
                main,
                [
                    mode,
                    "collection",
                    "update",
                    "Books",
                    "--async-replication-config",
                    "max_workers=10",
                ],
            )

    assert result.exit_code == 0, result.exception
    warning = "max_workers removed from the Weaviate server schema in v1.37.3. This server will ignore these settings."
    assert result.stderr == (f"Warning: {warning}\n" if version == "1.37.3" else "")
    if mode == "--json":
        envelope = json.loads(result.stdout)
        assert envelope["data"]["updated"] is True
        if version == "1.37.3":
            assert envelope["metadata"]["warnings"] == [warning]
        else:
            assert "warnings" not in envelope["metadata"]
    else:
        assert warning not in result.stdout
