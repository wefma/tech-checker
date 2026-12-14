"""Measure the bitrate of encoded audio and video packets from a live stream."""

from collections.abc import Callable, Generator, Iterable
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from os import read
from selectors import DefaultSelector, EVENT_READ
from subprocess import DEVNULL, PIPE, Popen
from threading import Event
from types import TracebackType
from typing import IO

_READ_CHUNK_BYTES = 64 * 1024
_CANCEL_POLL_SECONDS = 0.2
_STREAM_TYPES = ("video", "audio")


class _PacketField(StrEnum):
    CODEC_TYPE = "codec_type"
    STREAM_INDEX = "stream_index"
    DTS_TIME = "dts_time"
    PTS_TIME = "pts_time"
    DURATION_TIME = "duration_time"
    SIZE = "size"


@dataclass(frozen=True)
class WindowBitrates:
    """Hold the encoded byte counts for one measurement window."""

    video_bytes: int
    audio_bytes: int


class BitrateProbeError(RuntimeError):
    """Indicate that the probe could not measure both tracks."""


class BitrateProbe:
    """Keep one FFprobe process and its packet state across measurement windows."""

    def __init__(
        self,
        read_chunk: Callable[[int], bytes],
        *,
        window_seconds: int,
        stop: Event,
    ) -> None:
        self._read_chunk = read_chunk
        self._seconds = window_seconds
        self._stop = stop
        self._finished = Event()
        self._resources = ExitStack()

    def __enter__(self) -> BitrateProbe:
        with ExitStack() as resources:
            executor = resources.enter_context(ThreadPoolExecutor(max_workers=1))
            process = resources.enter_context(Popen(
                [
                    "ffprobe",
                    "-v", "error",
                    "-protocol_whitelist", "pipe",
                    "-show_packets",
                    "-show_entries",
                    "packet=" + ",".join(_PacketField),
                    "-of", "compact=p=0:nk=0",
                    "pipe:0",
                ],
                stdin=PIPE,
                stdout=PIPE,
                stderr=DEVNULL,
            ))
            # Kill the process before waiting for its input writer to finish.
            resources.callback(process.kill)
            resources.callback(self._finished.set)
            assert process.stdin is not None and process.stdout is not None
            self._packets = _packet_lines(process.stdout, self._stop)
            resources.callback(self._packets.close)
            self._windows = FFprobeWindowAggregator(self._packets, self._seconds)
            self._sender = executor.submit(self._feed, process.stdin)
            self._resources = resources.pop_all()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._resources.close()
        if exc is None and not self._stop.is_set():
            self._sender.result()

    def measure_window(self) -> WindowBitrates | None:
        """Return the next full packet window, or None on cancellation."""
        if self._stop.is_set():
            return None
        try:
            return self._windows.measure_window()
        except BitrateProbeError:
            if self._stop.is_set():
                return None
            # EOF may be the result of a Streamlink read failure.
            self._resources.close()
            self._sender.result()
            raise

    def _feed(self, stdin: IO[bytes]) -> None:
        try:
            with stdin:
                while not self._stop.is_set() and not self._finished.is_set():
                    chunk = self._read_chunk(_READ_CHUNK_BYTES)
                    if not chunk or self._stop.is_set() or self._finished.is_set():
                        return
                    stdin.write(chunk)
        except BrokenPipeError as exc:
            if not self._stop.is_set() and not self._finished.is_set():
                raise BitrateProbeError("FFprobe stopped reading the capture.") from exc


def _packet_lines(stdout: IO[bytes], stop: Event) -> Generator[str]:
    pending = b""
    with DefaultSelector() as selector:
        selector.register(stdout, EVENT_READ)
        while not stop.is_set():
            if not selector.select(_CANCEL_POLL_SECONDS):
                continue
            data = read(stdout.fileno(), _READ_CHUNK_BYTES)
            if not data:
                if pending:
                    yield pending.decode("ascii", errors="replace")
                return
            *lines, pending = (pending + data).split(b"\n")
            for line in lines:
                yield line.decode("ascii", errors="replace")


class FFprobeWindowAggregator:
    """Group FFprobe output by time window and retain later window totals."""

    def __init__(self, lines: Iterable[str], window_seconds: int) -> None:
        self._lines = iter(lines)
        self._seconds = window_seconds
        self._index = 0
        self._tracks: dict[str, str] = {}
        self._totals: dict[int, dict[str, int]] = {}
        self._latest: dict[str, Decimal] = {}
        self._origin: Decimal | None = None

    def measure_window(self) -> WindowBitrates:
        """Consume packets until both tracks cover the next window."""
        deadline = (self._index + 1) * self._seconds
        while any(self._latest.get(track, 0) < deadline for track in _STREAM_TYPES):
            line = next(self._lines, None)
            if line is None:
                raise BitrateProbeError("Incomplete video or audio measurement window.")
            self._record_output_line(line)

        totals = self._totals.pop(self._index, {})
        self._index += 1
        if not all(totals.get(track, 0) for track in _STREAM_TYPES):
            raise BitrateProbeError("Incomplete video or audio measurement window.")
        return WindowBitrates(totals["video"], totals["audio"])

    def _record_output_line(self, line: str) -> None:
        fields = dict(part.split("=", 1) for part in line.split("|") if "=" in part)
        kind = fields.get(_PacketField.CODEC_TYPE)
        stream_index = fields.get(_PacketField.STREAM_INDEX)
        if kind is None or kind not in _STREAM_TYPES or stream_index is None:
            return

        try:
            dts = fields.get(_PacketField.DTS_TIME, "N/A")
            timestamp = Decimal(
                fields[_PacketField.PTS_TIME] if dts == "N/A" else dts
            )
            size = int(fields[_PacketField.SIZE])
            packet_duration = fields.get(_PacketField.DURATION_TIME, "N/A")
            packet_seconds = Decimal(0 if packet_duration == "N/A" else packet_duration)
        except (InvalidOperation, KeyError, ValueError):
            return
        if not timestamp.is_finite() or not packet_seconds.is_finite() or size <= 0:
            return
        if self._tracks.setdefault(kind, stream_index) != stream_index:
            return
        if self._origin is None:
            self._origin = timestamp
        elapsed = timestamp - self._origin
        if elapsed < 0:
            return

        self._latest[kind] = max(
            self._latest.get(kind, Decimal(0)),
            elapsed + max(0, packet_seconds),
        )
        index = int(elapsed // self._seconds)
        if index >= self._index:
            totals = self._totals.setdefault(index, {})
            totals[kind] = totals.get(kind, 0) + size
