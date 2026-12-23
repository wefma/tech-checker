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
from app.use_cases.techcheck_settings import TechCheckSettings


class BundledConfigTest(TestCase):
    """Verify that the bundled configuration can initialize settings."""

    def test_loads_bundled_config_and_initializes_settings(self) -> None:
        loaded = config.load_config()

        MeasurementSettings.from_config(loaded)
        MessageSettings.from_config(loaded)
        self.assertEqual(
            TechCheckSettings.from_config(loaded).cpu_usage_limit_percent,
            80,
        )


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

    def test_reads_cpu_usage_limit_as_float(self) -> None:
        for limit in (0, 42.5, 100):
            with self.subTest(limit=limit):
                self.data["workflow"]["cpu_usage_limit_percent"] = limit
                self._write_config()

                settings = TechCheckSettings.from_config(config.load_config())

                self.assertEqual(settings.cpu_usage_limit_percent, limit)
                self.assertIsInstance(settings.cpu_usage_limit_percent, float)

    def test_rejects_invalid_cpu_usage_limit_in_schema(self) -> None:
        for limit, validator in (
            (-0.1, "minimum"),
            (100.1, "maximum"),
            ("50", "type"),
            (True, "type"),
        ):
            with self.subTest(limit=limit):
                self.data["workflow"]["cpu_usage_limit_percent"] = limit
                self._write_config()

                self._assert_validation_error(
                    validator,
                    ("workflow", "cpu_usage_limit_percent"),
                )

    def test_rejects_missing_cpu_usage_limit(self) -> None:
        del self.data["workflow"]["cpu_usage_limit_percent"]
        self._write_config()

        self._assert_validation_error("required", ("workflow",))

    def test_workflow_settings_reject_nan_cpu_usage_limit(self) -> None:
        self.data["workflow"]["cpu_usage_limit_percent"] = float("nan")
        self._write_config()

        with self.assertRaisesRegex(SystemExit, "cpu_usage_limit_percent"):
            TechCheckSettings.from_config(config.load_config())
