"""Logging configuration: single level source and file rotation outside containers."""

import os
from pathlib import Path

import pytest

from hierachain.api.server import _logging_config_for
from hierachain.config.logging import _pick_config
from hierachain.config.settings import Settings


def test_logging_config_uses_settings_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    settings = Settings()
    config = _logging_config_for(settings)

    loggers = config["loggers"]
    assert isinstance(loggers, dict)
    hierachain_logger = loggers["hierachain"]
    assert isinstance(hierachain_logger, dict)
    assert hierachain_logger["level"] == "DEBUG"


def test_log_file_rotation_handler_outside_container(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    if os.path.exists("/.dockerenv") or os.getenv("KUBERNETES_SERVICE_HOST"):
        pytest.skip("file rotation is disabled inside containers")
    monkeypatch.setenv("HRC_LOG_FILE", str(tmp_path / "app.log"))

    config = _pick_config()

    handlers = config["handlers"]
    assert isinstance(handlers, dict)
    assert handlers["file"]["class"] == "logging.handlers.RotatingFileHandler"
    loggers = config["loggers"]
    assert isinstance(loggers, dict)
    hierachain_logger = loggers["hierachain"]
    assert isinstance(hierachain_logger, dict)
    assert "file" in hierachain_logger["handlers"]
