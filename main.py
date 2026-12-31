"""Fast-start entry point for Unified Tool Launcher v2.0 (zero QtNetwork dependency)."""

from __future__ import annotations

import gc
import os
import sys
import time
from pathlib import Path

_STARTUP_T0 = time.perf_counter()

from src.win_utils import (
    SingleInstanceGuard,
    broadcast_activate_existing_window,
    set_app_user_model_id,
)


def _parse_auto_quit_ms(argv: list[str]) -> int | None:
    try:
        idx = argv.index("--auto-quit-ms")
        if idx + 1 < len(argv):
            val = int(argv[idx + 1])
            if val > 0:
                return val
    except (ValueError, IndexError):
        pass
    return None


def _parse_wait_pid(argv: list[str]) -> int | None:
    for arg in argv[1:]:
        if arg.startswith("--wait-pid="):
            try:
                val = int(arg.split("=", 1)[1])
                if val > 0:
                    return val
            except ValueError:
                pass
    return None


def _wait_for_previous_pid(pid: int, timeout_s: float = 4.0) -> None:
    import ctypes

    if sys.platform != "win32":
        return
    SYNCHRONIZE = 0x00100000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
    if not handle:
        return
    try:
        kernel32.WaitForSingleObject(handle, int(max(0.2, timeout_s) * 1000))
    finally:
        kernel32.CloseHandle(handle)


def main() -> int:
    prev_pid = _parse_wait_pid(sys.argv)
    if prev_pid is not None:
        _wait_for_previous_pid(prev_pid, timeout_s=4.0)

    # Single-instance check BEFORE importing PyQt6 so duplicate launches exit in < 50 ms
    mutex_guard = SingleInstanceGuard()
    acquired = mutex_guard.acquire()
    if not acquired and prev_pid is not None:
        for _ in range(15):
            time.sleep(0.1)
            if mutex_guard.acquire():
                acquired = True
                break
    if not acquired:
        broadcast_activate_existing_window()
        return 0

    if getattr(sys, "frozen", False):
        mei_dir = str(getattr(sys, "_MEIPASS", "") or "").rstrip("\\/").lower()
        try:
            cur_cwd = os.getcwd().rstrip("\\/").lower()
            if mei_dir and (cur_cwd == mei_dir or cur_cwd.startswith(mei_dir + os.sep)):
                os.chdir(str(Path(sys.executable).resolve().parent))
        except OSError:
            pass

    from PyQt6.QtCore import QThreadPool, QTimer, Qt
    from PyQt6.QtWidgets import QApplication

    from src.logger import init_logging, install_global_exception_hooks, shutdown_logging
    from src.paths import ensure_startup_dirs, get_data_dir, record_startup_portable_state
    from src.self_updater import cleanup_stale_update_files
    from src.storage import ensure_default_configs, load_settings
    from src.version import APP_DISPLAY_NAME, APP_VERSION

    record_startup_portable_state()
    ensure_startup_dirs(get_data_dir())
    settings = load_settings()
    log = init_logging(settings.log_level)
    log.info("Starting %s v%s (frozen=%s)", APP_DISPLAY_NAME, APP_VERSION, getattr(sys, "frozen", False))

    if not getattr(sys, "frozen", False):
        set_app_user_model_id()

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName(APP_DISPLAY_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setQuitOnLastWindowClosed(False)

    def _cleanup_ipc() -> None:
        mutex_guard.release()
        shutdown_logging()

    app.aboutToQuit.connect(_cleanup_ipc)

    from src.ui.main_window import MainWindow

    window = MainWindow(initial_settings=settings, startup_t0=_STARTUP_T0)
    app.setWindowIcon(window.app_icon)
    install_global_exception_hooks(window.notify_uncaught_error)

    start_minimized = ("--minimized" in sys.argv) or (
        window.settings.start_minimized_to_tray and window.tray_manager.tray.isVisible()
    )
    if start_minimized and window.tray_manager.tray.isVisible():
        window.hide()
        window.process_manager.set_background_mode(True)
    elif window.settings.start_maximized:
        window.showMaximized()
        window._sync_maximized_state()
    else:
        window.show()

    def _log_ready() -> None:
        elapsed_ms = (time.perf_counter() - _STARTUP_T0) * 1000.0
        log.info("Startup ready in %.1f ms", elapsed_ms)

    QTimer.singleShot(0, _log_ready)
    QTimer.singleShot(120, ensure_default_configs)
    QTimer.singleShot(1500, cleanup_stale_update_files)

    auto_quit_ms = _parse_auto_quit_ms(sys.argv)
    if auto_quit_ms is not None:
        QTimer.singleShot(auto_quit_ms, window._quit_app)

    try:
        return app.exec()
    finally:
        _cleanup_ipc()
        try:
            window.tray_manager.hide()
            window.hide()
            window.deleteLater()
            app.processEvents()
        except Exception:
            pass
        try:
            QThreadPool.globalInstance().waitForDone(1000)
        except Exception:
            pass
        del window
        gc.collect()


if __name__ == "__main__":
    raise SystemExit(main())
