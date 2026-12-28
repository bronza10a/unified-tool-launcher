"""Startup Manager UI view (Run keys, Startup folders, Scheduled Tasks, Services)."""

from __future__ import annotations

import os
import re
import threading

from PyQt6.QtCore import QAbstractTableModel, QItemSelectionModel, QModelIndex, Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from src.models import ThemeConfig
from src.startup_manager import StartupItem, list_startup_items, set_startup_enabled
from src.win_utils import open_in_explorer

_HEADERS = ["Статус", "Имя", "Источник", "Права", "Команда / Путь"]


class _StartupModel(QAbstractTableModel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[StartupItem] = []
        self._theme: ThemeConfig | None = None

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(_HEADERS) - 1))

    def set_rows(self, rows: list[StartupItem]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def item_at(self, row: int) -> StartupItem | None:
        return self._rows[row] if 0 <= row < len(self._rows) else None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(_HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return _HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        it = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return "Включено" if it.enabled else "Отключено"
            if col == 1:
                return it.name
            if col == 2:
                return it.source
            if col == 3:
                return "UAC" if it.requires_admin else "Обычные"
            if col == 4:
                return it.command
        elif role == Qt.ItemDataRole.ForegroundRole and col == 0 and self._theme is not None:
            return QColor(self._theme.status_running if it.enabled else self._theme.status_stopped)
        elif role == Qt.ItemDataRole.ToolTipRole:
            vals = ("Включено" if it.enabled else "Отключено", it.name, it.source, "UAC" if it.requires_admin else "Обычные", it.command)
            return str(vals[col] or "")
        return None


class StartupView(QWidget):
    _loaded = pyqtSignal(object)
    _toggled = pyqtSignal(bool, str)

    def __init__(self, theme: ThemeConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = theme
        self._items: list[StartupItem] = []
        self._loading = False
        self._selected_id: str | None = None
        self._restoring_sel = False
        self._loaded.connect(self._on_loaded)
        self._toggled.connect(self._on_toggled)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(2)
        title = QLabel("Менеджер автозагрузки")
        title.setObjectName("PageTitle")
        self.status_lbl = QLabel("HKCU/HKLM Run, папки Startup, задачи планировщика и службы")
        self.status_lbl.setObjectName("PageSubtitle")
        col.addWidget(title)
        col.addWidget(self.status_lbl)
        head.addLayout(col, 1)

        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.clicked.connect(self.reload)
        head.addWidget(self.refresh_btn)

        self.open_path_btn = QPushButton("Открыть путь")
        self.open_path_btn.clicked.connect(self._open_selected_path)
        head.addWidget(self.open_path_btn)

        self.toggle_btn = QPushButton("Включить / Выключить")
        self.toggle_btn.setObjectName("AccentBtn")
        self.toggle_btn.clicked.connect(self._toggle_selected)
        head.addWidget(self.toggle_btn)
        root.addLayout(head)

        bar = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Поиск по имени, источнику или команде...")
        self.search_edit.textChanged.connect(self._apply_filter)
        self.chk_sys = QCheckBox("Показать системные задачи и службы")
        self.chk_sys.toggled.connect(lambda: self.reload())
        bar.addWidget(self.search_edit, 1)
        bar.addWidget(self.chk_sys)
        root.addLayout(bar)

        self.model = _StartupModel(self)
        self.model.set_theme(theme)
        self.table = QTableView(self)
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(32)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 110)
        self.table.setColumnWidth(1, 220)
        self.table.setColumnWidth(2, 130)
        self.table.setColumnWidth(3, 92)
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        self.table.doubleClicked.connect(lambda _idx: self._toggle_selected())
        root.addWidget(self.table, 1)

        self.reload()

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        self.model.set_theme(theme)

    def reload(self) -> None:
        if self._loading:
            return
        self._loading = True
        self.status_lbl.setText("Загрузка элементов автозагрузки...")
        show_sys = self.chk_sys.isChecked()

        def _worker() -> None:
            try:
                items = list_startup_items(include_system_tasks=show_sys, include_services=True)
                self._loaded.emit(items)
            except Exception:
                self._loaded.emit([])

        threading.Thread(target=_worker, daemon=True).start()

    def _on_loaded(self, items: object) -> None:
        self._loading = False
        self._items = list(items) if isinstance(items, list) else []
        self._apply_filter()
        self.status_lbl.setText(f"Найдено элементов: {len(self._items)} (все отключения обратимы через журнал)")

    def _on_selection_changed(self) -> None:
        if self._restoring_sel:
            return
        sel = self.table.selectionModel().selectedRows()
        if sel:
            it = self.model.item_at(sel[0].row())
            self._selected_id = it.id if it else None
        else:
            self._selected_id = None

    def _selected_item(self) -> StartupItem | None:
        sel = self.table.selectionModel().selectedRows()
        if sel:
            return self.model.item_at(sel[0].row())
        if self._selected_id:
            for idx in range(self.model.rowCount()):
                it = self.model.item_at(idx)
                if it and it.id == self._selected_id:
                    return it
        return None

    def _apply_filter(self) -> None:
        q = self.search_edit.text().strip().lower()
        rows = [
            it for it in self._items
            if not q or q in f"{it.name} {it.source} {it.command}".lower()
        ]
        keep_id = self._selected_id
        self._restoring_sel = True
        try:
            self.model.set_rows(rows)
            target_row = -1
            if keep_id:
                for i, it in enumerate(rows):
                    if it.id == keep_id:
                        target_row = i
                        break
            if target_row < 0 and rows:
                target_row = 0
            if target_row >= 0:
                idx = self.model.index(target_row, 0)
                self.table.selectionModel().select(
                    idx,
                    QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
                )
                self.table.setCurrentIndex(idx)
                self._selected_id = rows[target_row].id
            else:
                self._selected_id = None
        finally:
            self._restoring_sel = False

    def _extract_command_path(self, command: str) -> str:
        cmd = os.path.expandvars((command or "").strip())
        if not cmd:
            return ""
        if cmd.startswith('"'):
            m = re.match(r'^"([^"]+)"', cmd)
            if m and os.path.exists(m.group(1)):
                return m.group(1)
        if os.path.exists(cmd):
            return cmd
        m = re.match(r'^([A-Za-z]:\\.+?\.(?:exe|bat|cmd|lnk|vbs|ps1|msc))\b', cmd, re.IGNORECASE)
        if m and os.path.exists(m.group(1)):
            return m.group(1)
        first = cmd.split()[0]
        return first if os.path.exists(first) else ""

    def _open_selected_path(self) -> None:
        item = self._selected_item()
        if not item:
            QMessageBox.information(self, "Автозагрузка", "Выберите элемент автозагрузки в таблице.")
            return
        path = self._extract_command_path(item.command)
        if not path:
            QMessageBox.information(
                self,
                "Автозагрузка",
                f"Не удалось определить локальный файл для:\n{item.command}",
            )
            return
        open_in_explorer(path)

    def _toggle_selected(self) -> None:
        item = self._selected_item()
        if not item:
            QMessageBox.information(self, "Автозагрузка", "Выберите элемент автозагрузки в таблице.")
            return
        target_state = not item.enabled
        verb = "Включить" if target_state else "Отключить"
        uac_note = "\n(Потребуются права администратора — UAC)" if item.requires_admin else ""
        ans = QMessageBox.question(
            self,
            f"{verb} элемент автозагрузки",
            f"{verb} «{item.name}» ({item.source})?{uac_note}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.toggle_btn.setEnabled(False)

        def _worker() -> None:
            ok, msg = set_startup_enabled(item, target_state)
            self._toggled.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_toggled(self, ok: bool, msg: str) -> None:
        self.toggle_btn.setEnabled(True)
        if ok:
            self.reload()
        else:
            QMessageBox.warning(self, "Автозагрузка", msg or "Не удалось изменить элемент.")
