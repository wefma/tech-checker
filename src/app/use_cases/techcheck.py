"""Handle stream check requests independently of the measurement backend."""

from collections.abc import Callable
from typing import Literal

type URLIssue = Literal["invalid_stream_url", "unsupported_stream_host"]
type ValidateStreamURL = Callable[[str], URLIssue | None]
type CheckResult = Literal[URLIssue, "measurement_unavailable"]


def check_stream(url: str, *, validate_url: ValidateStreamURL) -> CheckResult:
    """Validate a check request and report measurement availability."""
    return validate_url(url) or "measurement_unavailable"
