"""Local lifecycle ownership, readiness and CLI contracts, without a Docker daemon."""

import errno
import json
from subprocess import CompletedProcess
from unittest.mock import Mock, patch

import pytest
import yaml

from test.unittests.fakes import FakeDocker, container_entry
from weaviate_cli.errors import CLIError, ExitCode
from weaviate_cli.local import (
    COMPOSE_CONFIG_FILES_LABEL,
    COMPOSE_PROJECT_LABEL,
    LOCAL_PROJECT_NAME,
    MANAGED_LABEL,
    SOURCE_FILE_LABEL,
    TRANSFORMERS_IMAGE,
    VECTORIZER_LABEL,
    WEAVIATE_LATEST_IMAGE,
    WEAVIATE_PINNED_IMAGE,
    WEAVIATE_PINNED_VERSION,
    LocalManager,
    redact_env,
    render_default_compose_yaml,
    render_template_compose_yaml,
)
from weaviate_cli.local.docker_client import _default_command_runner
from weaviate_cli.local.lifecycle import _default_port_in_use
from weaviate_cli.subprocess_runner import CommandResult


@pytest.fixture(autouse=True)
def isolate_docker_context(monkeypatch):
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.delenv("DOCKER_HOST", raising=False)


def make_local_manager(docker, **options):
    options.setdefault("port_checker", lambda _: False)
    options.setdefault("http_ready_checker", lambda _: 200)
    options.setdefault(
        "mcp_probe", lambda url, _: {"endpoint": f"{url}/v1/mcp", "available": True}
    )
    options.setdefault("sleep_fn", lambda _: None)
    return LocalManager(runner=docker, **options)


def after_compose_up(docker, *containers):
    def publish(command):
        if "up" in command:
            docker.containers = list(containers)

    docker.on_call = publish


def test_port_with_no_listener_is_not_a_preflight_conflict():
    with patch("weaviate_cli.local.lifecycle.socket.socket") as socket:
        probe = socket.return_value.__enter__.return_value
        probe.connect_ex.return_value = errno.ECONNREFUSED
        probe.bind.side_effect = OSError(errno.EADDRINUSE, "Address already in use")
        assert not _default_port_in_use(8080)
        probe.bind.assert_not_called()


def storage(name):
    return {
        "Id": "e" * 64,
        "Name": name,
        "Labels": {COMPOSE_PROJECT_LABEL: LOCAL_PROJECT_NAME, MANAGED_LABEL: "true"},
    }


@pytest.mark.parametrize(
    "operation,source",
    [
        ("start", "active-context"),
        ("start", "DOCKER_CONTEXT"),
        ("start", "DOCKER_HOST"),
        ("stop", "active-context"),
        ("destroy", "active-context"),
    ],
)
def test_local_mutations_refuse_remote_daemon(monkeypatch, source, operation):
    docker = FakeDocker(remote_host="ssh://fixture.test")
    if source == "DOCKER_HOST":
        monkeypatch.setenv(source, docker.remote_host)
    elif source == "DOCKER_CONTEXT":
        monkeypatch.setenv("DOCKER_HOST", "unix:///fixture/docker.sock")
        monkeypatch.setenv(source, "remote")
    with pytest.raises(CLIError) as error:
        getattr(make_local_manager(docker), operation)()
    assert error.value.code == "NONLOCAL_DOCKER_ENDPOINT"
    if source == "DOCKER_HOST":
        assert not docker.calls
    else:
        [(args, _)] = docker.calls
        assert "inspect" in args and (source != "DOCKER_CONTEXT" or "remote" in args)


def test_pinned_runner_overrides_ambient_docker_context(monkeypatch):
    host = "unix:///selected.sock"
    monkeypatch.setenv("DOCKER_CONTEXT", "other")
    monkeypatch.setenv("DOCKER_HOST", "ssh://other")
    with patch("subprocess.run", return_value=CompletedProcess([], 0, "ok", "")) as run:
        _default_command_runner(["docker", "--host", host, "compose", "version"])
    env = run.call_args.kwargs["env"]
    assert env["DOCKER_HOST"] == host and "DOCKER_CONTEXT" not in env


@pytest.mark.parametrize("mode", ["template", "transformers", "none"])
def test_compose_model(mode):
    text = (
        render_template_compose_yaml()
        if mode == "template"
        else render_default_compose_yaml(vectorizer=mode)
    )
    model = yaml.safe_load(text)
    services = model["services"]
    db = services["weaviate"]
    assert db["image"] == (
        WEAVIATE_PINNED_IMAGE if mode == "template" else WEAVIATE_LATEST_IMAGE
    )
    env = db["environment"]
    for key in (
        "MCP_SERVER_ENABLED",
        "MCP_SERVER_WRITE_ACCESS_ENABLED",
        "ENABLE_API_BASED_MODULES",
    ):
        assert env[key] == "true"
    assert "DEFAULT_VECTORIZER_MODULE" not in env
    if mode == "none":
        assert set(services) == {"weaviate"} and not db.get("depends_on")
    else:
        assert set(services) == {"weaviate", "vectorizer"}
        assert services["vectorizer"]["image"] == TRANSFORMERS_IMAGE
        assert db["depends_on"] == ["vectorizer"]
    if mode == "template":
        assert env["AUTOSCHEMA_ENABLED"] == "false"
        assert "docs.weaviate.io/weaviate/release-notes" in text
    else:
        for service in services.values():
            assert service["labels"][VECTORIZER_LABEL] == mode
            assert service["labels"][MANAGED_LABEL] == "true"
        for resource in (
            model["networks"]["default"],
            model["volumes"]["weaviate_data"],
        ):
            assert resource["labels"][MANAGED_LABEL] == "true"


def test_template_keeps_commented_examples():
    text = render_template_compose_yaml()
    for key, value in {
        "RUNTIME_OVERRIDES_ENABLED": "true",
        "ASYNC_INDEXING": "true",
        "DEFAULT_QUANTIZATION": "rq-8",
        "LIMIT_RESOURCES": "true",
        "OBJECTS_TTL_DELETE_SCHEDULE": "@every 1h",
        "AUTHENTICATION_APIKEY_ENABLED": "true",
        "AUTHENTICATION_DB_USERS_ENABLED": "true",
        "AUTHORIZATION_RBAC_ENABLED": "true",
        "AUTHORIZATION_RBAC_ROOT_USERS": "admin",
    }.items():
        assert f'# {key}: "{value}"' in text


@pytest.mark.parametrize(
    "mode,refresh", [("transformers", False), ("none", False), ("none", True)]
)
def test_start_default_pulls_images_and_waits(mode, refresh):
    db = container_entry(vectorizer=mode)
    docker = FakeDocker(
        cached_images={WEAVIATE_LATEST_IMAGE}, containers=[db] if refresh else []
    )
    entries = [db]
    if mode == "transformers":
        entries.append(
            container_entry(
                "sidecar",
                service="vectorizer",
                image=TRANSFORMERS_IMAGE,
                http_port=None,
                grpc_port=None,
            )
        )
    after_compose_up(docker, *entries)
    progress = []
    ready = iter([None, 503, 200, 200])
    result = make_local_manager(
        docker,
        http_ready_checker=lambda _: next(ready),
        progress_callback=progress.append,
    ).start(vectorizer=mode, pull=refresh)
    assert result["action"] == ("updated" if refresh else "created")
    assert (
        result["state"] == "running"
        and result["mode"] == "default"
        and result["vectorizer"] == mode
    )
    assert (
        result["url"] == "http://127.0.0.1:8080"
        and result["grpc_url"] == "127.0.0.1:50051"
    )
    assert (
        result["ready"]
        and result["mcp"]["available"]
        and len(result["services"]) == len(entries)
    )
    pulled = [cmd[-1] for cmd, _ in docker.calls if "pull" in cmd]
    assert pulled == (
        [WEAVIATE_LATEST_IMAGE]
        if refresh
        else [TRANSFORMERS_IMAGE]
        if mode == "transformers"
        else []
    )
    assert all(
        any(img in msg and "Pulling" in msg for msg in progress) for img in pulled
    )
    if refresh:
        assert all("image" not in cmd for cmd, _ in docker.calls)
    assert docker.last_compose_stdin == render_default_compose_yaml(vectorizer=mode)


@pytest.mark.parametrize(
    "running,sidecar", [(True, False), (False, False), (False, True)]
)
def test_existing_default_only_starts_stopped_containers(running, sidecar):
    target = container_entry(
        "target", running=running, service="vectorizer" if sidecar else "weaviate"
    )
    docker = FakeDocker(containers=[target, container_entry()] if sidecar else [target])
    result = make_local_manager(docker, port_checker=lambda _: True).start()
    assert result["state"] == "running"
    assert result["action"] == ("already_running" if running else "started")
    assert [cmd for cmd, _ in docker.calls if "start" in cmd] == (
        []
        if running
        else [["docker", "--host", docker.remote_host, "start", target["Id"]]]
    )


@pytest.mark.parametrize("reason", ["vectorizer", "mode", "compose-file"])
def test_config_mismatch_never_mutates(reason, tmp_path):
    path = tmp_path / "new.yml"
    path.write_text("services: {}\n")
    db = (
        container_entry(mode="compose", compose_file=str(tmp_path / "old.yml"))
        if reason == "compose-file"
        else container_entry()
    )
    docker = FakeDocker(containers=[db])
    with pytest.raises(CLIError) as exc:
        manager = make_local_manager(docker)
        if reason == "vectorizer":
            manager.start(vectorizer="none")
        else:
            manager.start(compose_file=str(path))
    assert (
        exc.value.code == "LOCAL_CONFIG_MISMATCH"
        and exc.value.exit_code == ExitCode.NOT_FOUND
    )
    assert "destroy" not in (exc.value.hint or "")
    if reason == "vectorizer":
        assert "--vectorizer transformers" in (exc.value.hint or "")
    assert not docker.mutations


@pytest.fixture
def custom_stack(tmp_path):
    path = tmp_path / "custom$stack.yml"
    path.write_text("services: {}\n")
    model = {
        "services": {"weaviate": {}, "vectorizer": {}},
        "networks": {"default": {}, "shared": {"external": True}},
        "volumes": {"data": {}, "shared": {"external": True}},
    }
    return path, FakeDocker(compose_config_output=json.dumps(model))


def test_custom_compose_overlay_labels_only_owned_resources(custom_stack):
    path, docker = custom_stack
    make_local_manager(docker).start(compose_file=str(path), pull=True)
    assert docker.mutations == [
        [
            "compose",
            "-p",
            LOCAL_PROJECT_NAME,
            "-f",
            str(path.resolve()),
            "-f",
            "-",
            "up",
            "-d",
            "--pull",
            "always",
        ]
    ]
    overlay = json.loads(docker.last_compose_stdin)
    assert set(overlay["services"]) == {"weaviate", "vectorizer"}
    for service in overlay["services"].values():
        assert service["labels"][SOURCE_FILE_LABEL] == str(path.resolve()).replace(
            "$", "$$"
        )
        assert service["labels"][MANAGED_LABEL] == "true"
    assert overlay["networks"] == {"default": {"labels": {MANAGED_LABEL: "true"}}}
    assert overlay["volumes"] == {"data": {"labels": {MANAGED_LABEL: "true"}}}


@pytest.mark.parametrize("http_port,grpc_port", [(8099, 50099), (None, None)])
def test_custom_compose_discovers_published_ports(custom_stack, http_port, grpc_port):
    path, docker = custom_stack
    db = container_entry(
        mode="compose",
        compose_file=str(path.resolve()),
        http_port=http_port,
        grpc_port=grpc_port,
    )
    db["Config"]["Labels"][COMPOSE_CONFIG_FILES_LABEL] = f"{path},-"
    after_compose_up(docker, db)
    probe = Mock(return_value=200)
    result = make_local_manager(docker, http_ready_checker=probe).start(
        compose_file=str(path)
    )
    assert result["mode"] == "compose" and result["compose_file"] == str(path.resolve())
    assert result["state"] == "running" and result["action"] == "created"
    if http_port:
        assert (
            result["url"] == "http://127.0.0.1:8099"
            and result["grpc_url"] == "127.0.0.1:50099"
        )
        probe.assert_called_with("http://127.0.0.1:8099/v1/.well-known/ready")
    else:
        assert result["url"] is None and not result["ready"]
        probe.assert_not_called()


@pytest.mark.parametrize("operation", ["start", "status", "destroy"])
def test_external_container_is_never_touched(operation):
    docker = FakeDocker(published_ports={8080: "sandpit-db\tsandpit"})
    manager = make_local_manager(docker)
    if operation == "start":
        with pytest.raises(CLIError) as exc:
            manager.start()
        assert (
            exc.value.code == "PORT_IN_USE"
            and exc.value.exit_code == ExitCode.CONNECTIVITY
        )
        assert "sandpit-db" in exc.value.message and "local template" in (
            exc.value.hint or ""
        )
    else:
        result = getattr(manager, operation)()
        assert any("sandpit-db" in msg for msg in result["warnings"])
        if operation == "status":
            assert result["state"] == "not_created" and result["services"] == []
        else:
            assert result["already_absent"] and not result["destroyed"]
    assert not docker.mutations


@pytest.mark.parametrize("missing", ["docker", "compose"])
def test_missing_docker_dependency(missing):
    runner = (
        Mock(side_effect=FileNotFoundError("docker"))
        if missing == "docker"
        else FakeDocker(
            failures={("compose", "version"): CommandResult(1, "", "missing")}
        )
    )
    with pytest.raises(CLIError) as err:
        make_local_manager(runner).start()
    assert err.value.code == (
        "DOCKER_UNAVAILABLE" if missing == "docker" else "DOCKER_COMPOSE_UNAVAILABLE"
    )
    assert err.value.exit_code == ExitCode.CONNECTIVITY


@pytest.mark.parametrize(
    "timing,code",
    [
        ("during-probe", "LOCAL_STARTUP_FAILED"),
        ("before-first-inspect", "LOCAL_STARTUP_FAILED"),
        ("timeout", "LOCAL_STARTUP_TIMEOUT"),
    ],
)
def test_local_start_reports_readiness_failure_with_logs(timing, code):
    docker = FakeDocker(logs={"db": "startup diagnostics"})
    exited = container_entry(
        running=False, http_port=None, grpc_port=None, vectorizer="none"
    )
    after_compose_up(
        docker,
        exited
        if timing == "before-first-inspect"
        else container_entry(vectorizer="none"),
    )

    def unavailable(_url):
        if timing == "during-probe":
            docker.containers = [exited]
        return None

    with pytest.raises(CLIError) as error:
        make_local_manager(
            docker, http_ready_checker=unavailable, ready_timeout=0
        ).start(vectorizer="none")
    assert error.value.code == code and error.value.exit_code == ExitCode.CONNECTIVITY
    assert error.value.details == {"logs": {"weaviate": "startup diagnostics"}}


def test_ready_probe_permission_denied():
    docker = FakeDocker(containers=[container_entry()])
    manager = make_local_manager(
        docker, http_ready_checker=Mock(side_effect=PermissionError("denied"))
    )
    status = manager.status()
    assert status["state"] == "running" and not status["ready"]
    assert any("Operation not permitted" in msg for msg in status["warnings"])
    with pytest.raises(CLIError) as error:
        manager.start(pull=True)
    assert (
        error.value.code == "LOCAL_READY_PROBE_BLOCKED"
        and error.value.exit_code == ExitCode.CONNECTIVITY
    )
    assert "sandbox" in (error.value.hint or "")


@pytest.mark.parametrize("state", ["missing", "stopped", "running"])
def test_stop_only_owned_running_containers(state):
    db = container_entry(running=state == "running")
    docker = FakeDocker(containers=[] if state == "missing" else [db])
    manager = make_local_manager(docker)
    if state == "missing":
        with pytest.raises(CLIError) as error:
            manager.stop()
        assert error.value.code == "LOCAL_NOT_FOUND"
    else:
        result = manager.stop()
        assert result["action"] == (
            "already_stopped" if state == "stopped" else "stopped"
        )
        assert result["stopped_services"] == (
            [] if state == "stopped" else ["weaviate"]
        )
    assert docker.mutations == ([["stop", db["Id"]]] if state == "running" else [])


def test_nested_stop_does_not_redirect_inflight_stop(monkeypatch):
    first = FakeDocker(
        containers=[container_entry("first")], remote_host="unix:///first.sock"
    )
    second = FakeDocker(
        containers=[container_entry("second")], remote_host="unix:///second.sock"
    )
    stops = []

    def runner(args, stdin_text):
        _, flag, host, *cmd = args
        assert flag == "--host"
        docker = {first.remote_host: first, second.remote_host: second}[host]
        if docker is first and cmd[0] == "inspect":
            monkeypatch.setenv("DOCKER_HOST", second.remote_host)
            manager.stop()
        if cmd[0] == "stop":
            stops.append((host, cmd))
        return docker(args, stdin_text)

    monkeypatch.setenv("DOCKER_HOST", first.remote_host)
    manager = make_local_manager(runner)
    manager.stop()
    assert stops == [
        (d.remote_host, ["stop", d.containers[0]["Id"]]) for d in (second, first)
    ]


def test_logs_target_requested_service():
    manager = make_local_manager(
        FakeDocker(containers=[container_entry()], logs={"db": "ready"})
    )
    assert manager.logs(tail=50)["logs"] == "ready"
    with pytest.raises(CLIError) as error:
        manager.logs(service="missing")
    assert (
        error.value.code == "LOCAL_SERVICE_NOT_FOUND"
        and error.value.exit_code == ExitCode.NOT_FOUND
    )


def test_destroy_uses_inspected_ids_and_volume_names():
    db, net, vol = container_entry(), storage("default"), storage("data")
    docker = FakeDocker(containers=[db], networks=[net], volumes=[vol])
    result = make_local_manager(docker).destroy()
    assert result["destroyed"] and result["removed_containers"] == ["db"]
    assert result["removed_networks"] == ["default"] and result["removed_volumes"] == [
        "data"
    ]
    assert docker.mutations == [
        ["rm", "-f", db["Id"]],
        ["network", "rm", "--", net["Id"]],
        ["volume", "rm", "--", "data"],
    ]


@pytest.mark.parametrize(
    "failure", [("network", "ls"), ("volume", "ls"), ("network", "rm")]
)
def test_destroy_reports_discovery_and_cleanup_failures(failure):
    docker = FakeDocker(
        networks=[storage("net")],
        failures={failure: CommandResult(1, "", "docker refused")},
    )
    with pytest.raises(CLIError) as error:
        make_local_manager(docker).destroy()
    assert (
        error.value.code == "DOCKER_ERROR" and error.value.exit_code == ExitCode.RUNTIME
    )
    assert failure[0] in error.value.message and "docker refused" in error.value.message


@pytest.mark.parametrize(
    "action,kind",
    [(a, k) for a in ("start", "destroy") for k in ("container", "network", "volume")]
    + [("stop", "container")],
)
def test_unmarked_project_resource_blocks_all_mutation(action, kind, custom_stack):
    path, docker = custom_stack
    docker.containers = [container_entry("one"), container_entry("two")]
    docker.networks = [storage("net")]
    docker.volumes = [storage("data")]
    del {
        "container": docker.containers[1]["Config"],
        "network": docker.networks[0],
        "volume": docker.volumes[0],
    }[kind]["Labels"][MANAGED_LABEL]
    with pytest.raises(CLIError) as error:
        manager = make_local_manager(docker)
        if action == "start":
            manager.start(compose_file=str(path))
        else:
            getattr(manager, action)()
    assert (
        error.value.code == "LOCAL_OWNERSHIP_UNVERIFIED"
        and error.value.exit_code == ExitCode.NOT_FOUND
    )
    assert kind in error.value.message and not docker.mutations


def test_template_is_file_ready_unless_json_explicit(invoke_cli, invoke_json):
    with patch("weaviate_cli.commands.local.LocalManager") as manager:
        raw = invoke_cli("local template")
        assert (
            raw.exit_code == 0
            and raw.stderr == ""
            and raw.stdout == render_template_compose_yaml()
        )
        _, envelope = invoke_json("local template --json")
        assert envelope["data"] == {
            "pinned_version": WEAVIATE_PINNED_VERSION,
            "template": raw.stdout,
        }
        manager.assert_not_called()


def test_local_start_conflicting_options(invoke_json, tmp_path):
    path = tmp_path / "compose.yml"
    path.write_text("services: {}\n")
    _, envelope = invoke_json(
        ["local", "start", "--compose-file", str(path), "--vectorizer", "none"],
        expect_exit=2,
    )
    assert envelope["error"]["code"] == "CONFLICTING_OPTIONS"


def test_destroy_confirmation(invoke_cli, invoke_json):
    with patch("weaviate_cli.commands.local.LocalManager") as manager:
        _, blocked = invoke_json("local destroy", expect_exit=2)
        assert blocked["error"]["code"] == "CONFIRMATION_REQUIRED"
        manager.assert_not_called()
        manager.return_value.destroy.return_value = {"destroyed": True, "warnings": []}
        _, allowed = invoke_json("local destroy --yes")
        assert (
            allowed["data"]["destroyed"]
            and allowed["metadata"]["command"] == "local destroy"
        )
        text = invoke_cli("--no-json local destroy --yes")
        assert text.exit_code == 0 and "Destroyed" in text.stdout


def test_redact_env_masks_secrets_but_preserves_toggles_and_users():
    public = {
        k: "true"
        for k in (
            "AUTHENTICATION_APIKEY_ENABLED",
            "AUTHENTICATION_DB_USERS_ENABLED",
            "AUTHORIZATION_RBAC_ENABLED",
        )
    }
    public.update(AUTHENTICATION_APIKEY_USERS="admin", CLUSTER_HOSTNAME="node1")
    secrets = dict.fromkeys(
        (
            "AUTHENTICATION_APIKEY_ALLOWED_KEYS",
            "OPENAI_APIKEY",
            "AWS_SECRET_ACCESS_KEY",
            "AZURE_STORAGE_CONNECTION_STRING",
            "CUSTOM_ENDPOINT",
            "CUSTOM_AUTH_TOKEN",
            "DB_PASSWORD",
        ),
        "sentinel",
    )
    assert redact_env({**public, **secrets}) == {
        **public,
        **dict.fromkeys(secrets, "***REDACTED***"),
    }


def test_local_status_extracts_config_summary_and_optional_redacted_env():
    env = [
        "AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED=false",
        "AUTHENTICATION_APIKEY_ENABLED=true",
        "AUTHENTICATION_APIKEY_ALLOWED_KEYS=top-secret",
        "AUTHENTICATION_APIKEY_USERS=admin",
        "AUTHENTICATION_DB_USERS_ENABLED=true",
        "AUTHORIZATION_RBAC_ENABLED=true",
        "MCP_SERVER_ENABLED=true",
        "MCP_SERVER_WRITE_ACCESS_ENABLED=false",
        "ENABLE_API_BASED_MODULES=true",
        "ENABLE_MODULES=text2vec-transformers,reranker-transformers",
        "DEFAULT_VECTORIZER_MODULE=text2vec-transformers",
    ]
    manager = make_local_manager(FakeDocker(containers=[container_entry(env=env)]))
    result = manager.status()
    assert result["config"] == {
        "anonymous_access": False,
        "apikey_auth": True,
        "db_users": True,
        "rbac": True,
        "mcp_enabled": True,
        "mcp_write_access": False,
        "api_based_modules": True,
        "default_vectorizer": "text2vec-transformers",
        "enable_modules": ["text2vec-transformers", "reranker-transformers"],
    }
    assert "env" not in result["services"][0]
    service = manager.status(show_env=True)["services"][0]
    assert service["container"] == "db" and service["ports"]["8080/tcp"] == 8080
    assert (
        service["env"]["AUTHENTICATION_DB_USERS_ENABLED"]
        == service["env"]["AUTHENTICATION_APIKEY_ENABLED"]
        == "true"
    )
    assert service["env"]["AUTHENTICATION_APIKEY_ALLOWED_KEYS"] == "***REDACTED***"


def test_local_cli_status_and_logs_json_and_text(invoke_cli, invoke_json):
    docker = FakeDocker(
        containers=[
            container_entry(env=["AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED=true"])
        ],
        logs={"db": "line1\nline2"},
    )
    with patch(
        "weaviate_cli.commands.local.LocalManager",
        return_value=make_local_manager(docker),
    ):
        _, status = invoke_json("local status --show-env")
        assert (
            status["data"]["url"] == "http://127.0.0.1:8080"
            and status["data"]["config"]["db_users"] is False
        )
        text = invoke_cli("--no-json local status --show-env")
        assert text.exit_code == 0
        for token in (
            "running",
            "anonymous=true",
            "api_key=false",
            "db_users=false",
            "rbac=false",
            "AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED=true",
            "available",
        ):
            assert token in text.stdout
        _, logs = invoke_json("local logs --tail 50")
        assert logs["data"]["logs"] == "line1\nline2" and logs["data"]["tail"] == 50
        text = invoke_cli("--no-json local logs --tail 50")
        assert text.exit_code == 0 and "line1\nline2" in text.stdout


def test_local_cli_start_pull_and_status_omits_unset_default_vectorizer(invoke_cli):
    with patch("weaviate_cli.commands.local.LocalManager") as manager:
        manager.return_value.start.return_value = {
            "config": {"enable_modules": ["text2vec-transformers"]}
        }
        text = invoke_cli("--no-json local start --pull")
        manager.return_value.start.assert_called_once_with(
            vectorizer="transformers", compose_file=None, pull=True
        )
    assert text.exit_code == 0 and "modules=text2vec-transformers" in text.stdout
    assert "default_vectorizer=" not in text.stdout
