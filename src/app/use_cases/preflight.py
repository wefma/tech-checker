"""Define and run the stream preflight workflow."""

from dataclasses import dataclass, field
from threading import Event as StopSignal
from typing import Literal, Protocol

from app.use_cases.techcheck import ValidateStreamURL

type Session = tuple[int, int]
type State = Literal["ready", "waiting_for_game", "measuring", "waiting_for_cpu"]
type Event = Literal[
    "start", "monitor", "monitor_passed", "monitor_failed",
    "monitor_error", "cpu_passed", "cpu_failed", "cancel",
]

TRANSITIONS: dict[tuple[State, Event], tuple[State, str]] = {
    ("waiting_for_game", "cancel"): ("ready", "preflight_cancelled"),
    ("measuring", "cancel"): ("ready", "preflight_cancelled"),
    ("waiting_for_cpu", "cancel"): ("ready", "preflight_cancelled"),
    ("ready", "start"): ("waiting_for_game", "preflight_start"),
    ("waiting_for_game", "monitor"): ("measuring", "preflight_measuring"),
    ("measuring", "monitor_passed"): ("waiting_for_cpu", "preflight_cpu_prompt"),
    ("measuring", "monitor_failed"): ("waiting_for_game", "preflight_monitor_failed"),
    ("measuring", "monitor_error"): ("waiting_for_game", "preflight_monitor_error"),
    ("waiting_for_cpu", "cpu_passed"): ("ready", "preflight_complete"),
    ("waiting_for_cpu", "cpu_failed"): ("waiting_for_cpu", "preflight_cpu_failed"),
}


@dataclass(frozen=True)
class MonitorRun:
    """Carry the input URL and cancellation signal for a single monitor run."""

    url: str
    stop: StopSignal = field(default_factory=StopSignal)


@dataclass(frozen=True)
class QualityResult:
    """Carry a quality verdict and the details to report."""

    passed: bool
    details: str


class QualityCheck(Protocol):
    """Provide the preflight with availability and a cancellable pass check."""

    @property
    def available(self) -> bool:
        """Report whether the quality check can run."""
        ...

    def measure(self, url: str, stop: StopSignal) -> QualityResult:
        """Run the quality check and return its verdict and details."""
        ...


class Preflight:
    """Track each user's preflight in a chat channel or thread."""

    def __init__(
        self,
        quality_check: QualityCheck,
        *,
        validate_url: ValidateStreamURL,
        cpu_limit: float | None = None,
    ) -> None:
        """Bind the quality check and optional CPU reporting limit."""
        self._quality_check = quality_check
        self._validate_url = validate_url
        self._cpu_limit = cpu_limit
        self._states: dict[Session, State] = {}
        self._urls: dict[Session, str] = {}
        self._monitors: dict[Session, MonitorRun] = {}

    def start(self, session: Session, url: str) -> str:
        """Start preflight with the URL used by this session's monitor runs."""
        issue = self._validate_url(url)
        if issue is not None:
            return issue
        message = self._advance(session, "start")
        if message == "preflight_start":
            self._urls[session] = url
        return message

    def cancel(self, session: Session) -> str:
        """Cancel the active session and discard its stream URL."""
        return self._advance(session, "cancel")

    def _advance(self, session: Session, event: Event) -> str:
        transition = TRANSITIONS.get((self._states.get(session, "ready"), event))
        if transition is None:
            return "preflight_wrong_step"
        state, message = transition
        if state == "ready":
            self._states.pop(session, None)
            self._urls.pop(session, None)
            run = self._monitors.pop(session, None)
            if run is not None:
                run.stop.set()
        else:
            self._states[session] = state
        return message

    def begin_monitor(self, session: Session) -> tuple[str, MonitorRun | None]:
        """Reserve the session and snapshot its URL for this measurement."""
        if self._states.get(session) != "waiting_for_game":
            return "preflight_wrong_step", None
        if not self._quality_check.available:
            return "preflight_monitor_pending", None
        run = MonitorRun(self._urls[session])
        self._monitors[session] = run
        return self._advance(session, "monitor"), run

    def finish_monitor(
        self,
        session: Session,
        run: MonitorRun,
        result: QualityResult | None,
    ) -> str | None:
        """Apply the result only while this measurement still owns the session."""
        if self._monitors.get(session) is not run:
            return None
        del self._monitors[session]
        run.stop.set()
        if result is None:
            return self._advance(session, "monitor_error")
        event = "monitor_passed" if result.passed else "monitor_failed"
        return self._advance(session, event)

    def measure(self, run: MonitorRun) -> QualityResult:
        """Run the injected quality check for the active measurement."""
        return self._quality_check.measure(run.url, run.stop)

    def submit_cpu(self, session: Session, percent: float) -> str:
        """Compare the reported CPU percentage when the monitor has passed."""
        if self._states.get(session) != "waiting_for_cpu":
            return "preflight_wrong_step"
        if not 0 <= percent <= 100:
            return "preflight_cpu_invalid"
        limit = self._cpu_limit
        if limit is None:
            return "preflight_cpu_pending"
        event = "cpu_passed" if percent <= limit else "cpu_failed"
        return self._advance(session, event)
