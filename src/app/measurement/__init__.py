"""Measure stream quality over equal-duration windows and judge their mean."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from statistics import mean
from time import monotonic
from typing import Protocol

from requests.exceptions import Timeout as RequestTimeout
from streamlink.exceptions import NoPluginError, NoStreamsError, StreamlinkError
from streamlink.session.session import Streamlink

from app.use_cases.message_request import MessageRequest
from app.use_cases.techcheck_workflow import (
    MeasurementUnavailableError,
    MonitorRun,
    QualityResult,
)

from .url_policy import StreamURLPolicy

logger = logging.getLogger(__name__)

_READ_CHUNK_BYTES = 64 * 1024
_STREAMLINK_ERRORS = (StreamlinkError, OSError, RequestTimeout)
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

    def available(self, step: str) -> bool:
        """Report whether the measurement and its passing limit are configured."""
        # TODO: Implement video and connection analysis and both audio checks.
        return (
            step == "video" and self._measure_window is not None and self._limit is not None
        )

    def measure(self, run: MonitorRun) -> QualityResult | None:
        """Return the verdict and message requests for the completed measurement."""
        if not run.reception_only and not self.available(run.step):
            raise RuntimeError("This measurement step is not implemented.")
        url, stop = run.url, run.stop
        measure = self._measure_window
        limit = self._limit

        if stop.is_set():
            return None
        if self._url_policy.issue(url) is not None:
            raise ValueError("Expected an HTTPS stream URL with an allowed hostname.")

        session = Streamlink()
        try:
            if run.timeout_seconds is not None:
                for option in ("http-timeout", "stream-segment-timeout", "stream-timeout"):
                    session.set_option(option, run.timeout_seconds)
            try:
                plugin_name, plugin, resolved_url = session.resolve_url_no_redirect(url)
            except _STREAMLINK_ERRORS as exc:
                raise _streamlink_failure("resolve", run, exc) from exc
            if plugin_name not in _SUPPORTED_PLUGINS:
                raise _streamlink_failure("resolve", run, NoPluginError())

            try:
                stream = plugin(session, resolved_url).streams().get("best")
            except _STREAMLINK_ERRORS as exc:
                raise _streamlink_failure("list_streams", run, exc) from exc
            if stream is None:
                raise _streamlink_failure("list_streams", run, NoStreamsError())
            if stop.is_set():
                return None

            try:
                media = stream.open()
            except _STREAMLINK_ERRORS as exc:
                raise _streamlink_failure("open", run, exc) from exc

            try:
                with media as media_input:
                    logger.info(
                        "Opened live stream via Streamlink: check_id=%s provider=%s step=%s",
                        run.check_id,
                        plugin_name,
                        run.step,
                    )
                    if run.reception_only:
                        return self._read_windows(media_input, run)

                    if measure is None or limit is None:
                        raise RuntimeError("Quality measurement is not configured.")
                    samples = []
                    for _ in range(self._plan.window_count):
                        if stop.is_set():
                            return None
                        try:
                            sample = measure(media_input, self._plan.window_seconds)
                        except _STREAMLINK_ERRORS as exc:
                            raise _streamlink_failure("read", run, exc) from exc
                        if not isfinite(sample):
                            raise ValueError("Quality measurement must be finite.")
                        samples.append(sample)
            except _STREAMLINK_ERRORS as exc:
                raise _streamlink_failure("close", run, exc) from exc
            if stop.is_set():
                return None
            average = mean(samples)
            passed = average <= limit
            return QualityResult(
                passed=passed,
                report=MessageRequest(
                    "measurement_details",
                    frozendict(**{"average": average, "count": len(samples)}),
                ),
                evaluation=MessageRequest(
                    "measurement_passed" if passed else "measurement_failed",
                    frozendict(**{"limit": limit}),
                ),
            )
        finally:
            session.http.close()

    def _read_windows(
        self,
        media: MediaReader,
        run: MonitorRun,
    ) -> QualityResult | None:
        """Read and discard data for each configured window."""
        for _ in range(self._plan.window_count):
            deadline = monotonic() + self._plan.window_seconds
            while not run.stop.is_set():
                try:
                    data = media.read(_READ_CHUNK_BYTES)
                except _STREAMLINK_ERRORS as exc:
                    raise _streamlink_failure("read", run, exc) from exc
                if run.stop.is_set():
                    return None
                if not data:
                    raise _streamlink_failure("empty_stream", run)
                if monotonic() >= deadline:
                    break
            if run.stop.is_set():
                return None

        logger.info(
            "Finished reading stream windows: check_id=%s seconds=%s count=%s",
            run.check_id,
            self._plan.window_seconds,
            self._plan.window_count,
        )
        return QualityResult(
            passed=None,
            report=MessageRequest(
                "workflow_monitor_finished",
                frozendict(**{
                    "seconds": self._plan.window_seconds,
                    "count": self._plan.window_count,
                }),
            ),
            evaluation=None,
        )


def _streamlink_failure(
    operation: str,
    run: MonitorRun,
    error: BaseException | None = None,
) -> MeasurementUnavailableError:
    logger.warning(
        "Streamlink operation failed: check_id=%s step=%s operation=%s error_type=%s",
        run.check_id,
        run.step,
        operation,
        type(error).__name__ if error is not None else None,
    )
    message_id = "workflow_monitor_error"
    if run.step == "video":
        if isinstance(error, NoPluginError):
            message_id = "workflow_receive_unsupported"
        elif isinstance(error, NoStreamsError):
            message_id = "workflow_receive_no_stream"
        elif error is not None and _is_timeout(error):
            message_id = "workflow_receive_timeout"
        else:
            message_id = "workflow_receive_failed"
    return MeasurementUnavailableError(
        f"streamlink_{operation}",
        message_id=message_id,
    )


def _is_timeout(error: BaseException) -> bool:
    # Streamlink's stream buffer uses an OSError for its read timeout.
    return (
        isinstance(error, (TimeoutError, RequestTimeout))
        or (type(error) is OSError and error.args == ("Read timeout",))
        or isinstance(error.__cause__, (TimeoutError, RequestTimeout))
        or isinstance(error.__context__, (TimeoutError, RequestTimeout))
    )
