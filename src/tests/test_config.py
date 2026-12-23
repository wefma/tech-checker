"""Test YAML loading and validation with the bundled schema."""

import shutil
from collections.abc import MutableMapping
from operator import setitem
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest import TestCase
from unittest.mock import patch

import yaml
from jsonschema.exceptions import ValidationError

from app import config
from app.adapters.chatbot.message import MessageSettings
from app.measurement.settings import MeasurementSettings


class BundledConfigTest(TestCase):
    """Verify that the bundled configuration can initialize settings."""

    def test_loads_bundled_config_and_initializes_settings(self) -> None:
        loaded = config.load_config()

        MeasurementSettings.from_config(loaded)
        MessageSettings.from_config(loaded)


class ConfigTest(TestCase):
    """Verify the public loader at its local file boundary."""

    def setUp(self) -> None:
        config_module_path = config.__file__
        assert config_module_path is not None
        source = Path(config_module_path).parent
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.config_path = directory / "config.yml"
        shutil.copyfile(
            source / "config-schema.json",
            directory / "config-schema.json",
        )
        self.data = yaml.safe_load(
            (source / "config.yml").read_text(encoding="utf-8"),
        )
        self.data["measurement"]["allowed_hostnames"] = ["example.com"]
        self.data["measurement"]["window"]["seconds"] = 1
        self.enterContext(
            patch.object(config, "__file__", str(directory / "__init__.py")),
        )

    def _write_config(self) -> None:
        self.config_path.write_text(
            yaml.safe_dump(self.data, allow_unicode=True),
            encoding="utf-8",
        )

    def _assert_validation_error(
        self,
        validator: str,
        path: tuple[str, ...],
    ) -> None:
        with self.assertRaisesRegex(
            SystemExit,
            r"^Invalid app configuration in config\.yml:",
        ) as error:
            config.load_config()

        cause = error.exception.__cause__
        assert isinstance(cause, ValidationError)
        self.assertEqual(cause.validator, validator)
        self.assertEqual(tuple(cause.absolute_path), path)

    def test_loads_valid_config_as_immutable_data(self) -> None:
        self._write_config()

        loaded = config.load_config()

        measurement = loaded["measurement"]
        self.assertEqual(measurement["window"]["seconds"], 1)
        hosts = measurement["allowed_hostnames"]
        self.assertEqual(hosts, ("example.com",))
        # Attempt an assignment that the loader's return type forbids.
        with self.assertRaises(TypeError):
            setitem(cast(MutableMapping[str, object], loaded), "measurement", {})
        with self.assertRaises(TypeError):
            measurement["window"]["seconds"] = 2
        with self.assertRaises(TypeError):
            hosts[0] = "stream.example"

    def test_rejects_missing_required_setting(self) -> None:
        del self.data["measurement"]["window"]["seconds"]
        self._write_config()

        self._assert_validation_error("required", ("measurement", "window"))

    def test_rejects_setting_with_wrong_type(self) -> None:
        self.data["measurement"]["window"]["seconds"] = "1"
        self._write_config()

        self._assert_validation_error(
            "type",
            ("measurement", "window", "seconds"),
        )

    def test_rejects_window_below_minimum(self) -> None:
        self.data["measurement"]["window"]["seconds"] = 0
        self._write_config()

        self._assert_validation_error(
            "minimum",
            ("measurement", "window", "seconds"),
        )

    def test_accepts_window_count_at_maximum(self) -> None:
        self.data["measurement"]["window"]["count"] = 10
        self._write_config()

        loaded = config.load_config()

        self.assertEqual(loaded["measurement"]["window"]["count"], 10)

    def test_rejects_window_count_above_maximum(self) -> None:
        self.data["measurement"]["window"]["count"] = 11
        self._write_config()

        self._assert_validation_error(
            "maximum",
            ("measurement", "window", "count"),
        )
