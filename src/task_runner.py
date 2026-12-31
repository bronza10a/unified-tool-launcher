"""Background task manager with cooperative cancellation, timeouts, and safe subprocess execution."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable

from PyQt6.QtCore import QObject, pyqtSignal

from src.logger import get_logger
from src.win_utils import clean_child_env

_log = get_logger("task_runner")


def _decode_bytes(raw: bytes | None, encoding: str = "utf-8") -> str:
    if not raw:
        return ""
    for enc in (encoding, "utf-8-sig", "utf-8", "cp866", "cp1251"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _kill_proc_tree(pid: int) -> None:
    if pid <= 0:
        return
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                env=clean_child_env(),
                close_fds=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=4,
            )
        except Exception:
            pass


def run_subprocess_safe(
    cmd: list[str] | str,
    *,
    timeout: float = 20.0,
    cancel_event: threading.Event | None = None,
    cwd: str | None = None,
    encoding: str = "utf-8",
    shell: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run a subprocess hidden (CREATE_NO_WINDOW) with strict timeout and cooperative cancel.

    Kills the full process tree if timeout expires or cancel_event is set.
    """
    creation_flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=clean_child_env(),
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=shell,
        creationflags=creation_flags,
    )

    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []

    def _drain(pipe, bucket: list[bytes]) -> None:
        if pipe is None:
            return
        try:
            data = pipe.read()
            if data:
                bucket.append(data)
        except Exception:
            pass
        finally:
            try:
                pipe.close()
            except Exception:
                pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    deadline = time.monotonic() + max(0.5, float(timeout))
    cancelled = False
    timed_out = False
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            _kill_proc_tree(proc.pid)
            try:
                proc.kill()
            except OSError:
                pass
            break
        if time.monotonic() >= deadline:
            timed_out = True
            _kill_proc_tree(proc.pid)
            try:
                proc.kill()
            except OSError:
                pass
            break
        time.sleep(0.05)

    try:
        proc.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        pass
    t_out.join(timeout=1.0)
    t_err.join(timeout=1.0)

    stdout = _decode_bytes(b"".join(out_chunks), encoding=encoding)
    stderr = _decode_bytes(b"".join(err_chunks), encoding=encoding)

    if cancelled:
        raise InterruptedError("Операция отменена пользователем.")
    if timed_out:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout, output=stdout, stderr=stderr)

    return subprocess.CompletedProcess(cmd, proc.returncode or 0, stdout, stderr)


def run_powershell_script(
    script: str,
    *,
    timeout: float = 20.0,
    cancel_event: threading.Event | None = None,
) -> subprocess.CompletedProcess[str]:
    """Execute a hidden PowerShell snippet with UTF-8 output encoding."""
    full_script = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$ErrorActionPreference = 'SilentlyContinue'; "
        f"{script}"
    )
    return run_subprocess_safe(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            full_script,
        ],
        timeout=timeout,
        cancel_event=cancel_event,
        encoding="utf-8",
    )


def run_powershell_json(
    script: str,
    *,
    timeout: float = 20.0,
    cancel_event: threading.Event | None = None,
) -> Any:
    """Execute a PowerShell snippet expected to print JSON via ConvertTo-Json."""
    res = run_powershell_script(script, timeout=timeout, cancel_event=cancel_event)
    text = (res.stdout or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


class TaskHandle(QObject):
    """Thread-safe Qt handle representing one background job."""

    progress = pyqtSignal(int, str)
    result = pyqtSignal(object)
    error = pyqtSignal(str)
    finished = pyqtSignal(str)  # task_id

    def __init__(self, task_id: str, name: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.task_id = task_id
        self.name = name
        self.cancel_event = threading.Event()
        self.future: Future[Any] | None = None

    def cancel(self) -> None:
        self.cancel_event.set()

    @property
    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def report_progress(self, percent: int, message: str = "") -> None:
        self.progress.emit(max(0, min(100, int(percent))), str(message))


class BackgroundTaskManager(QObject):
    """Shared bounded ThreadPoolExecutor for non-blocking UI operations."""

    def __init__(self, max_workers: int = 6, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._executor = ThreadPoolExecutor(max_workers=max(2, max_workers), thread_name_prefix="utl-worker")
        self._lock = threading.Lock()
        self._active: dict[str, TaskHandle] = {}
        self._shutting_down = False

    def active_count(self) -> int:
        with self._lock:
            return len(self._active)

    def submit(
        self,
        fn: Callable[..., Any],
        *args: Any,
        task_name: str = "task",
        pass_cancel: bool = False,
        pass_progress: bool = False,
        **kwargs: Any,
    ) -> TaskHandle:
        tid = f"{task_name}_{uuid.uuid4().hex[:8]}"
        handle = TaskHandle(tid, task_name)

        def _runner() -> Any:
            try:
                call_kwargs = dict(kwargs)
                if pass_cancel:
                    call_kwargs["cancel_event"] = handle.cancel_event
                if pass_progress:
                    call_kwargs["progress_cb"] = handle.report_progress
                val = fn(*args, **call_kwargs)
                if not handle.is_cancelled:
                    handle.result.emit(val)
                return val
            except InterruptedError:
                _log.debug("Task %s cancelled", tid)
                return None
            except Exception as exc:
                _log.error("Task %s failed: %s", tid, exc, exc_info=True)
                handle.error.emit(str(exc))
                return None
            finally:
                with self._lock:
                    self._active.pop(tid, None)
                handle.finished.emit(tid)

        with self._lock:
            if self._shutting_down:
                handle.cancel()
                handle.error.emit("Приложение завершается.")
                return handle
            self._active[tid] = handle
            handle.future = self._executor.submit(_runner)
        return handle

    def cancel_all(self) -> None:
        with self._lock:
            handles = list(self._active.values())
        for h in handles:
            h.cancel()

    def shutdown(self, timeout: float = 3.0) -> None:
        with self._lock:
            self._shutting_down = True
            handles = list(self._active.values())
        for h in handles:
            h.cancel()
        deadline = time.monotonic() + max(0.2, timeout)
        for h in handles:
            rem = max(0.05, deadline - time.monotonic())
            if h.future is not None:
                try:
                    h.future.result(timeout=rem)
                except Exception:
                    pass
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
