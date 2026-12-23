"""Extract one PNG frame from a bounded sample of a live stream."""

from os import read, set_blocking, write
from selectors import DefaultSelector, EVENT_READ, EVENT_WRITE
from subprocess import DEVNULL, PIPE, Popen
from threading import Event
from time import monotonic

_FFMPEG_TIMEOUT_SECONDS = 5
_READ_BYTES = 64 * 1024
_PNG_LIMIT = 8 * 1024 * 1024
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class ScreenshotError(RuntimeError):
    """Indicate that FFmpeg did not return a usable image."""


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
    output_seek = ["-ss", str(delay_seconds)] if delay_seconds else []
    with Popen(
        [
            "ffmpeg", "-v", "error", "-nostdin",
            "-protocol_whitelist", "pipe",
            "-max_alloc", "67108864",
            "-threads", "1", "-max_pixels", "8847360", "-i", "pipe:0",
            *output_seek,
            "-map", "0:v:0", "-frames:v", "1", "-an",
            "-filter_threads", "1",
            "-vf", "scale=w='min(1920,iw)':h='min(1080,ih)'"
            ":force_original_aspect_ratio=decrease",
            "-threads", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1",
        ],
        stdin=PIPE,
        stdout=PIPE,
        stderr=DEVNULL,
    ) as process:
        try:
            assert process.stdin is not None and process.stdout is not None
            source = process.stdin.fileno()
            target = process.stdout.fileno()
            set_blocking(source, False)
            set_blocking(target, False)
            deadline = monotonic() + _FFMPEG_TIMEOUT_SECONDS
            pending = memoryview(media)
            png = bytearray()
            with DefaultSelector() as selector:
                selector.register(source, EVENT_WRITE)
                selector.register(target, EVENT_READ)
                while not stop.is_set():
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise ScreenshotError("FFmpeg screenshot timed out.")
                    if not selector.get_map():
                        if process.poll() is not None:
                            break
                        stop.wait(min(remaining, 0.2))
                        continue
                    for key, _ in selector.select(min(remaining, 0.2)):
                        if key.fd == source:
                            try:
                                pending = pending[write(source, pending[:_READ_BYTES]):]
                            except BrokenPipeError:
                                pending = pending[:0]
                            if not pending:
                                selector.unregister(source)
                                process.stdin.close()
                        else:
                            block = read(target, _READ_BYTES)
                            if not block:
                                selector.unregister(target)
                            png.extend(block)
                            if len(png) > _PNG_LIMIT:
                                raise ScreenshotError("Screenshot exceeded the size limit.")
            if stop.is_set():
                return None
            if process.returncode != 0 or not png.startswith(_PNG_SIGNATURE):
                raise ScreenshotError("FFmpeg did not return a PNG screenshot.")
            return bytes(png)
        finally:
            if process.poll() is None:
                process.kill()
