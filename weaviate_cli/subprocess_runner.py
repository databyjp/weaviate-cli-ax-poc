"""Captured subprocess output and the runner signature used by CLI adapters."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import ParamSpec, Protocol

P = ParamSpec("P")


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str


class CommandRunner(Protocol[P]):
    def __call__(
        self, args: Sequence[str], /, *extra: P.args, **kwargs: P.kwargs
    ) -> CommandResult: ...
