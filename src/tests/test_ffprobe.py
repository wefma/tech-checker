"""Test cancellation and process cleanup at the FFprobe boundary."""

from threading import Event
from unittest import TestCase
from unittest.mock import Mock, call, patch

from app.measurement.ffprobe import BitrateProbe, BitrateProbeError


class BitrateProbeTest(TestCase):
    """Exercise probe lifetime with mocked process pipes and polling."""

    def setUp(self) -> None:
        self.stop = Event()
        self.read_chunk = Mock(return_value=b"")
        self.popen = self.enterContext(patch("app.measurement.ffprobe.Popen"))
        self.process = self.popen.return_value.__enter__.return_value
        self.selector_context = self.enterContext(
            patch("app.measurement.ffprobe.DefaultSelector"),
        ).return_value
        self.selector = self.selector_context.__enter__.return_value
        self.selector.select.return_value = [Mock()]
        self.read = self.enterContext(
            patch("app.measurement.ffprobe.read", return_value=b""),
        )

    def test_cancellation_while_waiting_for_packets_cleans_up(self) -> None:
        """Stop polling after cancellation and release process resources."""

        self.selector.select.side_effect = self._cancel_during_poll

        with BitrateProbe(
            self.read_chunk,
            window_seconds=1,
            stop=self.stop,
        ) as probe:
            self.assertIsNone(probe.measure_window())

        self.selector.select.assert_called_once()
        self.read.assert_not_called()
        self.assert_resources_closed()

    def test_eof_before_complete_window_raises_probe_error(self) -> None:
        """Report an incomplete measurement and release process resources."""
        with self.assertRaisesRegex(BitrateProbeError, "Incomplete .* window"):
            with BitrateProbe(
                self.read_chunk,
                window_seconds=1,
                stop=self.stop,
            ) as probe:
                probe.measure_window()

        self.assert_resources_closed()

    def test_input_failure_is_reported_after_eof(self) -> None:
        """Propagate a capture read failure and release process resources."""
        read_error = OSError("capture read failed")
        self.read_chunk.side_effect = read_error
        # Allow the input worker to reach its read before returning EOF.
        self.input_read = Event()
        self.process.stdin.__exit__.side_effect = self._signal_input_closed
        self.read.side_effect = self._read_eof_after_input_closes

        with self.assertRaises(OSError) as raised:
            with BitrateProbe(
                self.read_chunk,
                window_seconds=1,
                stop=self.stop,
            ) as probe:
                probe.measure_window()

        self.assertIs(raised.exception, read_error)
        self.assert_resources_closed()

    def _cancel_during_poll(self, timeout: float) -> list[object]:
        self.stop.set()
        return []

    def _signal_input_closed(self, *exc_info: object) -> None:
        self.input_read.set()

    def _read_eof_after_input_closes(self, fd: int, size: int) -> bytes:
        self.assertTrue(self.input_read.wait(timeout=2))
        return b""

    def assert_resources_closed(self) -> None:
        """Check that cleanup kills the process before leaving its context."""
        self.selector_context.__exit__.assert_called_once()
        self.process.kill.assert_called_once_with()
        self.popen.return_value.__exit__.assert_called_once()
        self.popen.return_value.assert_has_calls(
            [call.__enter__().kill(), call.__exit__(None, None, None)]
        )
