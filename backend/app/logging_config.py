"""Configure job logs before importing the scraper and database modules.

INFO records summarize imports; ERROR records include context and tracebacks.
Raw sales records, customer details and card details are not logged.
Days still failing after the initial attempt and five retries are also written
to pos-sales-failed-days.log. Each retry opens a new report page; exhausted days
are skipped, including database/data errors, and counted in the run summary.

Server settings (environment variables):
  LOG_LEVEL         DEBUG, INFO (default), WARNING or ERROR
  LOG_MAX_BYTES     size of each log file before rotation (default 10 MiB)
  LOG_BACKUP_COUNT  rotated files kept per log (default 5)
Console output goes to stderr, which `docker compose logs` collects.
"""

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name, '').strip()
    return int(value) if value.isdigit() and int(value) > 0 else default


def configure_logging(log_file: str = "pos-sales.log") -> Path:
    """Write app logs to the console and a rotating UTF-8 file under logs/."""
    log_path = Path(__file__).resolve().parent.parent / "logs" / log_file
    app_logger = logging.getLogger("app")
    level = logging.getLevelName(os.getenv("LOG_LEVEL", "INFO").strip().upper())
    if not isinstance(level, int):
        level = logging.INFO
    app_logger.setLevel(level)
    if any(
        isinstance(handler, RotatingFileHandler) and handler.baseFilename == str(log_path)
        for handler in app_logger.handlers
    ):
        return log_path

    log_path.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    max_bytes = _env_int("LOG_MAX_BYTES", 10 * 1024 * 1024)
    backup_count = _env_int("LOG_BACKUP_COUNT", 5)
    handlers = [RotatingFileHandler(log_path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")]
    failed_days_path = log_path.with_name("pos-sales-failed-days.log")
    if not any(getattr(handler, "baseFilename", None) == str(failed_days_path) for handler in app_logger.handlers):
        failed_days_handler = RotatingFileHandler(
            failed_days_path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8",
        )
        failed_days_handler.addFilter(lambda record: getattr(record, "failed_sales_day", False))
        handlers.append(failed_days_handler)
    if not any(getattr(handler, "_app_console", False) for handler in app_logger.handlers):
        console_handler = logging.StreamHandler()
        console_handler._app_console = True
        handlers.append(console_handler)
    for handler in handlers:
        handler.setFormatter(formatter)
        app_logger.addHandler(handler)
    app_logger.propagate = False
    return log_path