from __future__ import annotations

import re
from pathlib import Path

from weaviate_cli.errors import CLIError, ExitCode

# Writers accept only unambiguous variable names when merging a key into an existing file.
ENV_ENTRY = re.compile(r"^\s*(export\s+)?(\w+)\s*=(.*)$")


def parse_env_file(path: str | Path) -> dict[str, str]:
    """Parse a dotenv-style KEY=VALUE file without mutating os.environ."""
    env_path = Path(path)
    if not env_path.is_file():
        raise CLIError(
            code="ENV_FILE_NOT_FOUND",
            message=f"Env file '{path}' does not exist.",
            exit_code=ExitCode.USAGE,
            hint="Pass an existing .env file to --env-file or set WEAVIATE_URL/WEAVIATE_API_KEY.",
        )

    parsed: dict[str, str] = {}
    for lineno, raw_line in enumerate(
        env_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        entry = ENV_ENTRY.fullmatch(line)
        if entry and not entry[1]:
            key, raw_val = entry[2], entry[3]
        else:
            # Reading also permits legacy keys that cannot safely be rewritten.
            if "=" not in line:
                raise CLIError(
                    code="INVALID_ENV_FILE",
                    message=f"Invalid syntax in env file '{path}' at line {lineno}: expected KEY=VALUE.",
                    exit_code=ExitCode.USAGE,
                    hint="Each non-comment line in --env-file must be formatted as KEY=VALUE.",
                )
            key, raw_val = line.split("=", 1)
            key = key.strip()
        if not key:
            raise CLIError(
                code="INVALID_ENV_FILE",
                message=f"Empty variable name in env file '{path}' at line {lineno}.",
                exit_code=ExitCode.USAGE,
            )
        val = raw_val.strip()
        if val and val[0] in ("'", '"'):
            quote = val[0]
            chars: list[str] = []
            idx = 1
            closed = False
            while idx < len(val):
                ch = val[idx]
                if quote == '"' and ch == "\\" and idx + 1 < len(val):
                    nxt = val[idx + 1]
                    escape_map = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}
                    chars.append(escape_map.get(nxt, "\\" + nxt))
                    idx += 2
                    continue
                if ch == quote:
                    closed = True
                    break
                chars.append(ch)
                idx += 1
            if not closed:
                raise CLIError(
                    code="INVALID_ENV_FILE",
                    message=(
                        f"Unterminated quote in env file '{path}' at line {lineno}."
                    ),
                    exit_code=ExitCode.USAGE,
                )
            val = "".join(chars)
        else:
            # Strip trailing inline comments preceded by whitespace in unquoted values.
            for idx, ch in enumerate(val):
                if ch == "#" and idx > 0 and val[idx - 1].isspace():
                    val = val[:idx].rstrip()
                    break
        parsed[key] = val

    return parsed
