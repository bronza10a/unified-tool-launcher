"""Logs view with filtering by tool/level, search, copy, and clear."""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.models import ToolItem


class LogsView(QWidget):
    clear_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._entries: list[tuple[str, str, str]] = []  # (tool_id, level, line)
        self._tool_names: dict[str, str] = {"system": "Система"}

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel("Логи")
        title.setObjectName("PageTitle")
        root.addWidget(title)

        controls = QHBoxLayout()
        controls.setSpacing(8)

        self.tool_filter = QComboBox()
        self.tool_filter.addItem("Все источники", "all")
        self.tool_filter.addItem("Система", "system")
        self.tool_filter.currentIndexChanged.connect(self._render)
        controls.addWidget(self.tool_filter)

        self.level_filter = QComboBox()
        self.level_filter.addItem("Все уровни", "all")
        for lv in ("INFO", "OUT", "WARN", "ERROR"):
            self.level_filter.addItem(lv, lv)
        self.level_filter.currentIndexChanged.connect(self._render)
        controls.addWidget(self.level_filter)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Фильтр по тексту...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._render)
        controls.addWidget(self.search_edit, 1)

        copy_btn = QPushButton("Копировать")
        copy_btn.clicked.connect(self._copy_all)
        controls.addWidget(copy_btn)

        clear_btn = QPushButton("Очистить")
        clear_btn.setObjectName("DangerBtn")
        clear_btn.clicked.connect(self._clear)
        controls.addWidget(clear_btn)

        root.addLayout(controls)

        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setStyleSheet('font-family: "Consolas", "Cascadia Mono", monospace; font-size: 12px;')
        root.addWidget(self.output, 1)

    def set_tools(self, tools: list[ToolItem]) -> None:
        current = str(self.tool_filter.currentData() or "all")
        self._tool_names = {"system": "Система"}
        self.tool_filter.blockSignals(True)
        self.tool_filter.clear()
        self.tool_filter.addItem("Все источники", "all")
        self.tool_filter.addItem("Система", "system")
        for t in tools:
            self._tool_names[t.id] = t.name
            self.tool_filter.addItem(t.name, t.id)
        idx = self.tool_filter.findData(current)
        self.tool_filter.setCurrentIndex(idx if idx >= 0 else 0)
        self.tool_filter.blockSignals(False)
        self._render()

    def set_initial_logs(self, entries: list[tuple[str, str, str]]) -> None:
        self._entries = list(entries)
        self._render()

    def append_log(self, tool_id: str, level: str, line: str) -> None:
        self._entries.append((tool_id, level, line))
        if len(self._entries) > 2000:
            self._entries = self._entries[-2000:]
        if self._matches(tool_id, level, line):
            src = self._tool_names.get(tool_id, tool_id)
            self.output.appendPlainText(f"[{src}] {line}")

    def _matches(self, tool_id: str, level: str, line: str) -> bool:
        tf = str(self.tool_filter.currentData() or "all")
        lf = str(self.level_filter.currentData() or "all")
        q = self.search_edit.text().strip().lower()
        if tf != "all" and tool_id != tf:
            return False
        if lf != "all" and level != lf:
            return False
        if q and q not in line.lower() and q not in self._tool_names.get(tool_id, "").lower():
            return False
        return True

    def _render(self) -> None:
        lines: list[str] = []
        for tool_id, level, line in self._entries:
            if self._matches(tool_id, level, line):
                src = self._tool_names.get(tool_id, tool_id)
                lines.append(f"[{src}] {line}")
        self.output.setPlainText("\n".join(lines))
        sb = self.output.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _copy_all(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self.output.toPlainText())

    def _clear(self) -> None:
        self._entries.clear()
        self.output.clear()
        self.clear_requested.emit()
