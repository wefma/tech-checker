"""Read application YAML as immutable configuration data."""

import json
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError


def load_config() -> frozendict[str, Any]:
    """Validate YAML against the bundled schema and freeze it recursively."""
    path = Path(__file__).with_name("config.yml")
    try:
        with path.open(encoding="utf-8") as config_file:
            config = yaml.safe_load(config_file)
        schema_path = path.with_name("config-schema.json")
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema).validate(config)
        return _freeze_recursively(config)
    except (SchemaError, ValidationError) as exc:
        raise SystemExit(f"Invalid app configuration in {path.name}: {exc.message}") from exc
    except (OSError, yaml.YAMLError, TypeError, ValueError, RecursionError) as exc:
        raise SystemExit(f"Invalid app configuration in {path.name}: {exc}") from exc


def _freeze_recursively(value: Any) -> Any:
    if isinstance(value, dict):
        return frozendict(**{key: _freeze_recursively(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_recursively(item) for item in value)
    if isinstance(value, set):
        return frozenset(value)
    return value
