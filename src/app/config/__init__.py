"""Load the application settings and bilingual messages."""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.measurement import MeasurementPlan


@dataclass(frozen=True)
class Message:
    """Hold bilingual text and an optional Discord embed accent color."""

    text: str
    embed_color: int | None = None


@dataclass(frozen=True)
class AppConfig:
    """Hold the settings consumed by the application entry point."""

    measurement: MeasurementPlan
    messages: dict[str, Message]
    allowed_hostnames: frozenset[str]


def load_config() -> AppConfig:
    """Read and validate the YAML application settings."""
    path = Path(__file__).with_name("config.yml")
    try:
        with path.open(encoding="utf-8") as config_file:
            config = yaml.safe_load(config_file)
        measurement = config["measurement"]
        window = measurement["window"]
        allowed_hostnames = _load_hostnames(measurement["allowed_hostnames"])
        plan = MeasurementPlan(
            window_seconds=_positive_integer(window["seconds"], "seconds"),
            window_count=_positive_integer(window["count"], "count"),
        )
        messages = {}
        for name, limit in (
            ("command_description", 100),
            ("url_description", 100),
            ("invalid_stream_url", 2000),
            ("unsupported_stream_host", 2000),
            ("help_description", 100),
            ("help", 2000),
            ("measurement_unavailable", 2000),
            ("check_description", 100),
            ("start_description", 100),
            ("monitor_description", 100),
            ("cpu_description", 100),
            ("cancel_description", 100),
            ("percent_description", 100),
            ("preflight_start", 2000),
            ("preflight_measuring", 2000),
            ("preflight_cpu_prompt", 2000),
            ("preflight_complete", 2000),
            ("preflight_cancelled", 2000),
            ("preflight_wrong_step", 2000),
            ("preflight_monitor_pending", 2000),
            ("preflight_monitor_failed", 2000),
            ("preflight_monitor_error", 2000),
            ("preflight_cpu_invalid", 2000),
            ("preflight_cpu_pending", 2000),
            ("preflight_cpu_failed", 2000),
        ):
            translations = config["messages"][name]
            for language in ("ja-JP", "en_US"):
                value = translations[language]
                if not isinstance(value, str) or not value.strip():
                    raise ValueError(f"invalid message {name}.{language}")
            message = "\n".join((translations["ja-JP"], translations["en_US"]))
            if len(message) > limit:
                raise ValueError(f"combined message {name} exceeds {limit} characters")
            color = translations.get("embed_color")
            if "embed_color" in translations:
                if (
                    limit == 100
                    or not isinstance(color, str)
                    or re.fullmatch(r"#[0-9a-fA-F]{6}", color) is None
                ):
                    raise ValueError(f"invalid embed color for {name}")
                messages[name] = Message(message, int(color[1:], 16))
            else:
                messages[name] = Message(message)
    except (OSError, yaml.YAMLError, KeyError, TypeError, ValueError) as exc:
        raise SystemExit(f"Invalid app configuration in {path.name}: {exc}") from exc
    return AppConfig(plan, messages, allowed_hostnames)


def _positive_integer(value: object, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(f"measurement.window.{field} must be a positive integer")
    return value


_HOSTNAME = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
)


def _load_hostnames(value: object) -> frozenset[str]:
    if not isinstance(value, list) or not value:
        raise ValueError("measurement.allowed_hostnames must be a nonempty list")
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
            raise ValueError("measurement.allowed_hostnames contains a duplicate")
        hostnames.add(hostname)
    return frozenset(hostnames)
