"""Assess stream quality from average bitrates and maximum read wait."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from time import monotonic
from typing import Protocol

from requests.exceptions import Timeout as RequestTimeout
from streamlink.exceptions import NoPluginError, NoStreamsError, StreamlinkError
from streamlink.session.session import Streamlink

from app.use_cases.message_request import MessageAttachment, MessageRequest
from app.use_cases.techcheck_workflow import (
    MeasurementUnavailableError,
    MonitorRun,
    QualityResult,
)

from .ffmpeg import ScreenshotError, WindowScreenshotCapture, capture_png
from .ffprobe import BitrateProbe, BitrateProbeError
from .url_policy import StreamURLPolicy

logger = logging.getLogger(__name__)

_STREAMLINK_ERRORS = (StreamlinkError, OSError, RequestTimeout)
_SCREENSHOT_FILENAME = "stream-screenshot.png"
_SCREENSHOT_SAMPLE_BYTES = 2 * 1024 * 1024
_SCREENSHOT_SAMPLE_SECONDS = 5
_SUPPORTED_PLUGINS = frozenset({"youtube", "twitch", "steam"})


class MediaReader(Protocol):
    """Read media bytes independently of the stream provider."""

    def read(self, size: int = -1, /) -> bytes:
        """Read up to the requested number of bytes."""
        ...


@dataclass(frozen=True)
class MeasurementPlan:
    """Configure the duration and number of quality measurement windows."""

    window_seconds: int
    window_count: int


@dataclass(frozen=True)
class QualityThresholds:
    """Hold the thresholds used to assess stream quality."""

    video_bitrate_kbps: int
    audio_bitrate_kbps: int
    stream_read_wait_limit_seconds: int


class QualityMeasurement:
    """Run the configured quality measurement with a shared Streamlink capture."""

    def __init__(
        self,
        plan: MeasurementPlan,
        *,
        url_policy: StreamURLPolicy,
        thresholds: QualityThresholds,
    ) -> None:
        """Bind the plan, URL policy, and quality thresholds."""
        self._plan = plan
        self._url_policy = url_policy
        self._thresholds = thresholds

    def available(self, step: str) -> bool:
        """Report whether the measurement and its passing limit are configured."""
        # TODO: Implement game/microphone volume checks.
        return step in {"video", "clock", "image"}

    def measure(self, run: MonitorRun) -> QualityResult | None:
        """Return the verdict and message requests for the completed measurement."""
        if not self.available(run.step):
            raise RuntimeError("This measurement step is not implemented.")
        url, stop = run.url, run.stop

        if stop.is_set():
            return None
        if self._url_policy.issue(url) is not None:
            raise ValueError("Expected an HTTPS stream URL with an allowed hostname.")

        session = Streamlink()
        try:
            timeout = run.timeout_seconds
            if run.step != "video":
                timeout = min(timeout or _SCREENSHOT_SAMPLE_SECONDS, _SCREENSHOT_SAMPLE_SECONDS)
            if timeout is not None:
                for option in ("http-timeout", "stream-segment-timeout", "stream-timeout"):
                    session.set_option(option, timeout)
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
                    stream_input = _MeasuredStream(media_input, run)
                    if run.step == "video":
                        return self._measure_video(stream_input, run)
                    return self._measure_screenshot(stream_input, run)
            except _STREAMLINK_ERRORS as exc:
                raise _streamlink_failure("close", run, exc) from exc
        finally:
            session.http.close()

    def _measure_screenshot(
        self,
        stream: _MeasuredStream,
        run: MonitorRun,
    ) -> QualityResult | None:
        deadline = monotonic() + _SCREENSHOT_SAMPLE_SECONDS
        screenshot_sample = bytearray()
        while (
            not run.stop.is_set()
            and len(screenshot_sample) < _SCREENSHOT_SAMPLE_BYTES
            and monotonic() < deadline
        ):
            size = min(64 * 1024, _SCREENSHOT_SAMPLE_BYTES - len(screenshot_sample))
            chunk = stream.read_chunk(size, allow_eof=True)
            if not chunk:
                break
            screenshot_sample.extend(chunk)
        screenshot = _capture_screenshot(screenshot_sample, run)
        if screenshot is None:
            return None
        return QualityResult(
            passed=True,
            report=MessageRequest(
                f"workflow_{run.step}_confirm",
                attachments=(MessageAttachment(_SCREENSHOT_FILENAME, screenshot),),
            ),
            evaluation=None,
        )

    def _measure_video(
        self,
        stream: _MeasuredStream,
        run: MonitorRun,
    ) -> QualityResult | None:
        thresholds = self._thresholds
        try:
            with WindowScreenshotCapture(
                self._plan.window_seconds,
                self._plan.window_count,
                run.stop,
            ) as capture:
                totals = self._measure_bitrate(
                    partial(stream.read_chunk, screenshot_capture=capture),
                    run,
                )
                if totals is None or run.stop.is_set():
                    return None
                screenshots = capture.finish()
        except (OSError, ScreenshotError) as exc:
            if run.stop.is_set():
                return None
            raise _screenshot_failure(run, exc) from exc
        if run.stop.is_set():
            return None
        video_bytes, audio_bytes = totals

        duration = self._plan.window_seconds * self._plan.window_count
        video_kbps = video_bytes * 8 / (duration * 1000)
        audio_kbps = audio_bytes * 8 / (duration * 1000)
        observed_read_wait = stream.max_observed_stream_read_wait_seconds
        stream_read_wait_limit_seconds = thresholds.stream_read_wait_limit_seconds
        read_wait_for_report = round(observed_read_wait, 3)
        # Preserve the visible overage when rounding hides it.
        if read_wait_for_report <= stream_read_wait_limit_seconds < observed_read_wait:
            read_wait_for_report = observed_read_wait
        passed = (
            video_kbps > thresholds.video_bitrate_kbps
            and audio_kbps > thresholds.audio_bitrate_kbps
            and observed_read_wait <= stream_read_wait_limit_seconds
        )
        logger.info(
            "Measured stream quality: check_id=%s received_bytes=%s "
            "window_seconds=%s window_count=%s "
            "video_kbps=%.2f video_threshold_kbps=%s "
            "audio_kbps=%.2f audio_threshold_kbps=%s "
            "max_observed_stream_read_wait_seconds=%s "
            "stream_read_wait_limit_seconds=%s outcome=%s",
            run.check_id,
            stream.received_bytes,
            self._plan.window_seconds,
            self._plan.window_count,
            video_kbps,
            thresholds.video_bitrate_kbps,
            audio_kbps,
            thresholds.audio_bitrate_kbps,
            observed_read_wait,
            stream_read_wait_limit_seconds,
            "passed" if passed else "failed",
        )
        return QualityResult(
            passed=passed,
            report=MessageRequest(
                "measurement_details",
                frozendict(**{
                    "seconds": self._plan.window_seconds,
                    "count": self._plan.window_count,
                    "video_kbps": round(video_kbps, 2),
                    "audio_kbps": round(audio_kbps, 2),
                    "video_threshold_kbps": thresholds.video_bitrate_kbps,
                    "audio_threshold_kbps": thresholds.audio_bitrate_kbps,
                    "max_observed_stream_read_wait_seconds": (
                        read_wait_for_report
                    ),
                    "stream_read_wait_limit_seconds": stream_read_wait_limit_seconds,
                }),
                attachments=tuple(
                    MessageAttachment(f"stream-screenshot-window-{index}.png", png)
                    for index, png in enumerate(screenshots, start=1)
                ),
            ),
            evaluation=MessageRequest(
                "measurement_passed" if passed else "measurement_failed",
            ),
        )

    def _measure_bitrate(
        self,
        read_chunk: Callable[[int], bytes],
        run: MonitorRun,
    ) -> tuple[int, int] | None:
        video_bytes = audio_bytes = 0
        try:
            with BitrateProbe(
                read_chunk,
                window_seconds=self._plan.window_seconds,
                stop=run.stop,
            ) as probe:
                for _ in range(self._plan.window_count):
                    window = probe.measure_window()
                    if window is None:
                        return None
                    video_bytes += window.video_bytes
                    audio_bytes += window.audio_bytes
        except (BitrateProbeError, OSError) as exc:
            logger.warning(
                "Bitrate probe failed: check_id=%s error_type=%s",
                run.check_id,
                type(exc).__name__,
            )
            raise MeasurementUnavailableError(
                "ffprobe_bitrate",
                message_id="workflow_bitrate_unavailable",
            ) from exc
        return video_bytes, audio_bytes


class _MeasuredStream:
    """Record media volume and time spent waiting for a successful read."""

    def __init__(self, media: MediaReader, run: MonitorRun) -> None:
        self._media = media
        self._run = run
        self.received_bytes = 0
        self.max_observed_stream_read_wait_seconds = 0.0

    def read_chunk(
        self,
        size: int,
        *,
        allow_eof: bool = False,
        screenshot_capture: WindowScreenshotCapture | None = None,
    ) -> bytes:
        """Read a chunk from the open stream and update reception statistics."""
        started_at = monotonic()
        try:
            chunk = self._media.read(size)
        except _STREAMLINK_ERRORS as exc:
            if self._run.stop.is_set():
                return b""
            raise _streamlink_failure("read", self._run, exc) from exc
        read_wait_seconds = monotonic() - started_at
        if self._run.stop.is_set():
            return b""
        if not chunk and not allow_eof:
            raise _streamlink_failure("empty_stream", self._run)

        self.max_observed_stream_read_wait_seconds = max(
            self.max_observed_stream_read_wait_seconds,
            read_wait_seconds,
        )
        self.received_bytes += len(chunk)
        if screenshot_capture is not None and chunk:
            screenshot_capture.write_chunk(chunk)
        return chunk


def _capture_screenshot(
    screenshot_sample: bytearray,
    run: MonitorRun,
) -> bytes | None:
    if run.stop.is_set():
        return None
    try:
        return capture_png(screenshot_sample, run.stop)
    except (OSError, ScreenshotError) as exc:
        if run.stop.is_set():
            return None
        raise _screenshot_failure(run, exc) from exc


def _screenshot_failure(
    run: MonitorRun,
    error: BaseException,
) -> MeasurementUnavailableError:
    logger.warning(
        "Screenshot capture failed: check_id=%s step=%s error_type=%s",
        run.check_id,
        run.step,
        type(error).__name__,
    )
    return MeasurementUnavailableError(
        "ffmpeg_screenshot",
        message_id="workflow_screenshot_retry",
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
    message_id = "workflow_screenshot_retry"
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
