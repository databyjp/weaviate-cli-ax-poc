import json
from typing import Any

from weaviate_cli.errors import CLIError, ExitCode


def parse_json_object(
    raw: str,
    *,
    source: str = "input",
    error_code: str = "INVALID_COLLECTION_SPEC",
    label: str = "Collection definition",
    hint: str | None = None,
) -> dict[str, Any]:
    """Parse raw JSON text into a dictionary, raising structured CLIError on syntax/type errors."""

    def invalid_constant(token: str) -> None:
        raise CLIError(
            "INVALID_JSON",
            f"Invalid JSON number {token} in {source}.",
            exit_code=ExitCode.USAGE,
        )

    try:
        parsed = json.loads(raw, parse_constant=invalid_constant)
    except json.JSONDecodeError as exc:
        raise CLIError(
            code="INVALID_JSON",
            message=(
                f"Invalid JSON in {source} at line {exc.lineno}, column {exc.colno}: "
                f"{exc.msg}."
            ),
            exit_code=ExitCode.USAGE,
            hint=hint,
        ) from exc

    if not isinstance(parsed, dict):
        raise CLIError(
            code=error_code,
            message=f"{label} in {source} must be a JSON object.",
            exit_code=ExitCode.USAGE,
            hint=hint,
        )

    return parsed
