"""System tray icon and context menu with quick actions and profiles."""

from __future__ import annotations

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

from src.models import ProfileItem


class TrayManager(QObject):
    show_requested = pyqtSignal()
    command_palette_requested = pyqtSignal()
    navigate_requested = pyqtSignal(str)
    run_profile_requested = pyqtSignal(str)
    stop_all_requested = pyqtSignal()
    stop_all_and_exit_requested = pyqtSignal()
    exit_requested = pyqtSignal()
    check_updates_requested = pyqtSignal()

    def __init__(self, icon: QIcon, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip("Unified Tool Launcher")

        self._profiles: list[ProfileItem] = []
        self._disabled_sections: set[str] = set()

        self.menu = QMenu()
        self.profiles_menu = QMenu("Профили", self.menu)
        self.quick_menu = QMenu("Быстрый переход", self.menu)
        self._build_menu()

        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self._on_activated)

    def show(self) -> None:
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def hide(self) -> None:
        self.tray.hide()

    def notify(
        self,
        title: str,
        message: str,
        icon: QSystemTrayIcon.MessageIcon = QSystemTrayIcon.MessageIcon.Information,
        duration_ms: int = 3200,
    ) -> None:
        if self.tray.isVisible():
            self.tray.showMessage(title, message, icon, duration_ms)

    def set_profiles(self, profiles: list[ProfileItem]) -> None:
        self._profiles = list(profiles)
        self._build_menu()

    def set_disabled_sections(self, disabled: list[str] | set[str]) -> None:
        self._disabled_sections = {str(k) for k in disabled}
        self._build_menu()

    def _build_menu(self, profiles: list[ProfileItem] | None = None) -> None:
        if profiles is not None:
            self._profiles = list(profiles)
        self.menu.clear()
        self.profiles_menu.clear()
        self.quick_menu.clear()

        act_show = self.menu.addAction("Открыть / Скрыть лаунчер")
        act_show.triggered.connect(self.show_requested.emit)

        act_palette = self.menu.addAction("Палитра команд (Ctrl+K)")
        act_palette.triggered.connect(self.command_palette_requested.emit)

        act_upd = self.menu.addAction("Проверить обновление лаунчера")
        act_upd.triggered.connect(self.check_updates_requested.emit)
        self.menu.addSeparator()

        quick_items = [
            (key, label)
            for key, label in (
                ("sys_monitor", "Мониторинг системы"),
                ("net_diag", "Диагностика сети"),
                ("disk_sweep", "Очистка диска"),
                ("disk_health", "Здоровье дисков"),
                ("journal", "Журнал действий"),
            )
            if key not in self._disabled_sections
        ]
        if quick_items:
            for key, label in quick_items:
                qa = self.quick_menu.addAction(label)
                qa.triggered.connect(lambda _c=False, k=key: self.navigate_requested.emit(k))
            self.menu.addMenu(self.quick_menu)

        if "profiles" not in self._disabled_sections:
            if self._profiles:
                for prof in self._profiles:
                    a = self.profiles_menu.addAction(prof.name)
                    a.triggered.connect(lambda _c=False, pid=prof.id: self.run_profile_requested.emit(pid))
            else:
                empty = self.profiles_menu.addAction("Нет профилей")
                empty.setEnabled(False)
            self.menu.addMenu(self.profiles_menu)

        act_stop_all = self.menu.addAction("Остановить все инструменты")
        act_stop_all.triggered.connect(self.stop_all_requested.emit)

        self.menu.addSeparator()

        act_stop_exit = self.menu.addAction("Остановить всё и выйти")
        act_stop_exit.triggered.connect(self.stop_all_and_exit_requested.emit)

        act_exit = self.menu.addAction("Выход (оставить процессы)")
        act_exit.triggered.connect(self.exit_requested.emit)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show_requested.emit()
