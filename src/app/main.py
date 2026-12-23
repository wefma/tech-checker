"""Compose and start Tech Checker."""

import logging
from functools import partial

from app.adapters.chatbot import run_chatbot
from app.adapters.chatbot.message import MessageSettings
from app.config import load_config
from app.measurement import QualityMeasurement
from app.measurement.settings import MeasurementSettings
from app.use_cases.techcheck import check_stream
from app.use_cases.techcheck_settings import TechCheckSettings
from app.use_cases.techcheck_workflow import TechCheckWorkflow


logger = logging.getLogger(__name__)


def main() -> None:
    """Start the chat adapter with the stream check use cases."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        config = load_config()
        settings = MeasurementSettings.from_config(config)
        messages = MessageSettings.from_config(config)
        workflow_settings = TechCheckSettings.from_config(config)
    except SystemExit:
        logger.error("Tech Checker configuration validation failed.")
        raise
    logger.info("Validated Tech Checker configuration.")

    measurement = QualityMeasurement(
        settings.plan,
        url_policy=settings.url_policy,
        thresholds=settings.quality_thresholds,
    )
    validate_url = settings.url_policy.issue
    run_chatbot(
        check=partial(check_stream, validate_url=validate_url),
        messages=messages,
        workflow=TechCheckWorkflow(
            measurement,
            validate_url=validate_url,
            reception_timeout_seconds=settings.reception_timeout_seconds,
            cpu_usage_limit_percent=workflow_settings.cpu_usage_limit_percent,
        ),
    )
