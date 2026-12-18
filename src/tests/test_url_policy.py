"""Check stream URL validation using reserved example hostnames."""

from unittest import TestCase

from app.measurement.url_policy import StreamURLPolicy


class StreamURLPolicyTest(TestCase):
    """Verify accepted URLs and distinguish rejected hosts from bad URLs."""

    def setUp(self) -> None:
        """Allow a single example hostname for each test."""
        self.policy = StreamURLPolicy(frozenset({"example.com"}))

    def test_accepts_https_urls_for_allowed_host(self) -> None:
        for url in (
            "https://example.com/live/channel?quality=source",
            "https://EXAMPLE.COM:443/live/channel",
        ):
            with self.subTest(url=url):
                self.assertIsNone(self.policy.issue(url))

    def test_rejects_hostnames_outside_exact_allowlist(self) -> None:
        for url in (
            "https://example.net/live/channel",
            "https://stream.example.com/live/channel",
            "https://example.com.example.net/live/channel",
        ):
            with self.subTest(url=url):
                self.assertEqual(
                    self.policy.issue(url),
                    "unsupported_stream_host",
                )

    def test_rejects_invalid_stream_urls(self) -> None:
        for url in (
            "http://example.com/live/channel",
            "https:///example/channel",
            "https://example.com:444/live/channel",
            "https://viewer@example.com/live/channel",
            "https://[2001:db8::10/live/channel",
            "https://example.com/live channel",
            "https://example.com/live\nchannel",
            "https://example.com/live\\channel",
        ):
            with self.subTest(url=url):
                self.assertEqual(self.policy.issue(url), "invalid_stream_url")
