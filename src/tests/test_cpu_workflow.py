"""Verify the workflow for reporting OBS CPU usage."""

from math import inf, nan
from unittest import TestCase
from unittest.mock import Mock

from app.use_cases.message_request import MessageRequest
from app.use_cases.techcheck_workflow import QualityResult, TechCheckWorkflow


class CPUWorkflowTest(TestCase):
    """Exercise CPU reporting with a fixed limit and mock measurement."""

    def setUp(self) -> None:
        self.session = (1, 2)
        self.quality_check = Mock()
        self.quality_check.available.return_value = True
        self.workflow = TechCheckWorkflow(
            self.quality_check,
            validate_url=Mock(return_value=None),
            reception_timeout_seconds=10,
            cpu_usage_limit_percent=25.5,
        )

    def start_cpu_step(self) -> None:
        """Complete stream reception with a fixed passing result."""
        self.workflow.start(self.session)
        _, run = self.workflow.begin_monitor(
            self.session,
            "https://example.com/live",
        )
        assert run is not None
        result = QualityResult(True, MessageRequest("report"), None)
        self.assertEqual(
            self.workflow.finish_monitor(self.session, run, result),
            "workflow_cpu_prompt",
        )

    def test_usage_at_or_below_limit_advances(self) -> None:
        for percent in (0.0, 25.25, 25.5):
            with self.subTest(percent=percent):
                self.start_cpu_step()
                self.assertEqual(
                    self.workflow.report_cpu_usage(self.session, percent),
                    ("workflow_cpu_passed", "workflow_game_audio_prompt"),
                )
                self.workflow.cancel(self.session)

    def test_usage_above_limit_stays_on_cpu_until_passing_retry(self) -> None:
        self.start_cpu_step()
        with self.assertLogs("app.use_cases.techcheck_workflow") as logs:
            self.assertEqual(
                self.workflow.report_cpu_usage(self.session, 25.51),
                ("workflow_cpu_failed", None),
            )
        self.assertIn(
            f"check_id={self.workflow.check_id(self.session)} "
            "cpu_usage_percent=25.51 cpu_usage_limit_percent=25.5 outcome=failed",
            logs.output[0],
        )
        self.assertEqual(
            self.workflow.report_cpu_usage(self.session, 100.0),
            ("workflow_cpu_failed", None),
        )
        self.assertEqual(
            self.workflow.report_cpu_usage(self.session, 25.5),
            ("workflow_cpu_passed", "workflow_game_audio_prompt"),
        )

    def test_invalid_usage_leaves_cpu_step_available(self) -> None:
        self.start_cpu_step()
        for percent in (-0.01, 100.01, nan, inf, -inf, True, False):
            with self.subTest(percent=percent):
                self.assertEqual(
                    self.workflow.report_cpu_usage(self.session, percent),
                    ("workflow_cpu_invalid", None),
                )
        self.assertEqual(
            self.workflow.report_cpu_usage(self.session, 20.0),
            ("workflow_cpu_passed", "workflow_game_audio_prompt"),
        )

    def test_only_cpu_step_accepts_usage_reports(self) -> None:
        self.assertEqual(
            self.workflow.report_cpu_usage(self.session, 20.0),
            ("workflow_wrong_step", None),
        )
        self.workflow.start(self.session)
        self.assertEqual(
            self.workflow.report_cpu_usage(self.session, 20.0),
            ("workflow_wrong_step", None),
        )
        self.workflow.cancel(self.session)
        self.start_cpu_step()
        self.workflow.report_cpu_usage(self.session, 20.0)
        self.assertEqual(
            self.workflow.report_cpu_usage(self.session, 20.0),
            ("workflow_wrong_step", None),
        )

    def test_boolean_confirmation_cannot_advance_cpu_step(self) -> None:
        self.start_cpu_step()
        for passed in (True, False):
            with self.subTest(passed=passed):
                self.assertEqual(
                    self.workflow.confirm(self.session, passed),
                    "workflow_wrong_step",
                )
        self.assertEqual(
            self.workflow.report_cpu_usage(self.session, 20.0),
            ("workflow_cpu_passed", "workflow_game_audio_prompt"),
        )
