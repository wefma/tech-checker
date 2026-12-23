"""Exercise screenshot subprocess handling with a simulated pipe."""

from selectors import EVENT_READ, EVENT_WRITE, SelectorKey
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from app.measurement.ffmpeg import ScreenshotError, capture_png


class ScreenshotTest(TestCase):
    """Check the FFmpeg boundary without media fixtures or subprocesses."""

    def test_one_png_uses_only_local_pipes(self) -> None:
        png = b"\x89PNG\r\n\x1a\nmock frame"
        with (
            patch("app.measurement.ffmpeg.Popen") as popen,
            patch("app.measurement.ffmpeg.DefaultSelector") as factory,
            patch("app.measurement.ffmpeg.set_blocking"),
            patch("app.measurement.ffmpeg.read", side_effect=(png, b"")),
            patch("app.measurement.ffmpeg.write", return_value=5) as write,
        ):
            process = popen.return_value.__enter__.return_value
            process.stdin.fileno.return_value = 7
            process.stdout.fileno.return_value = 8
            process.poll.return_value = process.returncode = 0
            selector = factory.return_value.__enter__.return_value
            source = SelectorKey(7, 7, EVENT_WRITE, None)
            target = SelectorKey(8, 8, EVENT_READ, None)
            selector.get_map.side_effect = [True, True, False]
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
            with self.assertRaisesRegex(ScreenshotError, "timed out"):
                capture_png(bytearray(b"video"), Event())
            self.assertNotIn("-ss", popen.call_args.args[0])
            process.kill.assert_called_once_with()

    def test_cancel_before_launch_skips_subprocess(self) -> None:
        stop = Event()
        stop.set()
        with patch("app.measurement.ffmpeg.Popen") as popen:
            self.assertIsNone(capture_png(bytearray(b"video"), stop))
        popen.assert_not_called()
