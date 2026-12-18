"""Test the configuration boundary for stream measurement."""

import unittest

from app.measurement.settings import MeasurementSettings


class MeasurementSettingsTests(unittest.TestCase):
    """Verify the configured maximum read wait."""

    def test_sets_configured_maximum_read_wait(self) -> None:
        for seconds in (1, 8):
            with self.subTest(seconds=seconds):
                settings = MeasurementSettings.from_config(self._config(seconds))
                self.assertEqual(
                    settings.quality_thresholds.stream_read_wait_limit_seconds,
                    seconds,
                )

    def test_rejects_invalid_maximum_read_wait(self) -> None:
        for value in (0, -1, 1.5, True, "5", None):
            with self.subTest(value=value):
                with self.assertRaisesRegex(
                    SystemExit,
                    r"measurement\.reception\.stream_read_wait_limit_seconds "
                    r"must be a positive integer",
                ):
                    MeasurementSettings.from_config(self._config(value))

    @staticmethod
    def _config(stream_read_wait_limit_seconds: object) -> dict[str, object]:
        return {
            "measurement": {
                "window": {"seconds": 5, "count": 3},
                "allowed_hostnames": ("stream.example",),
                "reception": {
                    "timeout_seconds": 20,
                    "stream_read_wait_limit_seconds": stream_read_wait_limit_seconds,
                },
                "video": {"bitrate": {"threshold_kbps": 3000}},
                "audio": {"bitrate": {"threshold_kbps": 128}},
            },
        }
