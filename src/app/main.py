"""Compose and start Tech Checker."""

from functools import partial

from app.adapters.chatbot import run_chatbot
from app.config import load_config
from app.measurement import QualityMeasurement
from app.measurement.url_policy import StreamURLPolicy
from app.use_cases.preflight import Preflight
from app.use_cases.techcheck import check_stream


def main() -> None:
    """Start the chat adapter with the stream check use cases."""
    config = load_config()
    url_policy = StreamURLPolicy(config.allowed_hostnames)
    measurement = QualityMeasurement(config.measurement, url_policy=url_policy)
    run_chatbot(
        check=partial(check_stream, validate_url=url_policy.issue),
        messages=config.messages,
        preflight=Preflight(measurement, validate_url=url_policy.issue),
    )
