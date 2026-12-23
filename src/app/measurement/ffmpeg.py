"""Extract PNG frames from a live stream."""

from contextlib import ExitStack
from os import read, set_blocking, write
from selectors import DefaultSelector, EVENT_READ, EVENT_WRITE
from subprocess import DEVNULL, PIPE, Popen
from threading import Event
from time import monotonic
from types import TracebackType
from typing import Self

_FFMPEG_TIMEOUT_SECONDS = 5
_READ_BYTES = 64 * 1024
_PNG_LIMIT = 8 * 1024 * 1024
_WINDOW_OUTPUT_LIMIT = 24 * 1024 * 1024
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_SCALE_FILTER = (
    "scale=w='min(1920,iw)':h='min(1080,ih)'"
    ":force_original_aspect_ratio=decrease"
)


class ScreenshotError(RuntimeError):
    """Indicate that FFmpeg did not return a usable image."""


class _ScreenshotCancelled(ScreenshotError):
    """Indicate that the caller stopped capture."""


class _ScreenshotCapture:
    """Manage one FFmpeg process and exchange data through its pipes."""

    def __init__(
        self,
        stop: Event,
        frame_count: int,
        output_limit: int,
        *,
        output_seek: tuple[str, ...] = (),
        frame_filter: str = "",
        output_timing: tuple[str, ...] = (),
    ) -> None:
        self._stop = stop
        self._frame_count = frame_count
        self._output_limit = output_limit
        self._output_seek = output_seek
        self._frame_filter = frame_filter
        self._output_timing = output_timing
        self._resources = ExitStack()
        self._output = bytearray()

    def __enter__(self) -> Self:
        """Start FFmpeg and register its nonblocking output pipe."""
        self._check_cancelled()
        try:
            with ExitStack() as startup:
                self._process = startup.enter_context(Popen(
                    [
                        "ffmpeg", "-v", "error", "-nostdin",
                        "-protocol_whitelist", "pipe",
                        "-max_alloc", "67108864",
                        "-threads", "1", "-max_pixels", "8847360",
                        "-i", "pipe:0", *self._output_seek,
                        "-map", "0:v:0", "-an", "-filter_threads", "1",
                        "-vf", self._frame_filter + _SCALE_FILTER,
                        *self._output_timing,
                        "-frames:v", str(self._frame_count), "-threads", "1",
                        "-c:v", "png", "-f", "image2pipe", "pipe:1",
                    ],
                    stdin=PIPE,
                    stdout=PIPE,
                    stderr=DEVNULL,
                ))
                startup.callback(self._kill_if_running)
                assert self._process.stdin is not None
                assert self._process.stdout is not None
                self._source = self._process.stdin.fileno()
                self._target = self._process.stdout.fileno()
                set_blocking(self._source, False)
                set_blocking(self._target, False)
                self._selector = startup.enter_context(DefaultSelector())
                self._selector.register(self._target, EVENT_READ)
                self._resources = startup.pop_all()
        except OSError as exc:
            raise ScreenshotError(
                "Could not start FFmpeg screenshot capture."
            ) from exc
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close pipes and reap FFmpeg even if the measurement aborts."""
        self._resources.__exit__(exc_type, exc_value, traceback)

    def _write_chunk(
        self,
        chunk: bytes | bytearray,
        deadline: float,
    ) -> None:
        assert self._process.stdin is not None
        if self._stop.is_set() or not chunk or self._process.stdin.closed:
            return
        pending = memoryview(chunk)
        self._selector.register(self._source, EVENT_WRITE)
        try:
            while pending and not self._stop.is_set():
                ready = self._selector.select(self._wait_seconds(deadline))
                for key, _ in ready:
                    if key.fd == self._target:
                        self._read_output()
                    else:
                        written = write(self._source, pending[:_READ_BYTES])
                        pending = pending[written:]
        except BrokenPipeError:
            # FFmpeg can stop accepting input after encoding the final frame.
            self._process.stdin.close()
        except OSError as exc:
            raise ScreenshotError(
                "Could not exchange screenshot data with FFmpeg."
            ) from exc
        finally:
            self._selector.unregister(self._source)

    def _finish(self, deadline: float) -> tuple[bytes, ...]:
        assert self._process.stdin is not None
        try:
            if not self._process.stdin.closed:
                self._process.stdin.close()
            while self._selector.get_map():
                self._check_cancelled()
                for _ in self._selector.select(self._wait_seconds(deadline)):
                    self._read_output()
            while self._process.poll() is None:
                self._check_cancelled()
                self._stop.wait(self._wait_seconds(deadline))
        except OSError as exc:
            raise ScreenshotError(
                "Could not finish reading screenshots from FFmpeg."
            ) from exc
        self._check_cancelled()
        if self._process.returncode != 0:
            raise ScreenshotError("FFmpeg could not decode the screenshots.")
        return _split_pngs(self._output, self._frame_count)

    def _read_output(self) -> None:
        block = read(self._target, _READ_BYTES)
        if not block:
            self._selector.unregister(self._target)
            return
        self._output.extend(block)
        if len(self._output) > self._output_limit:
            raise ScreenshotError("Screenshot output exceeded the size limit.")

    def _check_cancelled(self) -> None:
        if self._stop.is_set():
            raise _ScreenshotCancelled(
                "FFmpeg screenshot capture was cancelled."
            )

    def _kill_if_running(self) -> None:
        if self._process.poll() is None:
            self._process.kill()

    @staticmethod
    def _wait_seconds(deadline: float) -> float:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise ScreenshotError("FFmpeg screenshot timed out.")
        return min(remaining, 0.2)


class WindowScreenshotCapture(_ScreenshotCapture):
    """Capture one PNG per media-time window from a continuous input pipe."""

    def __init__(
        self,
        window_seconds: int,
        window_count: int,
        stop: Event,
    ) -> None:
        seconds = window_seconds
        offset = min(5, seconds / 2)
        # prev_selected_t advances only for frames emitted by select.
        select = (
            f"lt(t,{seconds * window_count})"
            f"*gte(mod(t,{seconds}),{offset})"
            f"*(isnan(prev_selected_t)+gt(floor(t/{seconds}),"
            f"floor(prev_selected_t/{seconds})))"
        )
        super().__init__(
            stop,
            window_count,
            min(window_count * _PNG_LIMIT, _WINDOW_OUTPUT_LIMIT),
            frame_filter=f"setpts=PTS-STARTPTS,select='{select}',",
            output_timing=("-fps_mode", "passthrough"),
        )

    def write_chunk(self, chunk: bytes) -> None:
        """Send stream bytes while draining any PNG output."""
        self._write_chunk(chunk, monotonic() + _FFMPEG_TIMEOUT_SECONDS)

    def finish(self) -> tuple[bytes, ...]:
        """Flush the decoder and require one complete PNG for every window."""
        return self._finish(monotonic() + _FFMPEG_TIMEOUT_SECONDS)


def _split_pngs(output: bytearray, count: int) -> tuple[bytes, ...]:
    frames: list[bytes] = []
    start = 0
    while start < len(output):
        if len(frames) == count or not output.startswith(
            _PNG_SIGNATURE, start
        ):
            raise ScreenshotError(
                "FFmpeg returned unexpected screenshot data."
            )
        cursor = start + len(_PNG_SIGNATURE)
        # A PNG chunk has a four-byte length, type, payload, and CRC.
        while cursor + 12 <= len(output):
            size = int.from_bytes(output[cursor:cursor + 4], "big")
            chunk_type = output[cursor + 4:cursor + 8]
            cursor += size + 12
            if cursor - start > _PNG_LIMIT:
                raise ScreenshotError("Screenshot exceeded the size limit.")
            if cursor > len(output):
                break
            if chunk_type == b"IEND" and size == 0:
                frames.append(bytes(memoryview(output)[start:cursor]))
                start = cursor
                break
        else:
            raise ScreenshotError("FFmpeg returned an incomplete screenshot.")
        if start != cursor:
            raise ScreenshotError("FFmpeg returned an incomplete screenshot.")
    if len(frames) != count:
        raise ScreenshotError(
            f"FFmpeg returned {len(frames)} PNG frames, expected {count}."
        )
    return tuple(frames)


def capture_png(
    media: bytearray,
    stop: Event,
    *,
    delay_seconds: int = 0,
) -> bytes | None:
    """Decode the first frame at or after the offset, or None on cancellation."""
    if stop.is_set():
        return None
    if not media:
        raise ScreenshotError("No media available for screenshot.")

    # Output seeking decodes and discards early frames on the input pipe.
    output_seek = ("-ss", str(delay_seconds)) if delay_seconds else ()
    try:
        with _ScreenshotCapture(
            stop,
            frame_count=1,
            output_limit=_PNG_LIMIT,
            output_seek=output_seek,
        ) as capture:
            deadline = monotonic() + _FFMPEG_TIMEOUT_SECONDS
            capture._write_chunk(media, deadline)
            return capture._finish(deadline)[0]
    except _ScreenshotCancelled:
        return None
