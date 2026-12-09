"""Validate stream URLs before connecting to measurement sources."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from app.use_cases.techcheck import URLIssue


@dataclass(frozen=True)
class StreamURLPolicy:
    """Require an HTTPS URL whose hostname exactly matches the allowlist."""

    allowed_hostnames: frozenset[str]

    def issue(self, url: str) -> URLIssue | None:
        """Return a response key if the URL cannot be used for a check."""
        if "\\" in url or any(char.isspace() or ord(char) < 32 for char in url):
            return "invalid_stream_url"
        try:
            target = urlsplit(url)
            hostname = target.hostname
        except ValueError:
            return "invalid_stream_url"

        if (
            target.scheme != "https"
            or hostname is None
            or target.netloc.lower() not in (hostname, f"{hostname}:443")
        ):
            return "invalid_stream_url"
        if hostname not in self.allowed_hostnames:
            return "unsupported_stream_host"
        return None
