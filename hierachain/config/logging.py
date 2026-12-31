"""
Logging configuration for HieraChain.

Supports two output formats, selected via the ``HRC_LOG_FORMAT`` environment variable:

* ``text`` (default) — human-readable, coloured uvicorn-style output.
* ``json``           — machine-readable structured output suitable for Elastic /
                       Cloud Logging aggregators.
"""

import logging
import os
from copy import deepcopy

from hierachain.config.serialization import dumps_json


class _JsonFormatter(logging.Formatter):
    """
    Emit each log record as a single JSON line with a standard set of fields.

    Fields: timestamp (ISO-8601), level, logger, message, request_id (if set).
    Any *extra* key/value pairs passed via ``logging.info("msg", extra={...})`` are
    merged into the top-level JSON object.
    """

    # Class-level constant to avoid recomputing on every format() call
    _SKIP_FIELDS: frozenset[str] = frozenset(logging.LogRecord.__dict__) | {
        "message", "asctime", "request_id"
    }

    def format(self, record: logging.LogRecord) -> str:
        payload = self._build_base_payload(record)
        self._add_extra_fields(record, payload)
        self._add_exception_info(record, payload)
        return dumps_json(payload)

    def _build_base_payload(self, record: logging.LogRecord) -> dict[str, object]:
        """Build the base payload with standard fields."""
        payload: dict[str, object] = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if hasattr(record, "request_id"):
            payload["request_id"] = record.request_id
        return payload

    def _add_extra_fields(self, record: logging.LogRecord, payload: dict[str, object]) -> None:
        """Merge user-supplied extra fields into payload."""
        for key, value in record.__dict__.items():
            if key in self._SKIP_FIELDS or key.startswith("_"):
                continue
            try:
                dumps_json(value)
                payload[key] = value
            except (TypeError, ValueError):
                payload[key] = str(value)

    def _add_exception_info(self, record: logging.LogRecord, payload: dict[str, object]) -> None:
        """Add exception information if present."""
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)


_TEXT_LOGGING_CONFIG: dict[str, object] = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "default": {
            "()": "uvicorn.logging.DefaultFormatter",
            "fmt": "%(levelprefix)s %(name)-30s %(message)s",
            "use_colors": None,
        },
        "access": {
            "()": "uvicorn.logging.AccessFormatter",
            "fmt": (
                '%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s'
            ),
        },
        "standard": {
            "format": "%(asctime)s [%(levelname)s] %(name)-30s: %(message)s",
            "datefmt": "%Y-%m-%d %H:%M:%S",
        },
    },
    "handlers": {
        "default": {
            "formatter": "default",
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stderr",
        },
        "access": {
            "formatter": "access",
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stdout",
        },
        "console": {
            "formatter": "standard",
            "class": "logging.StreamHandler",
            "stream": "ext://sys.stderr",
        },
    },
    "loggers": {
        "hierachain": {"handlers": ["default"], "level": "INFO", "propagate": False},
        "uvicorn": {"handlers": ["default"], "level": "INFO", "propagate": False},
        "uvicorn.error": {"level": "INFO"},
        "uvicorn.access": {"handlers": ["access"], "level": "INFO", "propagate": False},
    },
}

_JSON_LOGGING_CONFIG: dict[str, object] = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "json": {
            "()": f"{__name__}._JsonFormatter",
        },
    },
    "handlers": {
        "json_stdout": {
            "class": "logging.StreamHandler",
            "formatter": "json",
            "stream": "ext://sys.stdout",
        },
    },
    "loggers": {
        "hierachain": {"handlers": ["json_stdout"], "level": "INFO", "propagate": False},
        "uvicorn": {"handlers": ["json_stdout"], "level": "INFO", "propagate": False},
        "uvicorn.error": {"level": "INFO"},
        "uvicorn.access": {
            "handlers": ["json_stdout"], "level": "INFO", "propagate": False
        },
    },
}


def _pick_config() -> dict[str, object]:
    fmt = os.getenv("HRC_LOG_FORMAT", "text").strip().lower()
    config: dict[str, object] = deepcopy(
        _JSON_LOGGING_CONFIG if fmt == "json" else _TEXT_LOGGING_CONFIG
    )
    log_file = os.getenv("HRC_LOG_FILE", "").strip()
    in_container = os.path.exists("/.dockerenv") or bool(
        os.getenv("KUBERNETES_SERVICE_HOST")
    )
    if log_file and not in_container:
        handlers = config["handlers"]
        loggers = config["loggers"]
        assert isinstance(handlers, dict) and isinstance(loggers, dict)
        handlers["file"] = {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": log_file,
            "maxBytes": 10_000_000,
            "backupCount": 5,
            "formatter": "json" if fmt == "json" else "standard",
        }
        hierachain_logger = loggers["hierachain"]
        assert isinstance(hierachain_logger, dict)
        logger_handlers = hierachain_logger.get("handlers")
        if isinstance(logger_handlers, list):
            logger_handlers.append("file")
    return config


LOGGING_CONFIG: dict[str, object] = _pick_config()
