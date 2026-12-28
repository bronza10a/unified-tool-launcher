"""Built-in non-overlapping periodic task scheduler (runs while launcher is open or in tray)."""

from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from src.logger import get_logger
from src.paths import get_scheduler_path
from src.storage import atomic_write_json, read_json_safe

_log = get_logger("scheduler")


@dataclass
class ScheduledJob:
    id: str
    name: str
    description: str
    enabled: bool = False
    interval_min: int = 60
    last_run_at: str = ""
    last_status: str = "Никогда не запускалась"
    last_run_ts: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> ScheduledJob:
        return cls(
            id=str(data.get("id") or ""),
            name=str(data.get("name") or ""),
            description=str(data.get("description") or ""),
            enabled=bool(data.get("enabled", False)),
            interval_min=max(1, min(10080, int(data.get("interval_min") or 60))),
            last_run_at=str(data.get("last_run_at") or ""),
            last_status=str(data.get("last_status") or "Никогда не запускалась"),
            last_run_ts=float(data.get("last_run_ts") or 0.0),
        )


def _default_jobs() -> list[ScheduledJob]:
    return [
        ScheduledJob(
            id="disk_space_check",
            name="Проверка свободного места",
            description="Проверяет остаток места на дисках и присылает уведомление при превышении порога.",
            enabled=True,
            interval_min=60,
        ),
        ScheduledJob(
            id="network_health_check",
            name="Проверка доступности сети",
            description="Пингует 1.1.1.1; при падении связи отправляет toast-уведомление.",
            enabled=False,
            interval_min=5,
        ),
        ScheduledJob(
            id="safe_temp_cleanup",
            name="Автоочистка безопасных временных файлов",
            description="Перемещает безопасные (SAFE) временные файлы в карантин DiskSweep.",
            enabled=False,
            interval_min=1440,
        ),
    ]


class TaskScheduler(QObject):
    jobs_updated = pyqtSignal()
    job_finished = pyqtSignal(str, bool, str)  # job_id, ok, message
    _worker_finished = pyqtSignal(str, bool, str)

    def __init__(self, path: Path | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._path = Path(path) if path is not None else get_scheduler_path()
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()  # guarantees tasks never overlap each other
        self._active_jobs: set[str] = set()
        self._cancel_events: dict[str, threading.Event] = {}
        self._handlers: dict[str, Callable[[threading.Event], tuple[bool, str]]] = {}
        self.jobs: list[ScheduledJob] = self._load()

        self._worker_finished.connect(self._on_worker_finished)

        self._timer = QTimer(self)
        self._timer.setInterval(30_000)
        self._timer.timeout.connect(self._tick)

    def register_handler(self, job_id: str, fn: Callable[[threading.Event], tuple[bool, str]]) -> None:
        self._handlers[job_id] = fn

    def start(self) -> None:
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()

    def is_job_running(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._active_jobs

    def active_job_id(self) -> str | None:
        with self._lock:
            return next(iter(self._active_jobs), None)

    def cancel_job(self, job_id: str) -> None:
        with self._lock:
            ev = self._cancel_events.get(job_id)
            if ev is not None:
                ev.set()

    def update_job(self, job_id: str, *, enabled: bool | None = None, interval_min: int | None = None) -> None:
        for j in self.jobs:
            if j.id == job_id:
                if enabled is not None:
                    j.enabled = bool(enabled)
                if interval_min is not None:
                    j.interval_min = max(1, min(10080, int(interval_min)))
                break
        self._save()
        self.jobs_updated.emit()

    def _load(self) -> list[ScheduledJob]:
        defaults = {j.id: j for j in _default_jobs()}
        raw = read_json_safe(self._path, None)
        if not isinstance(raw, list):
            return list(defaults.values())
        loaded: dict[str, ScheduledJob] = {}
        for entry in raw:
            if isinstance(entry, dict):
                try:
                    j = ScheduledJob.from_dict(entry)
                    if j.id in defaults:
                        loaded[j.id] = j
                except Exception:
                    continue
        for jid, dj in defaults.items():
            loaded.setdefault(jid, dj)
        return list(loaded.values())

    def _save(self) -> None:
        try:
            atomic_write_json(self._path, [j.to_dict() for j in self.jobs])
        except OSError as exc:
            _log.warning("Failed saving scheduler state: %s", exc)

    def _tick(self) -> None:
        now = time.time()
        for job in list(self.jobs):
            if not job.enabled:
                continue
            if now - job.last_run_ts >= job.interval_min * 60.0:
                self.run_job_now(job.id)

    def run_job_now(self, job_id: str) -> bool:
        """Launch job if neither it nor another scheduled job is currently running."""
        handler = self._handlers.get(job_id)
        job = next((j for j in self.jobs if j.id == job_id), None)
        if handler is None or job is None:
            return False
        with self._lock:
            if job_id in self._active_jobs:
                return False
            if not self._run_lock.acquire(blocking=False):
                return False
            ev = threading.Event()
            self._active_jobs.add(job_id)
            self._cancel_events[job_id] = ev

        self.jobs_updated.emit()

        def _worker() -> None:
            ok = False
            msg = ""
            try:
                ok, msg = handler(ev)
            except Exception as exc:
                ok = False
                msg = f"Ошибка: {exc}"
                _log.error("Scheduled job %s failed: %s", job_id, exc, exc_info=True)
            finally:
                with self._lock:
                    self._active_jobs.discard(job_id)
                    self._cancel_events.pop(job_id, None)
                    self._run_lock.release()
                self._worker_finished.emit(job_id, ok, msg)

        threading.Thread(target=_worker, daemon=True, name=f"sched-{job_id}").start()
        return True

    def _on_worker_finished(self, job_id: str, ok: bool, msg: str) -> None:
        job = next((j for j in self.jobs if j.id == job_id), None)
        if job is not None:
            job.last_run_ts = time.time()
            job.last_run_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            job.last_status = msg[:180] if msg else ("OK" if ok else "Ошибка")
            self._save()
        self.jobs_updated.emit()
        self.job_finished.emit(job_id, ok, msg)
