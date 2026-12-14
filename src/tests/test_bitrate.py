"""Check bitrate arithmetic without an external service or binary."""

from unittest import TestCase

from app.measurement.ffprobe import BitrateProbeError, FFprobeWindowAggregator, WindowBitrates


class BitrateTest(TestCase):
    """Verify time windows, stream selection, and missing audio behavior."""

    def test_uses_packet_sizes_in_each_window(self) -> None:
        packets = [
            "codec_type=video|stream_index=0|dts_time=5|pts_time=5.1|duration_time=1|size=250000",
            "codec_type=video|stream_index=0|dts_time=6|duration_time=1|size=450000",
            "codec_type=audio|stream_index=1|dts_time=N/A|pts_time=5|duration_time=1|size=10000",
            "codec_type=audio|stream_index=2|dts_time=5|duration_time=1|size=90000",
            "codec_type=audio|stream_index=1|dts_time=6|duration_time=1|size=22000",
        ]
        windows = FFprobeWindowAggregator(packets, window_seconds=1)
        self.assertEqual(windows.measure_window(), WindowBitrates(250000, 10000))
        self.assertEqual(windows.measure_window(), WindowBitrates(450000, 22000))

    def test_missing_audio_data_cannot_pass(self) -> None:
        packets = [
            "codec_type=video|stream_index=0|dts_time=5|duration_time=1|size=250000",
            "codec_type=audio|stream_index=1|dts_time=5|duration_time=1|size=10000",
            "codec_type=video|stream_index=0|dts_time=6|duration_time=1|size=450000",
        ]
        windows = FFprobeWindowAggregator(packets, window_seconds=1)
        self.assertEqual(windows.measure_window(), WindowBitrates(250000, 10000))
        with self.assertRaises(BitrateProbeError):
            windows.measure_window()
