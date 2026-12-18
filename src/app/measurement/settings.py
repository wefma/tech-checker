"""Interpret and validate configuration for stream measurement."""

import re
from collections.abc import Mapping
from dataclasses import dataclass

from app.measurement import MeasurementPlan, QualityThresholds
from app.measurement.url_policy import StreamURLPolicy


@dataclass(frozen=True)
class MeasurementSettings:
    """Hold the configured measurement windows and URL policy."""

    plan: MeasurementPlan
    url_policy: StreamURLPolicy
    reception_timeout_seconds: int
    quality_thresholds: QualityThresholds

    @classmethod
    def from_config(cls, config: Mapping[str, object]) -> MeasurementSettings:
        """Build measurement settings from the application's raw configuration."""
        try:
            measurement = config["measurement"]
            if not isinstance(measurement, Mapping):
                raise ValueError("measurement must be a mapping")
            window = measurement["window"]
            if not isinstance(window, Mapping):
                raise ValueError("measurement.window must be a mapping")
            plan = MeasurementPlan(
                window_seconds=_positive_integer(window["seconds"], "window.seconds"),
                window_count=_positive_integer(window["count"], "window.count"),
            )
            reception = measurement["reception"]
            if not isinstance(reception, Mapping):
                raise ValueError("measurement.reception must be a mapping")
            return cls(
                plan,
                StreamURLPolicy(_load_hostnames(measurement["allowed_hostnames"])),
                _positive_integer(reception["timeout_seconds"], "reception.timeout_seconds"),
                QualityThresholds(
                    video_bitrate_kbps=_bitrate_threshold(measurement, "video"),
                    audio_bitrate_kbps=_bitrate_threshold(measurement, "audio"),
                    stream_read_wait_limit_seconds=_positive_integer(
                        reception["stream_read_wait_limit_seconds"],
                        "reception.stream_read_wait_limit_seconds",
                    ),
                ),
            )
        except (KeyError, ValueError) as exc:
            raise SystemExit(
                f"Invalid measurement configuration: {exc}",
            ) from exc


def _bitrate_threshold(measurement: Mapping[str, object], kind: str) -> int:
    section = measurement[kind]
    if not isinstance(section, Mapping) or not isinstance(section.get("bitrate"), Mapping):
        raise ValueError(f"measurement.{kind}.bitrate must be a mapping")
    return _positive_integer(
        section["bitrate"]["threshold_kbps"],
        f"{kind}.bitrate.threshold_kbps",
    )


def _positive_integer(value: object, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(
            f"measurement.{field} must be a positive integer",
        )
    return value


_HOSTNAME = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)


def _load_hostnames(value: object) -> frozenset[str]:
    if not isinstance(value, tuple) or not value:
        raise ValueError(
            "measurement.allowed_hostnames must be a nonempty list",
        )
    hostnames = set()
    for hostname in value:
        if (
            not isinstance(hostname, str)
            or len(hostname) > 253
            or _HOSTNAME.fullmatch(hostname) is None
        ):
            raise ValueError(
                "measurement.allowed_hostnames must contain lowercase DNS hostnames"
            )
        if hostname in hostnames:
            raise ValueError(
                "measurement.allowed_hostnames contains a duplicate",
            )
        hostnames.add(hostname)
    return frozenset(hostnames)
