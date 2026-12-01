"""Connection precedence and exit codes shared by root help and the Markdown guide."""

CONNECTION_PRECEDENCE_TEXT = "Connection precedence (highest to lowest)"
OUTPUT_AND_EXIT_CODES_TEXT = "Output & exit codes"
_CONNECTION_SOURCES = (
    ("CLI flags", ("--url", "--api-key", "--grpc-url")),
    ("Env file", ("--env-file <path>",)),
    ("Environment", ("WEAVIATE_URL", "WEAVIATE_API_KEY", "WEAVIATE_GRPC_URL")),
    ("Config file", ("--config-file <path>",)),
    ("Default file", ("~/.config/weaviate/config.json",)),
    ("Fallback", ("http://localhost:8080",)),
)
_EXIT_CODES = (
    "ok",
    "runtime",
    "usage/validation",
    "auth/RBAC",
    "not-found/conflict",
    "connectivity",
)


def connection_precedence(*, markdown: bool) -> list[str]:
    quote = "`" if markdown else ""
    lines = []
    for number, (name, values) in enumerate(_CONNECTION_SOURCES, 1):
        label = f"{name}:"
        value = ", ".join(f"{quote}{item}{quote}" for item in values)
        if name == "Env file":
            value += (
                " (loads `WEAVIATE_URL`, `WEAVIATE_API_KEY`, `WEAVIATE_GRPC_URL`)"
                if markdown
                else "  (e.g. weaviate-cli --env-file .env collection list)"
            )
        elif name == "Fallback":
            value += f" (gRPC {quote}50051{quote})"
        lines.append(
            f"{number}. {label} {value}"
            if markdown
            else f"  {number}. {label:<14}{value}"
        )
    return lines


def exit_codes(*, markdown: bool) -> str:
    if markdown:
        descriptions = {1: "runtime/server", 4: "not found/conflict"}
        return ", ".join(
            f"`{code}` {descriptions.get(code, text)}"
            for code, text in enumerate(_EXIT_CODES)
        )
    return ", ".join(f"{code}={text}" for code, text in enumerate(_EXIT_CODES))
