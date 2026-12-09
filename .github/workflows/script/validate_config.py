"""Validate the application YAML and the resulting Discord messages."""

from app.adapters.chatbot.message import MessageSettings
from app.config import load_config
from app.measurement.settings import MeasurementSettings


def main() -> None:
    """Validate the JSON Schema, YAML document, and adapter settings."""
    settings = load_config()
    MeasurementSettings.from_config(settings)
    MessageSettings.from_config(settings)


if __name__ == "__main__":
    main()
