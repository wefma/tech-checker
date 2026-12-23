"""Exercise screenshot subprocess handling with a simulated pipe."""

from pathlib import Path
from selectors import EVENT_READ, EVENT_WRITE, SelectorKey
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from app.measurement.ffmpeg import (
    ScreenshotError,
    WindowScreenshotCapture,
    capture_png,
)


class ScreenshotTest(TestCase):
    """Check the FFmpeg boundary without media fixtures or subprocesses."""

    def test_one_png_uses_only_local_pipes(self) -> None:
        png = (Path(__file__).parent / "binaries" / "test.png").read_bytes()
        with (
            patch("app.measurement.ffmpeg.Popen") as popen,
            patch("app.measurement.ffmpeg.DefaultSelector") as factory,
            patch("app.measurement.ffmpeg.set_blocking"),
            patch("app.measurement.ffmpeg.read", side_effect=(png, b"")),
            patch("app.measurement.ffmpeg.write", return_value=5) as write,
        ):
            process = popen.return_value.__enter__.return_value
            process.stdin.closed = False
            process.stdin.fileno.return_value = 7
            process.stdout.fileno.return_value = 8
            process.poll.return_value = process.returncode = 0
            selector = factory.return_value.__enter__.return_value
            source = SelectorKey(7, 7, EVENT_WRITE, None)
            target = SelectorKey(8, 8, EVENT_READ, None)
            selector.get_map.side_effect = [True, False]
            selector.select.side_effect = [
                [(source, EVENT_WRITE), (target, EVENT_READ)],
                [(target, EVENT_READ)],
            ]

            self.assertEqual(
                capture_png(bytearray(b"video"), Event(), delay_seconds=5), png
            )

            command = popen.call_args.args[0]
            self.assertEqual(command[command.index("-protocol_whitelist") + 1], "pipe")
            input_index = command.index("-i")
            self.assertEqual(command[input_index + 1:input_index + 4], [
                "pipe:0", "-ss", "5",
            ])
            self.assertEqual(command[command.index("-frames:v") + 1], "1")
            self.assertEqual(command[-1], "pipe:1")
            self.assertEqual(bytes(write.call_args.args[1]), b"video")
            process.stdin.close.assert_called_once_with()

    def test_timeout_kills_subprocess(self) -> None:
        with (
            patch("app.measurement.ffmpeg.Popen") as popen,
            patch("app.measurement.ffmpeg.DefaultSelector"),
            patch("app.measurement.ffmpeg.set_blocking"),
            patch("app.measurement.ffmpeg.monotonic", side_effect=(0.0, 5.0)),
        ):
            process = popen.return_value.__enter__.return_value
            process.poll.return_value = None
            process.stdin.closed = False
            with self.assertRaisesRegex(ScreenshotError, "timed out"):
                capture_png(bytearray(b"video"), Event())
            self.assertNotIn("-ss", popen.call_args.args[0])
            process.kill.assert_called_once_with()

    def test_rejects_incomplete_png(self) -> None:
        png = (Path(__file__).parent / "binaries" / "test.png").read_bytes()
        with (
            patch("app.measurement.ffmpeg.Popen") as popen,
            patch("app.measurement.ffmpeg.DefaultSelector") as factory,
            patch("app.measurement.ffmpeg.set_blocking"),
            patch("app.measurement.ffmpeg.read", side_effect=(png[:-1], b"")),
            patch("app.measurement.ffmpeg.write", side_effect=BrokenPipeError),
        ):
            process = popen.return_value.__enter__.return_value
            process.stdin.closed = False
            process.stdin.fileno.return_value = 7
            process.stdout.fileno.return_value = 8
            process.poll.return_value = process.returncode = 0
            selector = factory.return_value.__enter__.return_value
            source = SelectorKey(7, 7, EVENT_WRITE, None)
            target = SelectorKey(8, 8, EVENT_READ, None)
            selector.get_map.side_effect = [True, True, False]
            selector.select.side_effect = [
                [(source, EVENT_WRITE)],
                [(target, EVENT_READ)],
                [(target, EVENT_READ)],
            ]
            with self.assertRaisesRegex(ScreenshotError, "incomplete"):
                capture_png(bytearray(b"video"), Event())

    def test_cancel_during_capture_kills_ffmpeg(self) -> None:
        stop = Event()
        with (
            patch("app.measurement.ffmpeg.Popen") as popen,
            patch("app.measurement.ffmpeg.DefaultSelector") as factory,
            patch("app.measurement.ffmpeg.set_blocking"),
        ):
            process = popen.return_value.__enter__.return_value
            process.stdin.closed = False
            process.poll.return_value = None
            selector = factory.return_value.__enter__.return_value

            def cancel(_: float) -> list[tuple[SelectorKey, int]]:
                stop.set()
                return []

            selector.select.side_effect = cancel
            self.assertIsNone(capture_png(bytearray(b"video"), stop))
            process.kill.assert_called_once_with()

    def test_cancel_before_launch_skips_subprocess(self) -> None:
        stop = Event()
        stop.set()
        with patch("app.measurement.ffmpeg.Popen") as popen:
            self.assertIsNone(capture_png(bytearray(b"video"), stop))
        popen.assert_not_called()


class WindowScreenshotTest(TestCase):
    """Check streamed screenshot output with simulated FFmpeg pipes."""

    def test_splits_concatenated_pngs_across_pipe_reads(self) -> None:
        png = (Path(__file__).parent / "binaries" / "test.png").read_bytes()
        frames = self._capture(2, (png[:17], png[17:] + png))
        self.assertEqual(frames, (png, png))

    def test_rejects_missing_window(self) -> None:
        png = (Path(__file__).parent / "binaries" / "test.png").read_bytes()
        with self.assertRaisesRegex(
            ScreenshotError, "expected 2"
        ):
            self._capture(2, (png,))

    def test_rejects_oversized_combined_output(self) -> None:
        with (
            patch("app.measurement.ffmpeg._WINDOW_OUTPUT_LIMIT", 5),
            self.assertRaisesRegex(ScreenshotError, "exceeded the size limit"),
        ):
            self._capture(2, (b"abc", b"def"))

    def test_translates_read_error_after_input_closes(self) -> None:
        with self.assertRaisesRegex(ScreenshotError, "finish reading"):
            self._capture(2, (OSError(),))

    def test_cancellation_with_open_pipes_kills_ffmpeg(self) -> None:
        stop = Event()
        with (
            patch("app.measurement.ffmpeg.Popen") as popen,
            patch("app.measurement.ffmpeg.DefaultSelector"),
            patch("app.measurement.ffmpeg.set_blocking"),
        ):
            process = popen.return_value.__enter__.return_value
            process.poll.return_value = None
            with self.assertRaisesRegex(ScreenshotError, "cancelled"):
                with WindowScreenshotCapture(8, 2, stop) as capture:
                    stop.set()
                    capture.finish()
            process.kill.assert_called_once_with()

    def _capture(
        self, count: int, blocks: tuple[bytes | OSError, ...]
    ) -> tuple[bytes, ...]:
        with (
            patch("app.measurement.ffmpeg.Popen") as popen,
            patch("app.measurement.ffmpeg.DefaultSelector") as factory,
            patch("app.measurement.ffmpeg.set_blocking"),
            patch("app.measurement.ffmpeg.read", side_effect=(*blocks, b"")),
            patch("app.measurement.ffmpeg.write", side_effect=BrokenPipeError),
        ):
            process = popen.return_value.__enter__.return_value
            process.stdin.fileno.return_value = 7
            process.stdin.closed = False
            process.stdout.fileno.return_value = 8
            process.poll.return_value = process.returncode = 0
            selector = factory.return_value.__enter__.return_value
            source = SelectorKey(7, 7, EVENT_WRITE, None)
            target = SelectorKey(8, 8, EVENT_READ, None)
            reads = len(blocks) + 1
            selector.get_map.side_effect = [True] * reads + [False]
            selector.select.side_effect = (
                [[(source, EVENT_WRITE)]] + [[(target, EVENT_READ)]] * reads
            )
            with WindowScreenshotCapture(8, count, Event()) as capture:
                command = popen.call_args.args[0]
                self.assertEqual(
                    command[command.index("-fps_mode") + 1], "passthrough"
                )
                self.assertEqual(
                    command[command.index("-frames:v") + 1], str(count)
                )
                capture.write_chunk(b"sample")
                return capture.finish()
