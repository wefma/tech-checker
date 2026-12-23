"""Verify manual screenshot checks without external dependencies."""

from unittest import TestCase
from unittest.mock import Mock

from app.use_cases.message_request import MessageAttachment, MessageRequest
from app.use_cases.techcheck_workflow import QualityResult, TechCheckWorkflow


class ScreenshotWorkflowTest(TestCase):
    """Verify evidence, retries, skips, and cancellation."""

    def setUp(self) -> None:
        self.session = (1, 2)
        self.url = "https://example.com/live"
        self.result = QualityResult(
            True,
            MessageRequest(
                "report",
                attachments=(MessageAttachment("screenshot.png", b"test evidence"),),
            ),
            None,
            game_peak_db=-10.0,
        )
        quality_check = Mock()
        quality_check.available.return_value = True
        self.workflow = TechCheckWorkflow(
            quality_check,
            validate_url=Mock(return_value=None),
            reception_timeout_seconds=10,
            cpu_usage_limit_percent=20.0,
        )
        self.workflow.start(self.session)
        _, video = self.workflow.begin_monitor(self.session, self.url)
        assert video is not None
        self.workflow.finish_monitor(self.session, video, self.result)
        self.workflow.report_cpu_usage(self.session, 10.0)
        _, game_audio = self.workflow.begin_monitor(self.session, self.url)
        assert game_audio is not None
        self.workflow.finish_monitor(self.session, game_audio, self.result)
        self.assertEqual(self.workflow.skip(self.session), "workflow_clock_prompt")

    def test_clock_needs_new_evidence_after_rejection(self) -> None:
        self.assertEqual(
            self.workflow.confirm(self.session, True),
            "workflow_clock_prompt",
        )
        prompt, run = self.workflow.begin_screenshot(self.session)
        self.assertEqual(prompt, "workflow_screenshot_started")
        assert run is not None
        self.assertEqual(
            (run.step, run.url, run.timeout_seconds),
            ("clock", self.url, 10),
        )
        self.assertEqual(
            self.workflow.begin_screenshot(self.session),
            ("workflow_wrong_step", None),
        )
        self.assertEqual(
            self.workflow.finish_monitor(self.session, run, self.result),
            "workflow_clock_confirm",
        )
        self.assertEqual(
            self.workflow.confirm(self.session, False),
            "workflow_clock_prompt",
        )
        self.assertEqual(
            self.workflow.confirm(self.session, True),
            "workflow_clock_prompt",
        )

    def test_clock_capture_can_retry_and_image_can_be_skipped(self) -> None:
        _, first = self.workflow.begin_screenshot(self.session)
        assert first is not None
        self.assertEqual(
            self.workflow.finish_monitor(
                self.session,
                first,
                None,
                failure_message="workflow_screenshot_retry",
            ),
            "workflow_screenshot_retry",
        )
        _, retry = self.workflow.begin_screenshot(self.session)
        assert retry is not None
        self.workflow.finish_monitor(self.session, retry, self.result)
        self.assertEqual(
            self.workflow.confirm(self.session, True),
            "workflow_image_prompt",
        )
        self.assertEqual(
            self.workflow.confirm(self.session, True),
            "workflow_image_prompt",
        )
        self.assertEqual(self.workflow.skip(self.session), "workflow_image_skipped")
        self.assertEqual(self.workflow.confirm(self.session, True), "workflow_complete")

    def test_cancellation_discards_stale_screenshot(self) -> None:
        _, run = self.workflow.begin_screenshot(self.session)
        assert run is not None
        self.assertEqual(self.workflow.cancel(self.session), "workflow_cancelled")
        self.assertTrue(run.stop.is_set())
        self.workflow.start(self.session)
        self.assertIsNone(
            self.workflow.finish_monitor(self.session, run, self.result)
        )

    def test_image_confirmation_requires_successful_capture(self) -> None:
        _, clock = self.workflow.begin_screenshot(self.session)
        assert clock is not None
        self.workflow.finish_monitor(self.session, clock, self.result)
        self.workflow.confirm(self.session, True)

        _, image = self.workflow.begin_screenshot(self.session)
        assert image is not None
        self.assertEqual(image.step, "image")
        self.assertEqual(
            self.workflow.finish_monitor(
                self.session,
                image,
                QualityResult(True, MessageRequest("report"), None),
            ),
            "workflow_screenshot_retry",
        )
        self.assertEqual(
            self.workflow.confirm(self.session, True),
            "workflow_image_prompt",
        )
        _, empty_capture = self.workflow.begin_screenshot(self.session)
        assert empty_capture is not None
        empty_report = MessageRequest(
            "report",
            attachments=(MessageAttachment("screenshot.png", b""),),
        )
        self.assertEqual(
            self.workflow.finish_monitor(
                self.session,
                empty_capture,
                QualityResult(True, empty_report, None),
            ),
            "workflow_screenshot_retry",
        )
        _, retry = self.workflow.begin_screenshot(self.session)
        assert retry is not None
        self.assertEqual(
            self.workflow.finish_monitor(self.session, retry, self.result),
            "workflow_image_confirm",
        )
        self.assertEqual(
            self.workflow.confirm(self.session, True),
            "workflow_patches_prompt",
        )
