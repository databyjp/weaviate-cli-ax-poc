import json

from weaviate_cli.local import LOCAL_PROJECT_NAME, LocalManager
from weaviate_cli.local.inspect import _public_service_view, parse_container_summary
from weaviate_cli.subprocess_runner import CommandResult


def test_inspection_extracts_ports_and_redacts_unrecognized_environment():
    container = parse_container_summary(
        {
            "Id": "a" * 64,
            "Name": "/db",
            "Config": {
                "Image": "db",
                "Env": ["AUTHENTICATION_APIKEY_ALLOWED_KEYS=private"],
            },
            "NetworkSettings": {"Ports": {"8080/tcp": [{"HostPort": "8001"}]}},
        }
    )
    assert container.name == "db" and container.ports == {"8080/tcp": 8001}
    assert _public_service_view(container, show_env=True)["env"] == {
        "AUTHENTICATION_APIKEY_ALLOWED_KEYS": "***REDACTED***"
    }


def test_nested_stop_does_not_redirect_inflight_stop(monkeypatch):
    first, second = "unix:///first.sock", "unix:///second.sock"
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setenv("DOCKER_HOST", first)
    stops = []

    def runner(args, stdin_text):
        _, flag, host, command, *arguments = args
        assert flag == "--host"
        container_id = ("a" if host == first else "b") * 64
        stdout = ""
        if command == "ps":
            stdout = container_id
        elif command == "inspect":
            assert arguments == [container_id]
            if host == first:
                monkeypatch.setenv("DOCKER_HOST", second)
                manager.stop()
            stdout = json.dumps(
                [
                    {
                        "Id": container_id,
                        "State": {"Running": True},
                        "Config": {
                            "Labels": {
                                "com.docker.compose.project": LOCAL_PROJECT_NAME,
                                "weaviate-cli.managed": "true",
                            }
                        },
                    }
                ]
            )
        elif command == "stop":
            stops.append((host, arguments))
        else:
            assert command == "info"
        return CommandResult(0, stdout, "")

    manager = LocalManager(runner=runner)
    manager.stop()
    assert stops == [(second, ["b" * 64]), (first, ["a" * 64])]
