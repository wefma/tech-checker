"""Validate the application YAML and the resulting Discord messages."""

import json
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from app.config import load_config


def main() -> None:
    """Validate the JSON Schema, YAML document, and bilingual message lengths."""
    directory = Path("app/config")
    schema = json.loads(
        (directory / "config-schema.json").read_text(encoding="utf-8")
    )
    config = yaml.safe_load((directory / "config.yml").read_text(encoding="utf-8"))

    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(config)
    load_config()


if __name__ == "__main__":
    main()
