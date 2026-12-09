"""Measure stream quality over equal-duration windows and judge their mean."""

from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from statistics import mean
from threading import Event
from typing import Protocol

from streamlink.exceptions import StreamlinkError
from streamlink.session.session import Streamlink

from app.use_cases.preflight import QualityResult

from .url_policy import StreamURLPolicy

_SUPPORTED_PLUGINS = frozenset({"youtube", "twitch", "steam"})


class MediaReader(Protocol):
    """Read media bytes independently of the stream provider."""

    def read(self, size: int = -1, /) -> bytes:
        """Read up to the requested number of bytes."""
        ...

# The analyzer supplies one quality reading from the opened media stream.
type MeasureQualityWindow = Callable[[MediaReader, int], float]


@dataclass(frozen=True)
class MeasurementPlan:
    """Configure the duration and number of quality measurement windows."""

    window_seconds: int
    window_count: int


class QualityMeasurement:
    """Run the configured quality measurement with Streamlink and an injected media analyzer."""

    def __init__(
        self,
        plan: MeasurementPlan,
        *,
        url_policy: StreamURLPolicy,
        measure_window: MeasureQualityWindow | None = None,
        limit: float | None = None,
    ) -> None:
        """Bind the plan, media analyzer, and passing limit."""
        self._plan = plan
        self._url_policy = url_policy
        self._measure_window = measure_window
        self._limit = limit

    @property
    def available(self) -> bool:
        """Report whether the measurement and its passing limit are configured."""
        return self._measure_window is not None and self._limit is not None

    def measure(self, url: str, stop: Event) -> QualityResult:
        """Return the mean-based verdict and temporary measurement details."""
        details = "検証結果"
        measure = self._measure_window
        limit = self._limit
        if measure is None or limit is None:
            raise RuntimeError("Quality measurement is not configured.")

        if stop.is_set():
            return QualityResult(passed=False, details=details)
        if self._url_policy.issue(url) is not None:
            raise ValueError("Expected an HTTPS stream URL with an allowed hostname.")

        session = Streamlink()
        try:
            plugin_name, plugin, resolved_url = session.resolve_url_no_redirect(url)
            if plugin_name not in _SUPPORTED_PLUGINS:
                raise ValueError("Unsupported stream provider.")
            stream = plugin(session, resolved_url).streams().get("best")
            if stream is None:
                raise RuntimeError("No playable stream was found.")
            if stop.is_set():
                return QualityResult(passed=False, details=details)

            with stream.open() as media:
                samples = []
                for _ in range(self._plan.window_count):
                    if stop.is_set():
                        return QualityResult(passed=False, details=details)
                    sample = measure(media, self._plan.window_seconds)
                    if not isfinite(sample):
                        raise ValueError("Quality measurement must be finite.")
                    samples.append(sample)
            passed = not stop.is_set() and mean(samples) <= limit
            return QualityResult(passed=passed, details=details)
        except StreamlinkError as exc:
            raise RuntimeError("Could not open or read the live stream.") from exc
        finally:
            session.http.close()
