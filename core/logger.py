"""
core/logger.py
==============
Configures dual logging: rotating file + coloured console output.
Import setup_logging() once in main.py before anything else runs.
"""

import logging
import sys
import json
from logging.handlers import RotatingFileHandler
import config


# ─── ANSI colour codes for console readability ────────────────────────────────
COLOURS = {
    "DEBUG":    "\033[36m",   # Cyan
    "INFO":     "\033[32m",   # Green
    "WARNING":  "\033[33m",   # Yellow
    "ERROR":    "\033[31m",   # Red
    "CRITICAL": "\033[35m",   # Magenta
    "RESET":    "\033[0m",
}


class ColouredFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        colour = COLOURS.get(record.levelname, COLOURS["RESET"])
        reset  = COLOURS["RESET"]
        record.levelname = f"{colour}{record.levelname:<8}{reset}"
        return super().format(record)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        log_obj = {
            "timestamp": self.formatTime(record, self.datefmt),
            "level": record.levelname.strip(),
            "name": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            log_obj["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_obj)


def setup_logging(debug: bool = False) -> None:
    """
    Call once at process start.
    debug=True → sets root logger to DEBUG level (verbose tick-by-tick output).
    debug=False → INFO level (clean production output).
    """
    root  = logging.getLogger()
    level = logging.DEBUG if debug else logging.INFO
    root.setLevel(level)

    fmt      = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
    date_fmt = "%Y-%m-%d %H:%M:%S"

    # ── Console handler ───────────────────────────────────────────────────────
    console_h = logging.StreamHandler(sys.stdout)
    console_h.setLevel(level)
    console_h.setFormatter(ColouredFormatter(fmt, datefmt=date_fmt))
    root.addHandler(console_h)

    # ── Rotating file handler (10 MB × 5 backups) ─────────────────────────────
    file_h = RotatingFileHandler(
        config.LOG_FILE,
        maxBytes    = 10 * 1024 * 1024,
        backupCount = 5,
        encoding    = "utf-8",
    )
    file_h.setLevel(level)
    file_h.setFormatter(logging.Formatter(fmt, datefmt=date_fmt))
    root.addHandler(file_h)

    # ── Rotating JSON file handler ───────────────────────────────────────────
    json_log_file = config.LOG_FILE.replace(".log", "_json.log")
    json_file_h = RotatingFileHandler(
        json_log_file,
        maxBytes    = 10 * 1024 * 1024,
        backupCount = 5,
        encoding    = "utf-8",
    )
    json_file_h.setLevel(level)
    json_file_h.setFormatter(JsonFormatter(datefmt=date_fmt))
    root.addHandler(json_file_h)

    logging.getLogger("metaapi_cloud_sdk").setLevel(logging.WARNING)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    logging.getLogger("engineio").setLevel(logging.WARNING)
    logging.getLogger("socketio").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
