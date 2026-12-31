"""Grouped tabbed hub views combining related disk and system diagnostics."""

from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QTabWidget, QVBoxLayout, QWidget

from src.models import ThemeConfig


class _LazyTabHub(QWidget):
    """Base QTabWidget hub that instantiates each child view only when first selected."""

    def __init__(
        self,
        tabs: list[tuple[str, str, Callable[[], QWidget]]],
        theme: ThemeConfig,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._theme = theme
        self._tab_specs = tabs
        self._keys: list[str] = [k for k, _, _ in tabs]
        self._factories: dict[str, Callable[[], QWidget]] = {k: fn for k, _, fn in tabs}
        self._views: dict[str, QWidget] = {}
        self._placeholders: dict[int, QWidget] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.setSpacing(0)

        self.tabs = QTabWidget(self)
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setCursor(Qt.CursorShape.PointingHandCursor)

        for idx, (key, label, _factory) in enumerate(tabs):
            ph = QWidget(self.tabs)
            self._placeholders[idx] = ph
            self.tabs.addTab(ph, label)

        layout.addWidget(self.tabs, 1)
        self.tabs.currentChanged.connect(self._on_tab_changed)

        if self._keys:
            self._ensure_tab(0)

    def _ensure_tab(self, index: int) -> QWidget | None:
        if index < 0 or index >= len(self._keys):
            return None
        key = self._keys[index]
        if key in self._views:
            return self._views[key]
        factory = self._factories.get(key)
        if factory is None:
            return None
        view = factory()
        self._views[key] = view
        ph = self._placeholders.pop(index, None)
        label = self.tabs.tabText(index)
        blocked = self.tabs.blockSignals(True)
        try:
            current = self.tabs.currentIndex()
            self.tabs.removeTab(index)
            self.tabs.insertTab(index, view, label)
            if current == index:
                self.tabs.setCurrentIndex(index)
        finally:
            self.tabs.blockSignals(blocked)
        if ph is not None:
            ph.deleteLater()
        return view

    def _on_tab_changed(self, index: int) -> None:
        self._ensure_tab(index)

    def open_tab(self, key: str) -> QWidget | None:
        if key not in self._keys:
            return None
        idx = self._keys.index(key)
        view = self._ensure_tab(idx)
        self.tabs.setCurrentIndex(idx)
        return view

    def get_view(self, key: str) -> QWidget | None:
        return self._views.get(key)

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        for view in self._views.values():
            if hasattr(view, "set_theme"):
                try:
                    view.set_theme(theme)
                except Exception:
                    pass

    def cleanup(self) -> None:
        for view in self._views.values():
            if hasattr(view, "cleanup"):
                try:
                    view.cleanup()
                except Exception:
                    pass


class DisksHubView(_LazyTabHub):
    """Combined Disks section: Disk Cleanup (DiskSweep) and Disk Health (SMART / Treemap)."""

    def __init__(self, theme: ThemeConfig, parent: QWidget | None = None) -> None:
        super().__init__(
            [
                ("disk_sweep", "Очистка диска", self._make_disk_sweep),
                ("disk_health", "Здоровье дисков", self._make_disk_health),
            ],
            theme,
            parent=parent,
        )

    def _make_disk_sweep(self) -> QWidget:
        from src.ui.disk_sweep_view import DiskSweepView

        return DiskSweepView(self._theme, parent=self.tabs)

    def _make_disk_health(self) -> QWidget:
        from src.ui.disk_health_view import DiskHealthView

        return DiskHealthView(self._theme, parent=self.tabs)


class SystemHubView(_LazyTabHub):
    """Combined System section: Monitor, Startup Manager, and Installed Software."""

    telemetry_updated = pyqtSignal(float, float)

    def __init__(
        self,
        theme: ThemeConfig,
        poll_interval_ms: int = 1500,
        parent: QWidget | None = None,
    ) -> None:
        self._poll_interval_ms = max(500, int(poll_interval_ms))
        super().__init__(
            [
                ("sys_monitor", "Мониторинг", self._make_monitor),
                ("startup", "Автозагрузка", self._make_startup),
                ("software", "Программы", self._make_software),
            ],
            theme,
            parent=parent,
        )

    def _make_monitor(self) -> QWidget:
        from src.ui.system_monitor_view import SystemMonitorView

        view = SystemMonitorView(self._theme, poll_interval_ms=self._poll_interval_ms, parent=self.tabs)
        view.telemetry_updated.connect(self.telemetry_updated.emit)
        return view

    def _make_startup(self) -> QWidget:
        from src.ui.startup_view import StartupView

        return StartupView(self._theme, parent=self.tabs)

    def _make_software(self) -> QWidget:
        from src.ui.software_view import SoftwareView

        return SoftwareView(self._theme, parent=self.tabs)

    def set_window_active(self, active: bool) -> None:
        mon = self._views.get("sys_monitor")
        if mon is not None and hasattr(mon, "set_window_active"):
            mon.set_window_active(active)

    def set_poll_interval(self, interval_ms: int) -> None:
        self._poll_interval_ms = max(500, int(interval_ms))
        mon = self._views.get("sys_monitor")
        if mon is not None and hasattr(mon, "set_poll_interval"):
            mon.set_poll_interval(self._poll_interval_ms)
