"""Command Palette (Ctrl+K) with debounced fuzzy search over an in-memory index."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)


@dataclass
class PaletteEntry:
    id: str
    title: str
    subtitle: str
    category: str
    keywords: str
    callback: Callable[[], None]

    @property
    def search_blob(self) -> str:
        return f"{self.title} {self.subtitle} {self.category} {self.keywords}".lower()


def fuzzy_score(query: str, text: str) -> int:
    """Fast fuzzy match score (higher is better, 0 = no match)."""
    q = query.strip().lower()
    if not q:
        return 1
    t = text.lower()
    if q == t:
        return 1000
    idx = t.find(q)
    if idx >= 0:
        bonus = 120 if idx == 0 or t[idx - 1] in (" ", "_", "-", "/", "\\", ":") else 0
        return 400 + bonus - min(200, idx * 2) - min(80, len(t) // 4)

    # Sequential subsequence match
    score = 0
    pos = 0
    consecutive = 0
    for ch in q:
        found = t.find(ch, pos)
        if found < 0:
            return 0
        if found == pos:
            consecutive += 1
            score += 18 + consecutive * 6
        else:
            consecutive = 0
            if found == 0 or t[found - 1] in (" ", "_", "-", "/", "\\"):
                score += 14
            else:
                score += 6
        pos = found + 1
    return score


class CommandPaletteDialog(QDialog):
    """Modal Ctrl+K command palette backed by an in-memory index and 90 ms debounce."""

    def __init__(self, entries: list[PaletteEntry], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Палитра команд")
        self.setModal(True)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.resize(620, 440)

        self._entries: list[PaletteEntry] = list(entries)
        self._filtered: list[PaletteEntry] = []

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(90)
        self._debounce.timeout.connect(self._run_filter)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)

        panel = QFrame(self)
        panel.setObjectName("CardPopover")
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(14, 14, 14, 12)
        pl.setSpacing(10)

        top = QHBoxLayout()
        lbl = QLabel("⌘ Палитра команд")
        lbl.setObjectName("SectionTitle")
        hint = QLabel("↑/↓ выбор · Enter запуск · Esc закрыть")
        hint.setObjectName("ToolMeta")
        top.addWidget(lbl, 1)
        top.addWidget(hint)
        pl.addLayout(top)

        self.input = QLineEdit(panel)
        self.input.setPlaceholderText("Поиск инструмента, вкладки, команды или недавнего файла...")
        self.input.setMinimumHeight(38)
        self.input.textChanged.connect(lambda: self._debounce.start())
        self.input.installEventFilter(self)
        pl.addWidget(self.input)

        self.results = QListWidget(panel)
        self.results.setSpacing(2)
        self.results.itemActivated.connect(self._activate_selected)
        pl.addWidget(self.results, 1)

        outer.addWidget(panel)
        self._run_filter()
        self.input.setFocus()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.input and isinstance(event, QKeyEvent) and event.type() == QKeyEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Down:
                row = self.results.currentRow()
                if row + 1 < self.results.count():
                    self.results.setCurrentRow(row + 1)
                return True
            if key == Qt.Key.Key_Up:
                row = self.results.currentRow()
                if row > 0:
                    self.results.setCurrentRow(row - 1)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._activate_selected()
                return True
            if key == Qt.Key.Key_Escape:
                self.reject()
                return True
        return super().eventFilter(obj, event)

    def _run_filter(self) -> None:
        query = self.input.text()
        if not query.strip():
            matched = self._entries[:60]
        else:
            scored: list[tuple[int, PaletteEntry]] = []
            for e in self._entries:
                sc = fuzzy_score(query, e.search_blob)
                if sc > 0:
                    scored.append((sc, e))
            scored.sort(key=lambda x: (-x[0], x[1].title.lower()))
            matched = [e for _, e in scored[:60]]

        self._filtered = matched
        self.results.clear()
        for entry in matched:
            sub = f"  —  {entry.subtitle}" if entry.subtitle else ""
            item = QListWidgetItem(f"[{entry.category}]  {entry.title}{sub}")
            item.setData(Qt.ItemDataRole.UserRole, entry.id)
            self.results.addItem(item)
        if matched:
            self.results.setCurrentRow(0)

    def _activate_selected(self) -> None:
        row = self.results.currentRow()
        if not (0 <= row < len(self._filtered)):
            return
        entry = self._filtered[row]
        self.accept()
        try:
            entry.callback()
        except Exception:
            pass
