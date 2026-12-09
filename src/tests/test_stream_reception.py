"""Verify stream reception and retry behavior without live services."""

from io import BytesIO
from unittest import TestCase
from unittest.mock import MagicMock, patch

from streamlink.exceptions import StreamError

from app.measurement import MeasurementPlan, QualityMeasurement
from app.measurement.settings import MeasurementSettings
from app.use_cases.techcheck_workflow import (
    MeasurementUnavailableError,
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
                "reception": {"timeout_seconds": 5},
            },
        },
        )
        self.session = (1, 2)
        self.url = "https://example.com/live"
        measurement = QualityMeasurement(
            self.settings.plan,
            url_policy=self.settings.url_policy,
        )
        self.start_workflow(measurement)

        self.provider = MagicMock()
        self.plugin = MagicMock()
        self.stream = MagicMock()
        self.provider.resolve_url_no_redirect.return_value = (
            "twitch", self.plugin, self.url
        )
        self.plugin.return_value.streams.return_value = {"best": self.stream}
        self.enterContext(patch("app.measurement.Streamlink", return_value=self.provider))

    def start_workflow(self, measurement: QualityMeasurement) -> None:
        """Initialize a video check for the configured test stream."""
        self.workflow = TechCheckWorkflow(
            measurement,
            validate_url=self.settings.url_policy.issue,
            reception_timeout_seconds=self.settings.reception_timeout_seconds,
        )
        self.workflow.start(self.session)
        self.workflow.submit_url(self.session, self.url)

    def test_reads_configured_windows_without_advancing(self) -> None:
        media = MagicMock()
        media.__enter__.return_value.read.return_value = b"stream data"
        self.stream.open.return_value = media
        measurement = QualityMeasurement(
            MeasurementPlan(window_seconds=2, window_count=3),
            url_policy=self.settings.url_policy,
        )
        self.start_workflow(measurement)
        prompt, run = self.workflow.begin_monitor(self.session)
        assert run is not None
        self.assertEqual(prompt, "workflow_measuring")
        with patch(
            "app.measurement.monotonic",
            side_effect=[0, 1, 2, 2, 3, 4, 4, 5, 6],
        ):
            result = self.workflow.measure(run)
        assert result is not None
        self.assertEqual(result.report.message_id, "workflow_monitor_finished")
        self.assertEqual(dict(result.report.values), {"seconds": 2, "count": 3})
        self.assertEqual(media.__enter__.return_value.read.call_count, 6)
        self.assertEqual(
            self.workflow.finish_monitor(self.session, run, result),
            "workflow_monitor_pending",
        )
        self.provider.resolve_url_no_redirect.assert_called_once_with(self.url)
        media.__exit__.assert_called_once()
        self.provider.http.close.assert_called_once()

    def test_one_monitor_opens_and_measures_the_same_stream(self) -> None:
        media = BytesIO(b"video")
        self.stream.open.return_value = media

        def measure(reader, seconds):
            self.assertIs(reader, media)
            self.assertEqual(reader.read(), b"video")
            return 1.0

        measurement = QualityMeasurement(
            self.settings.plan,
            url_policy=self.settings.url_policy,
            measure_window=measure,
            limit=1.0,
        )
        self.start_workflow(measurement)
        _, run = self.workflow.begin_monitor(self.session)
        assert run is not None
        self.assertFalse(run.reception_only)
        result = self.workflow.measure(run)
        assert result is not None
        self.assertTrue(result.passed)
        self.assertEqual(
            self.workflow.finish_monitor(self.session, run, result),
            "workflow_cpu_prompt",
        )
        self.stream.open.assert_called_once_with()
        self.assertTrue(media.closed)

    def test_no_stream_allows_url_correction(self) -> None:
        self.plugin.return_value.streams.return_value = {}
        self.assert_reception_failure("workflow_receive_no_stream")
        new_url = "https://example.com/another"
        self.workflow.submit_url(self.session, new_url)
        _, retry = self.workflow.begin_monitor(self.session)
        assert retry is not None
        self.assertEqual(retry.url, new_url)

    def test_open_failure_allows_retry(self) -> None:
        self.stream.open.side_effect = StreamError("Open failed")
        self.assert_reception_failure("workflow_receive_failed")
        _, retry = self.workflow.begin_monitor(self.session)
        self.assertIsNotNone(retry)

    def test_empty_stream_does_not_advance(self) -> None:
        self.stream.open.return_value = BytesIO()
        self.assert_reception_failure("workflow_receive_failed")

    def test_read_timeout_reports_timeout(self) -> None:
        media = MagicMock()
        media.__enter__.return_value.read.side_effect = OSError("Read timeout")
        self.stream.open.return_value = media
        self.assert_reception_failure("workflow_receive_timeout")
        media.__exit__.assert_called_once()

    def test_monitor_accepts_url_directly_after_start(self) -> None:
        session = (1, 3)
        self.assertEqual(self.workflow.start(session), "workflow_url_prompt")
        self.assertEqual(
            self.workflow.begin_monitor(session),
            ("workflow_url_prompt", None),
        )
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
        _, retry = self.workflow.begin_monitor(session)
        assert retry is not None
        self.assertEqual(retry.url, self.url)

    def test_cancel_resets_workflow_and_discards_late_result(self) -> None:
        _, run = self.workflow.begin_monitor(self.session)
        assert run is not None
        self.assertTrue(self.workflow.is_monitoring(self.session))
        self.assertEqual(self.workflow.cancel(self.session), "workflow_cancelled")
        self.assertTrue(run.stop.is_set())
        self.assertFalse(self.workflow.is_monitoring(self.session))
        self.assertEqual(self.workflow.start(self.session), "workflow_url_prompt")
        self.assertIsNone(self.workflow.finish_monitor(self.session, run, None))

    def assert_reception_failure(self, expected_message: str) -> None:
        """Check that a known error leaves the workflow ready to retry."""
        _, run = self.workflow.begin_monitor(self.session)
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
