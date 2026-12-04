from __future__ import annotations

from typing import Literal

LOCAL_PROJECT_NAME = "weaviate-cli-local"

WEAVIATE_LATEST_IMAGE = "cr.weaviate.io/semitechnologies/weaviate:latest"
WEAVIATE_PINNED_VERSION = "1.41.0"
WEAVIATE_PINNED_IMAGE = (
    f"cr.weaviate.io/semitechnologies/weaviate:{WEAVIATE_PINNED_VERSION}"
)
TRANSFORMERS_IMAGE = (
    "cr.weaviate.io/semitechnologies/transformers-inference:"
    "snowflake-snowflake-arctic-embed-m-v1.5-onnx"
)

DEFAULT_HTTP_PORT = 8080
DEFAULT_GRPC_PORT = 50051
DEFAULT_READY_TIMEOUT_SECONDS = 120.0
DEFAULT_POLL_INTERVAL_SECONDS = 1.0

COMPOSE_PROJECT_LABEL = "com.docker.compose.project"
COMPOSE_SERVICE_LABEL = "com.docker.compose.service"
COMPOSE_CONFIG_FILES_LABEL = "com.docker.compose.project.config_files"
MANAGED_LABEL = "weaviate-cli.managed"
SOURCE_FILE_LABEL = "weaviate-cli.compose-file"
MODE_LABEL = "weaviate-cli.mode"
VECTORIZER_LABEL = "weaviate-cli.vectorizer"

VectorizerMode = Literal["transformers", "none"]


def render_template_compose_yaml() -> str:
    """Return the starter docker-compose.yml printed by `weaviatectl local template`."""
    return (
        "# Starter Docker Compose configuration for local Weaviate.\n"
        "# Start with: weaviatectl local start --compose-file docker-compose.yml\n"
        "services:\n"
        "  weaviate:\n"
        f"    # Pinned to {WEAVIATE_PINNED_VERSION} for reproducibility (`weaviatectl local start` without `--compose-file` uses :latest;\n"
        "    # check https://docs.weaviate.io/weaviate/release-notes#weaviate-database-and-client-releases for newer releases)\n"
        f"    image: {WEAVIATE_PINNED_IMAGE}\n"
        "    ports:\n"
        f'      - "127.0.0.1:{DEFAULT_HTTP_PORT}:8080"\n'
        f'      - "127.0.0.1:{DEFAULT_GRPC_PORT}:50051"\n'
        "    volumes:\n"
        "      - weaviate_data:/var/lib/weaviate\n"
        "    restart: on-failure:0\n"
        "    depends_on:\n"
        "      - vectorizer\n"
        "    environment:\n"
        '      QUERY_DEFAULTS_LIMIT: "25"\n'
        '      PERSISTENCE_DATA_PATH: "/var/lib/weaviate"\n'
        '      CLUSTER_HOSTNAME: "node1"\n'
        '      AUTOSCHEMA_ENABLED: "false"\n'
        '      ENABLE_API_BASED_MODULES: "true"\n'
        '      MCP_SERVER_ENABLED: "true"\n'
        "      # Opt in to MCP object writes only if needed: change this to true and\n"
        "      # recreate the Weaviate container with the updated Compose file.\n"
        '      MCP_SERVER_WRITE_ACCESS_ENABLED: "false"\n'
        "\n"
        "      # To run without a vectorizer, remove the two settings below, the weaviate\n"
        "      # service's depends_on block, and the vectorizer service. Weaviate 1.40+ ignores\n"
        "      # DEFAULT_VECTORIZER_MODULE; configure vectorConfig per collection.\n"
        "      # See `weaviatectl guide collection` for the same named vector in REST JSON and Python.\n"
        '      ENABLE_MODULES: "text2vec-transformers"\n'
        '      TRANSFORMERS_INFERENCE_API: "http://vectorizer:8080"\n'
        "\n"
        "      # Indexing, quantization, memory & Object TTL (optional):\n"
        '      # ASYNC_INDEXING: "true"\n'
        '      # DEFAULT_QUANTIZATION: "rq-8"  # or "rq-4" (1.40+, HNSW only); bare self-hosted Weaviate defaults to "none"\n'
        '      # LIMIT_RESOURCES: "true"       # soft Go memory limit (can override GOMEMLIMIT)\n'
        '      # OBJECTS_TTL_DELETE_SCHEDULE: "@every 1h"\n'
        "\n"
        "      # Anonymous REST/gRPC access is for isolated local development only. MCP\n"
        "      # write access is separate; turning it off does not restrict REST/gRPC.\n"
        "      # For non-isolated deployments, disable anonymous access, enable auth/RBAC,\n"
        "      # and use TLS for both REST and gRPC before sending credentials.\n"
        '      AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED: "true"\n'
        '      # To enable API key auth, DB users, and RBAC, set AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED: "false"\n'
        "      # and uncomment the lines below:\n"
        '      # AUTHENTICATION_APIKEY_ENABLED: "true"\n'
        '      # AUTHENTICATION_APIKEY_ALLOWED_KEYS: "local-admin-key"\n'
        '      # AUTHENTICATION_APIKEY_USERS: "admin"\n'
        '      # AUTHENTICATION_DB_USERS_ENABLED: "true"\n'
        '      # AUTHORIZATION_RBAC_ENABLED: "true"\n'
        '      # AUTHORIZATION_RBAC_ROOT_USERS: "admin"\n'
        "\n"
        "      # Dynamic runtime configuration overrides (optional, Weaviate v1.30+):\n"
        '      # RUNTIME_OVERRIDES_ENABLED: "true"\n'
        '      # RUNTIME_OVERRIDES_PATH: "/etc/weaviate/runtime-overrides.yaml"\n'
        '      # RUNTIME_OVERRIDES_LOAD_INTERVAL: "30s"\n'
        "\n"
        "  vectorizer:\n"
        "    # This model can encode both documents and queries for a fresh collection.\n"
        "    # For existing vectors, match the corpus encoder model/revision and its expected\n"
        "    # query preprocessing (including any prefix). Matching dimensions and readiness\n"
        "    # do not prove compatibility: test ranking with known queries and documents.\n"
        f"    image: {TRANSFORMERS_IMAGE}\n"
        "    environment:\n"
        '      ENABLE_CUDA: "0"\n'
        "\n"
        "volumes:\n"
        "  weaviate_data:\n"
    )


def render_default_compose_yaml(*, vectorizer: VectorizerMode = "transformers") -> str:
    """Return the in-memory Compose YAML used by `weaviatectl local start` easy mode."""
    lines: list[str] = [
        "services:",
        "  weaviate:",
        f"    image: {WEAVIATE_LATEST_IMAGE}",
        "    ports:",
        f'      - "127.0.0.1:{DEFAULT_HTTP_PORT}:8080"',
        f'      - "127.0.0.1:{DEFAULT_GRPC_PORT}:50051"',
        "    volumes:",
        "      - weaviate_data:/var/lib/weaviate",
        "    restart: on-failure:0",
    ]
    if vectorizer == "transformers":
        lines.extend(
            [
                "    depends_on:",
                "      - vectorizer",
            ]
        )
    lines.extend(
        [
            "    labels:",
            f'      {MANAGED_LABEL}: "true"',
            f'      {MODE_LABEL}: "default"',
            f'      {VECTORIZER_LABEL}: "{vectorizer}"',
            "    environment:",
            '      QUERY_DEFAULTS_LIMIT: "25"',
            '      PERSISTENCE_DATA_PATH: "/var/lib/weaviate"',
            '      CLUSTER_HOSTNAME: "node1"',
            '      ENABLE_API_BASED_MODULES: "true"',
            '      MCP_SERVER_ENABLED: "true"',
            '      MCP_SERVER_WRITE_ACCESS_ENABLED: "true"',
            '      AUTHENTICATION_ANONYMOUS_ACCESS_ENABLED: "true"',
        ]
    )
    if vectorizer == "transformers":
        lines.extend(
            [
                '      ENABLE_MODULES: "text2vec-transformers"',
                '      TRANSFORMERS_INFERENCE_API: "http://vectorizer:8080"',
                "  vectorizer:",
                f"    image: {TRANSFORMERS_IMAGE}",
                "    labels:",
                f'      {MANAGED_LABEL}: "true"',
                f'      {MODE_LABEL}: "default"',
                f'      {VECTORIZER_LABEL}: "{vectorizer}"',
                "    environment:",
                '      ENABLE_CUDA: "0"',
            ]
        )
    lines.extend(
        [
            "networks:",
            "  default:",
            "    labels:",
            f'      {MANAGED_LABEL}: "true"',
            "volumes:",
            "  weaviate_data:",
            "    labels:",
            f'      {MANAGED_LABEL}: "true"',
        ]
    )
    return "\n".join(lines) + "\n"
