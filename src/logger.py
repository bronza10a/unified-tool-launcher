"""Non-blocking rotating logger (QueueHandler + QueueListener) and global exception hooks."""

from __future__ import annotations

import logging
import queue
import sys
import threading
import traceback
from functools import wraps
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
from pathlib import Path
from typing import Any, Callable

from src.paths import get_app_log_path, get_errors_log_path

_LOGGER_NAME = "utl"
_MAX_BYTES = 2 * 1024 * 1024
_BACKUP_COUNT = 3

_log_queue: queue.SimpleQueue[logging.LogRecord] | None = None
_listener: QueueListener | None = None
_initialized = False
_ui_error_callback: Callable[[str, str], None] | None = None
_orig_excepthook = sys.excepthook
_orig_threading_excepthook = threading.excepthook
_init_lock = threading.Lock()


class _ErrorsOnlyFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.ERROR


def _resolve_level(level_name: str) -> int:
    name = str(level_name or "INFO").strip().upper()
    return {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "WARN": logging.WARNING,
        "ERROR": logging.ERROR,
        "CRITICAL": logging.CRITICAL,
    }.get(name, logging.INFO)


def init_logging(level_name: str = "INFO", log_dir: Path | None = None) -> logging.Logger:
    """Initialize QueueHandler + QueueListener with rotating app.log and errors.log."""
    global _log_queue, _listener, _initialized
    with _init_lock:
        logger = logging.getLogger(_LOGGER_NAME)
        level = _resolve_level(level_name)
        logger.setLevel(level)
        if _initialized and log_dir is None:
            return logger
        if _listener is not None:
            try:
                _listener.stop()
                for h in _listener.handlers:
                    try:
                        h.close()
                    except Exception:
                        pass
            except Exception:
                pass
            _listener = None
            _initialized = False

        fmt = logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] [%(threadName)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handlers: list[logging.Handler] = []
        try:
            app_path = (log_dir / "app.log") if log_dir else get_app_log_path()
            err_path = (log_dir / "errors.log") if log_dir else get_errors_log_path()
            app_path.parent.mkdir(parents=True, exist_ok=True)
            err_path.parent.mkdir(parents=True, exist_ok=True)

            app_handler = RotatingFileHandler(
                str(app_path),
                maxBytes=_MAX_BYTES,
                backupCount=_BACKUP_COUNT,
                encoding="utf-8",
                delay=True,
            )
            app_handler.setLevel(logging.DEBUG)
            app_handler.setFormatter(fmt)
            handlers.append(app_handler)

            err_handler = RotatingFileHandler(
                str(err_path),
                maxBytes=_MAX_BYTES,
                backupCount=_BACKUP_COUNT,
                encoding="utf-8",
                delay=True,
            )
            err_handler.setLevel(logging.ERROR)
            err_handler.setFormatter(fmt)
            err_handler.addFilter(_ErrorsOnlyFilter())
            handlers.append(err_handler)
        except OSError:
            handlers.append(logging.NullHandler())

        _log_queue = queue.SimpleQueue()
        q_handler = QueueHandler(_log_queue)
        logger.handlers.clear()
        logger.addHandler(q_handler)
        logger.propagate = False

        _listener = QueueListener(_log_queue, *handlers, respect_handler_level=True)
        _listener.start()
        _initialized = True
        return logger


def set_log_level(level_name: str) -> None:
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(_resolve_level(level_name))


def get_logger(name: str = "") -> logging.Logger:
    if not _initialized:
        init_logging()
    if name:
        return logging.getLogger(f"{_LOGGER_NAME}.{name}")
    return logging.getLogger(_LOGGER_NAME)


def shutdown_logging() -> None:
    global _listener, _initialized
    with _init_lock:
        if _listener is not None:
            try:
                _listener.stop()
                for h in _listener.handlers:
                    try:
                        h.close()
                    except Exception:
                        pass
            except Exception:
                pass
            _listener = None
        _initialized = False


def set_ui_error_callback(cb: Callable[[str, str], None] | None) -> None:
    global _ui_error_callback
    _ui_error_callback = cb


def report_exception(context: str, exc_type: type[BaseException], exc_val: BaseException, exc_tb: Any) -> None:
    tb_text = "".join(traceback.format_exception(exc_type, exc_val, exc_tb))
    log = get_logger("crash_guard")
    log.error("Unhandled exception in %s:\n%s", context, tb_text)
    cb = _ui_error_callback
    if cb is not None:
        try:
            short_msg = f"{exc_type.__name__}: {exc_val}"
            cb(context, short_msg)
        except Exception:
            pass


def install_global_exception_hooks(ui_error_callback: Callable[[str, str], None] | None = None) -> None:
    """Install sys.excepthook and threading.excepthook so unhandled errors log instead of crashing."""
    if ui_error_callback is not None:
        set_ui_error_callback(ui_error_callback)

    def _sys_hook(exc_type: type[BaseException], exc_val: BaseException, exc_tb: Any) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            _orig_excepthook(exc_type, exc_val, exc_tb)
            return
        report_exception("UI/Main", exc_type, exc_val, exc_tb)

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is None or issubclass(args.exc_type, SystemExit):
            return
        tname = args.thread.name if args.thread else "unknown"
        report_exception(f"Thread:{tname}", args.exc_type, args.exc_value or RuntimeError("error"), args.exc_traceback)

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook


def safe_slot(context: str = "slot") -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator that isolates exceptions inside UI callbacks and logs them to errors.log."""

    def _decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(fn)
        def _wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                report_exception(context, type(exc), exc, exc.__traceback__)
                return None

        return _wrapper

    return _decorator
