"""Track the steps and outcomes of a stream tech check."""

import logging
from dataclasses import dataclass, field
from math import isfinite
from threading import Event
from time import monotonic
from typing import Literal, Protocol
from uuid import uuid4

from app.use_cases.message_request import MessageRequest
from app.use_cases.techcheck import ValidateStreamURL

logger = logging.getLogger(__name__)

type Session = tuple[int, int]
type MeasurementStep = Literal[
    "video", "game_audio", "microphone", "clock", "image",
]
type Step = Literal[
    "url", "video", "cpu", "game_audio", "microphone",
    "clock", "image", "patches",
]

_NEXT: dict[Step, Step | None] = {
    "url": "video",
    "video": "cpu",
    "cpu": "game_audio",
    "game_audio": "microphone",
    "microphone": "clock",
    "clock": "image",
    "image": "patches",
    "patches": None,
}


@dataclass
class _TechCheckSession:
    check_id: str = field(default_factory=lambda: uuid4().hex)
    step: Step = "url"
    url: str = ""
    game_peak_db: float | None = None
    screenshot_ready: bool = False


@dataclass(frozen=True)
class MonitorRun:
    """Carry the target and cancellation signal for one operation."""

    url: str
    step: MeasurementStep
    game_peak_db: float | None
    stop: Event = field(default_factory=Event)
    check_id: str | None = None
    timeout_seconds: int | None = None


@dataclass(frozen=True)
class QualityResult:
    """Carry the verdict, report, evaluation, and optional evidence."""

    passed: bool
    report: MessageRequest
    evaluation: MessageRequest | None
    game_peak_db: float | None = None


class MeasurementUnavailableError(RuntimeError):
    """Carry a logged external failure and its user-facing response."""

    def __init__(self, operation: str, *, message_id: str = "workflow_monitor_error") -> None:
        """Bind a safe operation label and a localizable response."""
        super().__init__(operation)
        self.message_id = message_id


class QualityCheck(Protocol):
    """Provide a cancellable operation for a measurement step."""

    def available(self, step: MeasurementStep) -> bool:
        """Return whether the given operation can run."""
        ...

    def measure(self, run: MonitorRun) -> QualityResult | None:
        """Run the operation and return its result unless cancelled."""
        ...


class TechCheckWorkflow:
    """Track a separate check for each participant and channel or thread."""

    def __init__(
        self,
        quality_check: QualityCheck,
        *,
        validate_url: ValidateStreamURL,
        reception_timeout_seconds: int,
        cpu_usage_limit_percent: float,
    ) -> None:
        """Bind measurement settings and the stream URL validator."""
        self._quality_check = quality_check
        self._validate_url = validate_url
        self._reception_timeout_seconds = reception_timeout_seconds
        self._cpu_usage_limit_percent = cpu_usage_limit_percent
        self._checks: dict[Session, _TechCheckSession] = {}
        self._runs: dict[Session, MonitorRun] = {}

    def start(self, session: Session) -> str:
        """Start a check at the URL entry step."""
        if session in self._checks:
            return "workflow_wrong_step"
        check = _TechCheckSession()
        self._checks[session] = check
        logger.info(
            "Tech check started: check_id=%s step=%s",
            check.check_id,
            check.step,
        )
        return "workflow_url_prompt"

    def check_id(self, session: Session) -> str | None:
        """Return the correlation ID for an active check."""
        check = self._checks.get(session)
        return check.check_id if check else None

    def submit_url(self, session: Session, url: str) -> str:
        """Validate and record the URL for the current measurement step."""
        check = self._checks.get(session)
        if check is None or check.step not in ("url", "video", "game_audio", "microphone") or session in self._runs:
            return "workflow_wrong_step"
        issue = self._validate_url(url)
        if issue is not None:
            logger.debug(
                "Stream URL rejected: check_id=%s reason=%s",
                check.check_id,
                issue,
            )
            return issue
        check.url = url
        if check.step == "url":
            return self._advance(session, check)
        logger.info("Stream URL updated: check_id=%s", check.check_id)
        return self._prompt(check.step)

    def is_monitoring(self, session: Session) -> bool:
        """Return whether this check has an active measurement."""
        return session in self._runs

    def begin_monitor(
        self,
        session: Session,
        url: str,
    ) -> tuple[str, MonitorRun | None]:
        """Require a stream URL and claim the current measurement step."""
        check = self._checks.get(session)
        if check is None or session in self._runs:
            return "workflow_wrong_step", None
        prompt = self.submit_url(session, url)
        step = check.step
        if step not in ("video", "game_audio", "microphone"):
            return prompt, None
        if prompt != self._prompt(step):
            return prompt, None
        return self._begin_run(session, check, step, "workflow_measuring")

    def begin_screenshot(
        self,
        session: Session,
    ) -> tuple[str, MonitorRun | None]:
        """Claim the clock or image capture with the saved stream URL."""
        check = self._checks.get(session)
        if check is None or session in self._runs or not check.url:
            return "workflow_wrong_step", None
        step = check.step
        if step not in ("clock", "image"):
            return "workflow_wrong_step", None
        return self._begin_run(
            session,
            check,
            step,
            "workflow_screenshot_started",
        )

    def _begin_run(
        self,
        session: Session,
        check: _TechCheckSession,
        step: MeasurementStep,
        started_message: str,
    ) -> tuple[str, MonitorRun | None]:
        if not self._quality_check.available(step):
            logger.info(
                "Measurement unavailable: check_id=%s step=%s",
                check.check_id,
                step,
            )
            return "workflow_monitor_pending", None
        timeout = (
            self._reception_timeout_seconds
            if step in ("video", "clock", "image")
            else None
        )
        run = MonitorRun(
            check.url,
            step,
            check.game_peak_db,
            check_id=check.check_id,
            timeout_seconds=timeout,
        )
        check.screenshot_ready = False
        self._runs[session] = run
        return started_message, run

    def measure(self, run: MonitorRun) -> QualityResult | None:
        """Run the injected operation outside the chat event loop."""
        logger.info(
            "Measurement started: check_id=%s step=%s",
            run.check_id,
            run.step,
        )
        started = monotonic()
        try:
            result = self._quality_check.measure(run)
        except MeasurementUnavailableError:
            raise
        except Exception as exc:
            cause = exc.__cause__
            logger.error(
                "Measurement failed: check_id=%s step=%s elapsed_ms=%.0f error_type=%s cause_type=%s",
                run.check_id,
                run.step,
                (monotonic() - started) * 1000,
                type(exc).__name__,
                type(cause).__name__ if cause else None,
            )
            raise

        outcome = "no_result"
        if run.stop.is_set():
            outcome = "cancelled"
        elif result is not None:
            outcome = "passed" if result.passed else "failed"
        logger.info(
            "Measurement finished: check_id=%s step=%s outcome=%s elapsed_ms=%.0f",
            run.check_id,
            run.step,
            outcome,
            (monotonic() - started) * 1000,
        )
        return result

    def finish_monitor(
        self,
        session: Session,
        run: MonitorRun,
        result: QualityResult | None,
        *,
        failure_message: str = "workflow_monitor_error",
    ) -> str | None:
        """Ignore stale results and advance only after a valid passing result."""
        if self._runs.get(session) is not run:
            return None
        del self._runs[session]
        check = self._checks[session]
        if result is None:
            return failure_message
        if not result.passed:
            return self._prompt(check.step)
        if check.step in ("clock", "image"):
            if not any(attachment.data for attachment in result.report.attachments):
                return "workflow_screenshot_retry"
            check.screenshot_ready = True
            return f"workflow_{check.step}_confirm"
        if check.step == "game_audio":
            peak = result.game_peak_db
            if peak is None or not isfinite(peak):
                logger.error(
                    "Missing valid game audio peak: check_id=%s",
                    check.check_id,
                )
                return "workflow_monitor_error"
            check.game_peak_db = peak
        return self._advance(session, check)

    def report_cpu_usage(
        self,
        session: Session,
        percent: float,
    ) -> tuple[str, str | None]:
        """Evaluate reported OBS CPU usage and advance when it passes."""
        check = self._checks.get(session)
        if check is None or check.step != "cpu":
            return "workflow_wrong_step", None
        if isinstance(percent, bool) or not 0 <= percent <= 100:
            return "workflow_cpu_invalid", None

        passed = percent <= self._cpu_usage_limit_percent
        logger.info(
            "OBS CPU usage reported: check_id=%s cpu_usage_percent=%s "
            "cpu_usage_limit_percent=%s outcome=%s",
            check.check_id,
            percent,
            self._cpu_usage_limit_percent,
            "passed" if passed else "failed",
        )
        if not passed:
            return "workflow_cpu_failed", None
        return "workflow_cpu_passed", self._advance(session, check)

    def confirm(self, session: Session, passed: bool) -> str:
        """Record a self-check and stay on the current step when it fails."""
        check = self._checks.get(session)
        if check is None or check.step not in ("clock", "image", "patches"):
            return "workflow_wrong_step"
        if check.step in ("clock", "image") and not check.screenshot_ready:
            return self._prompt(check.step)
        if not passed:
            check.screenshot_ready = False
            logger.info(
                "Self-check needs correction: check_id=%s step=%s",
                check.check_id,
                check.step,
            )
            return self._prompt(check.step)
        return self._advance(session, check)

    def skip(self, session: Session) -> str:
        """Skip microphone or image checks when they do not apply."""
        check = self._checks.get(session)
        if check is None or check.step not in ("microphone", "image") or session in self._runs:
            return "workflow_wrong_step"
        skipped_step = check.step
        prompt = self._advance(session, check, outcome="skipped")
        if skipped_step == "image":
            return "workflow_image_skipped"
        return prompt

    def cancel(self, session: Session) -> str:
        """Cancel the check and invalidate any outstanding operation."""
        check = self._checks.pop(session, None)
        if check is None:
            return "workflow_wrong_step"
        run = self._runs.pop(session, None)
        if run is not None:
            run.stop.set()
        logger.info(
            "Tech check cancelled: check_id=%s step=%s",
            check.check_id,
            check.step,
        )
        return "workflow_cancelled"

    def _advance(
        self,
        session: Session,
        check: _TechCheckSession,
        *,
        outcome: str = "accepted"
    ) -> str:
        step = _NEXT[check.step]
        logger.info(
            "Tech check transition: check_id=%s from_step=%s to_step=%s outcome=%s",
            check.check_id,
            check.step,
            step or "complete",
            outcome,
        )
        if step is None:
            del self._checks[session]
            return "workflow_complete"
        check.step = step
        check.screenshot_ready = False
        return self._prompt(step)

    @staticmethod
    def _prompt(step: Step) -> str:
        return f"workflow_{step}_prompt"
