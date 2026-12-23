"""Interpret configuration for the stream tech check workflow."""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class TechCheckSettings:
    """Hold the configured limit for the OBS CPU usage check."""

    cpu_usage_limit_percent: float

    @classmethod
    def from_config(cls, config: Mapping[str, object]) -> TechCheckSettings:
        """Build workflow settings from the application configuration."""
        workflow = config.get("workflow")
        if not isinstance(workflow, Mapping):
            raise SystemExit("Invalid workflow configuration: expected a mapping")

        limit = workflow.get("cpu_usage_limit_percent")
        if (
            not isinstance(limit, (int, float))
            or isinstance(limit, bool)
            or not 0 <= limit <= 100
        ):
            raise SystemExit(
                "Invalid workflow configuration: cpu_usage_limit_percent must "
                "be a number between 0 and 100",
            )
        return cls(cpu_usage_limit_percent=float(limit))
