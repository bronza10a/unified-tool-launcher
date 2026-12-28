"""Windows toast notifications delivered via system tray with cooldown throttling."""

from __future__ import annotations

import threading
import time
from typing import Callable

from PyQt6.QtWidgets import QSystemTrayIcon

from src.models import AppSettings


class NotificationManager:
    def __init__(
        self,
        tray_notify_cb: Callable[[str, str, QSystemTrayIcon.MessageIcon], None],
        settings_getter: Callable[[], AppSettings],
    ) -> None:
        self._notify_cb = tray_notify_cb
        self._settings_getter = settings_getter
        self._lock = threading.Lock()
        self._last_sent: dict[str, float] = {}

    def _can_send(self, key: str, cooldown_s: float) -> bool:
        now = time.monotonic()
        with self._lock:
            last = self._last_sent.get(key, 0.0)
            if now - last < cooldown_s:
                return False
            self._last_sent[key] = now
            return True

    def notify_task_complete(self, title: str, message: str, *, cooldown_s: float = 2.0) -> None:
        if not self._settings_getter().notify_on_complete:
            return
        if self._can_send(f"task:{title}", cooldown_s):
            self._notify_cb(title, message, QSystemTrayIcon.MessageIcon.Information)

    def notify_network_drop(self, message: str, *, cooldown_s: float = 180.0) -> None:
        if not self._settings_getter().notify_on_net_drop:
            return
        if self._can_send("net_drop", cooldown_s):
            self._notify_cb("Диагностика сети", message, QSystemTrayIcon.MessageIcon.Warning)

    def notify_low_disk(self, drive_letter: str, free_gb: float, *, cooldown_s: float = 1800.0) -> None:
        threshold = self._settings_getter().notify_low_disk_gb
        if free_gb > threshold:
            return
        if self._can_send(f"low_disk:{drive_letter}", cooldown_s):
            self._notify_cb(
                f"Мало места на диске {drive_letter}",
                f"Осталось {free_gb:.1f} ГБ (порог: {threshold} ГБ).",
                QSystemTrayIcon.MessageIcon.Warning,
            )
