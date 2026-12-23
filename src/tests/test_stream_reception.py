"""Verify stream reception and retry behavior without live services."""

from collections.abc import Callable
from functools import partial
from io import BytesIO
from typing import Literal
from unittest import TestCase
from unittest.mock import MagicMock, call, patch

from streamlink.exceptions import StreamError

from app.adapters.chatbot.message import MessageSettings, Response
from app.adapters.chatbot.message.response import Language
from app.config import load_config
from app.measurement import MeasurementPlan, QualityMeasurement
from app.measurement.ffmpeg import ScreenshotError
from app.measurement.ffprobe import BitrateProbeError, WindowBitrates
from app.measurement.settings import MeasurementSettings
from app.use_cases.message_request import MessageAttachment
from app.use_cases.techcheck_workflow import (
    MeasurementUnavailableError,
    MonitorRun,
    TechCheckWorkflow,
)


class StreamReceptionTest(TestCase):
    """Exercise the streaming adapter through the workflow's reception step."""

    def setUp(self) -> None:
        self.settings = MeasurementSettings.from_config(
            {
            "measurement": {
                "allowed_hostnames": ("example.com",),
                "window": {"seconds": 1, "count": 1},
                "reception": {
                    "timeout_seconds": 10,
                    "stream_read_wait_limit_seconds": 5,
                },
                "video": {"bitrate": {"threshold_kbps": 2500}},
                "audio": {"bitrate": {"threshold_kbps": 96}},
            },
        },
        )
        self.session = (1, 2)
        self.url = "https://example.com/live"
        measurement = QualityMeasurement(
            self.settings.plan,
            url_policy=self.settings.url_policy,
            thresholds=self.settings.quality_thresholds,
        )
        self.measurement = measurement
        self.start_workflow(measurement)

        self.provider = MagicMock()
        self.plugin = MagicMock()
        self.stream = MagicMock()
        self.provider.resolve_url_no_redirect.return_value = (
            "twitch", self.plugin, self.url
        )
        self.plugin.return_value.streams.return_value = {"best": self.stream}
        self.enterContext(patch("app.measurement.Streamlink", return_value=self.provider))

        self.capture = self.enterContext(
            patch("app.measurement.capture_png", return_value=b"mock screenshot")
        )

        self.window_capture_factory = self.enterContext(
            patch("app.measurement.WindowScreenshotCapture")
        )
        self.window_capture = (
            self.window_capture_factory.return_value.__enter__.return_value
        )
        self.window_capture.finish.return_value = (b"mock screenshot",)

    def start_workflow(self, measurement: QualityMeasurement) -> None:
        """Initialize a video check for the configured test stream."""
        self.workflow = TechCheckWorkflow(
            measurement,
            validate_url=self.settings.url_policy.issue,
            reception_timeout_seconds=self.settings.reception_timeout_seconds,
            cpu_usage_limit_percent=20.0,
        )
        self.workflow.start(self.session)
        self.workflow.submit_url(self.session, self.url)

    def test_one_monitor_opens_and_measures_the_same_stream(self) -> None:
        media = BytesIO(b"firstsecond")
        self.stream.open.return_value = media
        self.window_capture.finish.return_value = (b"window one", b"window two")

        measurement = QualityMeasurement(
            MeasurementPlan(window_seconds=1, window_count=2),
            url_policy=self.settings.url_policy,
            thresholds=self.settings.quality_thresholds,
        )
        self.start_workflow(measurement)
        _, run = self.workflow.begin_monitor(self.session, self.url)
        assert run is not None

        with (
            patch("app.measurement.BitrateProbe") as factory,
            patch("app.measurement.monotonic", return_value=1.0),
            self.assertLogs("app.measurement", level="INFO") as logs,
        ):
            probe = factory.return_value.__enter__.return_value
            windows = iter((WindowBitrates(300000, 12000), WindowBitrates(400000, 20000)))

            def measure_window() -> WindowBitrates:
                expected = (b"first", b"second")[probe.measure_window.call_count - 1]
                self.assertEqual(factory.call_args.args[0](len(expected)), expected)
                return next(windows)

            probe.measure_window.side_effect = measure_window
            result = self.workflow.measure(run)
        assert result is not None
        self.assertTrue(result.passed)
        self.assertEqual(
            result.report.attachments,
            (
                MessageAttachment("stream-screenshot-window-1.png", b"window one"),
                MessageAttachment("stream-screenshot-window-2.png", b"window two"),
            ),
        )
        self.window_capture_factory.assert_called_once_with(1, 2, run.stop)
        self.assertEqual(
            self.window_capture.method_calls,
            [call.write_chunk(b"first"), call.write_chunk(b"second"), call.finish()],
        )
        self.window_capture_factory.return_value.__exit__.assert_called_once()
        self.capture.assert_not_called()
        self.assertEqual(result.report.values["video_kbps"], 2800)
        self.assertEqual(result.report.values["audio_kbps"], 128)
        factory.assert_called_once()
        self.assertEqual(probe.measure_window.call_count, 2)
        messages = MessageSettings.from_config(load_config())
        cases: tuple[tuple[Language, str, str, str], ...] = (
            ("ja-JP", "映像:", "音声:", "最長受信待ち時間: 0.0 秒"),
            ("en_US", "Video:", "Audio:", "Longest read wait: 0.0 seconds"),
        )
        for language, video_label, audio_label, read_wait_text in cases:
            reply = Response(messages, language).render(result.report).get("content")
            assert reply is not None
            self.assertIn(f"{video_label} 2800.0 kbps", reply)
            self.assertIn(f"{audio_label} 128.0 kbps", reply)
            self.assertIn("2500 kbps", reply)
            self.assertIn("96 kbps", reply)
            self.assertIn(read_wait_text, reply)
            self.assertNotIn("${", reply)
        self.assertTrue(any(
            "Measured stream quality" in line
            and f"check_id={run.check_id}" in line
            and "video_kbps=2800.00 video_threshold_kbps=2500" in line
            and "audio_kbps=128.00 audio_threshold_kbps=96" in line
            and "max_observed_stream_read_wait_seconds=0.0" in line
            and "stream_read_wait_limit_seconds=5" in line
            and "outcome=passed" in line
            for line in logs.output
        ))
        self.assertEqual(
            self.workflow.finish_monitor(self.session, run, result),
            "workflow_cpu_prompt",
        )
        self.stream.open.assert_called_once_with()
        self.assertTrue(media.closed)

    def test_clock_and_image_capture_from_saved_url(self) -> None:
        cases: tuple[tuple[Literal["clock", "image"], str], ...] = (
            ("clock", "workflow_clock_confirm"),
            ("image", "workflow_image_confirm"),
        )
        for step, message_id in cases:
            with self.subTest(step=step):
                self.capture.reset_mock()
                self.stream.reset_mock()
                media = BytesIO(b"video")
                self.stream.open.return_value = media
                run = MonitorRun(self.url, step, None)
                result = self.measurement.measure(run)
                assert result is not None
                self.assertEqual(result.report.message_id, message_id)
                self.assertEqual(
                    result.report.attachments,
                    (
                        MessageAttachment(
                            "stream-screenshot.png",
                            b"mock screenshot",
                        ),
                    ),
                )
                self.capture.assert_called_once_with(
                    bytearray(b"video"),
                    run.stop,
                )
                self.stream.open.assert_called_once_with()
                self.assertTrue(media.closed)

    def test_capture_failure_requests_retry_and_closes_stream(self) -> None:
        media = BytesIO(b"video")
        self.stream.open.return_value = media
        self.capture.side_effect = ScreenshotError("No frame")
        with self.assertRaises(MeasurementUnavailableError) as error:
            self.measurement.measure(MonitorRun(self.url, "clock", None))
        self.assertEqual(error.exception.message_id, "workflow_screenshot_retry")
        self.assertTrue(media.closed)
        self.provider.http.close.assert_called_once()

    def test_window_capture_failure_requests_retry_and_closes_stream(self) -> None:
        media = BytesIO(b"video")
        self.stream.open.return_value = media
        self.window_capture.finish.side_effect = ScreenshotError("No frame")
        with patch("app.measurement.BitrateProbe", side_effect=self.probe_reads_stream):
            self.assert_reception_failure("workflow_screenshot_retry")
        self.assertTrue(media.closed)
        self.window_capture_factory.return_value.__exit__.assert_called_once()

    def test_window_capture_write_failure_requests_screenshot_retry(self) -> None:
        self.stream.open.return_value = BytesIO(b"video")
        self.window_capture.write_chunk.side_effect = ScreenshotError("Write failed")
        with patch("app.measurement.BitrateProbe", side_effect=self.probe_reads_stream):
            self.assert_reception_failure("workflow_screenshot_retry")
        self.window_capture.finish.assert_not_called()

    def test_bitrate_probe_io_failure_reports_bitrate_unavailable(self) -> None:
        self.stream.open.return_value = BytesIO(b"video")
        with patch("app.measurement.BitrateProbe", side_effect=OSError("Probe failed")):
            self.assert_reception_failure("workflow_bitrate_unavailable")
        self.window_capture.finish.assert_not_called()

    def test_bitrate_equal_to_either_threshold_fails(self) -> None:
        measurement = QualityMeasurement(
            self.settings.plan,
            url_policy=self.settings.url_policy,
            thresholds=self.settings.quality_thresholds,
        )
        self.start_workflow(measurement)
        for video_bytes, audio_bytes in ((312500, 16000), (350000, 12000)):
            with self.subTest(video_bytes=video_bytes, audio_bytes=audio_bytes):
                self.stream.open.return_value = BytesIO(b"video")
                _, run = self.workflow.begin_monitor(self.session, self.url)
                assert run is not None
                with patch("app.measurement.BitrateProbe") as factory:
                    probe = factory.return_value.__enter__.return_value
                    probe.measure_window.return_value = WindowBitrates(
                        video_bytes,
                        audio_bytes,
                    )
                    result = self.workflow.measure(run)
                assert result is not None
                self.assertFalse(result.passed)
                self.assertEqual(
                    self.workflow.finish_monitor(self.session, run, result),
                    "workflow_video_prompt",
                )

    def test_longest_successful_read_wait_controls_stability(self) -> None:
        measurement = QualityMeasurement(
            MeasurementPlan(window_seconds=1, window_count=2),
            url_policy=self.settings.url_policy,
            thresholds=self.settings.quality_thresholds,
        )

        self.window_capture.finish.return_value = (b"window one", b"window two")
        cases = ((1.0, 4.0, True), (5.0, 1.0, True), (5.0001, 1.0, False))
        for first_wait, second_wait, passed in cases:
            with self.subTest(first_wait=first_wait, second_wait=second_wait):
                self.start_workflow(measurement)
                self.stream.open.return_value = BytesIO(b"video")
                _, run = self.workflow.begin_monitor(self.session, self.url)
                assert run is not None

                with (
                    patch(
                        "app.measurement.BitrateProbe",
                        side_effect=self.probe_reads_stream,
                    ),
                    patch(
                        "app.measurement.monotonic",
                        side_effect=(0.0, first_wait, 100.0, 100.0 + second_wait),
                    ),
                ):
                    result = self.workflow.measure(run)

                assert result is not None
                assert result.evaluation is not None
                self.assertEqual(result.passed, passed)
                self.assertEqual(result.report.values["stream_read_wait_limit_seconds"], 5)
                self.assertEqual(
                    result.report.values["max_observed_stream_read_wait_seconds"],
                    max(first_wait, second_wait),
                )
                if not passed:
                    messages = MessageSettings.from_config(load_config())
                    render_cases: tuple[tuple[Language, str], ...] = (
                        ("ja-JP", "5.0001 秒（基準: 5 秒以下）"),
                        ("en_US", "5.0001 seconds (must be at most 5 seconds)"),
                    )
                    for language, expected in render_cases:
                        response = Response(messages, language)
                        reply = response.render(result.report).get("content")
                        assert reply is not None
                        self.assertIn(expected, reply)
                self.assertEqual(
                    result.evaluation.message_id,
                    "measurement_passed" if passed else "measurement_failed",
                )
                self.assertEqual(
                    self.workflow.finish_monitor(self.session, run, result),
                    "workflow_cpu_prompt" if passed else "workflow_video_prompt",
                )

    def test_no_stream_allows_url_correction(self) -> None:
        self.plugin.return_value.streams.return_value = {}
        self.assert_reception_failure("workflow_receive_no_stream")
        new_url = "https://example.com/another"
        _, retry = self.workflow.begin_monitor(self.session, new_url)
        assert retry is not None
        self.assertEqual(retry.url, new_url)

    def test_open_failure_allows_retry(self) -> None:
        self.stream.open.side_effect = StreamError("Open failed")
        self.assert_reception_failure("workflow_receive_failed")
        _, retry = self.workflow.begin_monitor(self.session, self.url)
        self.assertIsNotNone(retry)

    def test_empty_stream_does_not_advance(self) -> None:
        self.stream.open.return_value = BytesIO()
        with patch("app.measurement.BitrateProbe", side_effect=self.probe_reads_stream):
            self.assert_reception_failure("workflow_receive_failed")

    def test_read_timeout_reports_timeout(self) -> None:
        media = MagicMock()
        media.__enter__.return_value.read.side_effect = OSError("Read timeout")
        self.stream.open.return_value = media
        with patch("app.measurement.BitrateProbe", side_effect=self.probe_reads_stream):
            self.assert_reception_failure("workflow_receive_timeout")
        media.__exit__.assert_called_once()

    def test_incomplete_bitrate_window_reports_bitrate_unavailable(self) -> None:
        self.stream.open.return_value = BytesIO(b"video")
        with patch("app.measurement.BitrateProbe") as factory:
            probe = factory.return_value.__enter__.return_value
            probe.measure_window.side_effect = BitrateProbeError("No full window")
            self.assert_reception_failure("workflow_bitrate_unavailable")

    def test_monitor_accepts_url_directly_after_start(self) -> None:
        session = (1, 3)
        self.assertEqual(self.workflow.start(session), "workflow_url_prompt")
        self.assertEqual(
            self.workflow.begin_monitor(session, "https://unlisted.example/live"),
            ("unsupported_stream_host", None),
        )
        prompt, run = self.workflow.begin_monitor(session, self.url)
        self.assertEqual(prompt, "workflow_measuring")
        assert run is not None
        self.assertEqual(run.url, self.url)
        self.assertEqual(
            self.workflow.begin_monitor(session, "https://example.com/changed"),
            ("workflow_wrong_step", None),
        )
        self.workflow.finish_monitor(session, run, None)
        _, retry = self.workflow.begin_monitor(session, self.url)
        assert retry is not None
        self.assertEqual(retry.url, self.url)

    def test_cancel_resets_workflow_and_discards_late_result(self) -> None:
        _, run = self.workflow.begin_monitor(self.session, self.url)
        assert run is not None
        self.assertTrue(self.workflow.is_monitoring(self.session))
        self.assertEqual(self.workflow.cancel(self.session), "workflow_cancelled")
        self.assertTrue(run.stop.is_set())
        self.assertFalse(self.workflow.is_monitoring(self.session))
        self.assertEqual(self.workflow.start(self.session), "workflow_url_prompt")
        self.assertIsNone(self.workflow.finish_monitor(self.session, run, None))

    def probe_reads_stream(
        self,
        read_chunk: Callable[[int], bytes],
        **_: object,
    ) -> MagicMock:
        """Simulate FFprobe requesting bytes from the live stream."""
        probe = MagicMock()
        probe.__enter__.return_value.measure_window.side_effect = partial(
            self.measure_window_from_stream,
            read_chunk,
        )
        return probe

    def measure_window_from_stream(
        self,
        read_chunk: Callable[[int], bytes],
    ) -> WindowBitrates:
        """Read one chunk and return fixed bitrate data for the window."""
        self.assertTrue(read_chunk(1))
        return WindowBitrates(350000, 15000)

    def assert_reception_failure(self, expected_message: str) -> None:
        """Check that a known error leaves the workflow ready to retry."""
        _, run = self.workflow.begin_monitor(self.session, self.url)
        assert run is not None
        with self.assertRaises(MeasurementUnavailableError) as error:
            self.workflow.measure(run)
        self.assertEqual(
            self.workflow.finish_monitor(
                self.session,
                run,
                None,
                failure_message=error.exception.message_id
            ),
            expected_message,
        )
        self.provider.http.close.assert_called_once()
