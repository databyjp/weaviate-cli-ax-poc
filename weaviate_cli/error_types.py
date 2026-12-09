"""Structured errors and exit codes shared by version checks and classifiers."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum
from typing import NotRequired, TypedDict


class ExitCode(IntEnum):
    """Semantic exit codes shared across all CLI commands."""

    OK = 0
    RUNTIME = 1
    USAGE = 2
    AUTH = 3
    NOT_FOUND = 4
    CONNECTIVITY = 5


@dataclass(frozen=True)
class ValidationIssue:
    """Single field-level validation finding returned as neutral evidence."""

    path: str
    code: str
    message: str
    hint: str | None = None

    def to_dict(self) -> dict[str, str]:
        payload = {
            "path": self.path,
            "code": self.code,
            "message": self.message,
        }
        if self.hint:
            payload["hint"] = self.hint
        return payload


class ErrorPayload(TypedDict):
    code: str
    message: str
    issues: NotRequired[list[dict[str, str]]]
    hint: NotRequired[str]
    details: NotRequired[Mapping[str, object]]


class CLIError(Exception):
    """Structured error carrying a stable code, semantic exit code, and fix hint."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        exit_code: ExitCode = ExitCode.RUNTIME,
        hint: str | None = None,
        issues: list[ValidationIssue] | tuple[ValidationIssue, ...] = (),
        details: Mapping[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code: str = code
        self.message: str = message
        self.exit_code: ExitCode = exit_code
        self.hint: str | None = hint
        self.issues: tuple[ValidationIssue, ...] = tuple(issues)
        self.details: Mapping[str, object] | None = details

    def to_dict(self) -> ErrorPayload:
        payload: ErrorPayload = {
            "code": self.code,
            "message": self.message,
        }
        if self.issues:
            payload["issues"] = [issue.to_dict() for issue in self.issues]
        if self.hint:
            payload["hint"] = self.hint
        if self.details:
            payload["details"] = self.details
        return payload
