"""Virtualized Action Journal view displaying data\\logs\\actions.jsonl with filtering and Undo."""

from __future__ import annotations

from PyQt6.QtCore import QAbstractTableModel, QItemSelectionModel, QModelIndex, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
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

from src.action_journal import ActionJournal, JournalEntry, get_action_journal
from src.models import ThemeConfig
from src.win_utils import open_in_explorer

_HEADERS = ["Время", "Тип", "Действие", "Детали", "Статус"]


class _JournalTableModel(QAbstractTableModel):
    def __init__(self, journal: ActionJournal, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._journal = journal
        self._rows: list[JournalEntry] = []
        self._theme: ThemeConfig | None = None

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, len(_HEADERS) - 1))

    def set_rows(self, rows: list[JournalEntry]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def entry_at(self, row: int) -> JournalEntry | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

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
        entry = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return entry.timestamp
            if col == 1:
                return entry.action_type
            if col == 2:
                return entry.title
            if col == 3:
                return entry.details
            if col == 4:
                if entry.undone:
                    return "Отменено"
                if entry.status == "error":
                    return "Ошибка"
                return "Обратимо" if self._journal.can_undo(entry) else "OK"
        elif role == Qt.ItemDataRole.ForegroundRole and col == 4 and self._theme is not None:
            if entry.undone:
                return QColor(self._theme.text_secondary)
            if entry.status == "error":
                return QColor(self._theme.status_error)
            if self._journal.can_undo(entry):
                return QColor(self._theme.accent)
            return QColor(self._theme.status_running)
        elif role == Qt.ItemDataRole.ToolTipRole:
            status_txt = "Отменено" if entry.undone else ("Ошибка" if entry.status == "error" else ("Обратимо" if self._journal.can_undo(entry) else "OK"))
            vals = (entry.timestamp, entry.action_type, entry.title, entry.details, status_txt)
            return str(vals[col] or "")
        return None


class JournalView(QWidget):
    undo_completed = pyqtSignal(str, bool, str)

    def __init__(
        self,
        theme: ThemeConfig | None = None,
        journal: ActionJournal | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._journal = journal or get_action_journal()
        self._theme = theme
        self._all_entries: list[JournalEntry] = []

        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(120)
        self._filter_timer.timeout.connect(self._apply_filter)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(2)
        title = QLabel("Журнал действий")
        title.setObjectName("PageTitle")
        sub = QLabel("Все изменения и опасные действия сохраняются в data\\logs\\actions.jsonl")
        sub.setObjectName("PageSubtitle")
        col.addWidget(title)
        col.addWidget(sub)
        head.addLayout(col, 1)

        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_btn.clicked.connect(self.reload)
        head.addWidget(self.refresh_btn)

        self.open_file_btn = QPushButton("Открыть файл")
        self.open_file_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_file_btn.clicked.connect(self._open_log_file)
        head.addWidget(self.open_file_btn)

        self.undo_btn = QPushButton("Отменить действие")
        self.undo_btn.setObjectName("AccentBtn")
        self.undo_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_btn.clicked.connect(self._undo_selected)
        head.addWidget(self.undo_btn)
        root.addLayout(head)

        bar = QFrame()
        bar.setObjectName("PanelCard")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(14, 10, 14, 10)
        bl.setSpacing(10)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Поиск по действию или деталям...")
        self.search_edit.textChanged.connect(lambda: self._filter_timer.start())
        bl.addWidget(self.search_edit, 1)

        self.type_combo = QComboBox()
        self.type_combo.setMinimumWidth(185)
        self.type_combo.addItem("Все типы", "")
        self.type_combo.addItem("Только обратимые", "__reversible__")
        self.type_combo.addItem("Только ошибки", "__error__")
        self.type_combo.currentIndexChanged.connect(self._apply_filter)
        bl.addWidget(self.type_combo)

        self.count_label = QLabel("Записей: 0")
        self.count_label.setObjectName("ToolMeta")
        bl.addWidget(self.count_label)
        root.addWidget(bar)

        self.model = _JournalTableModel(self._journal, self)
        if theme is not None:
            self.model.set_theme(theme)
        self.table = QTableView(self)
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, 148)
        self.table.setColumnWidth(1, 138)
        self.table.setColumnWidth(2, 230)
        self.table.setColumnWidth(4, 110)
        self.table.selectionModel().selectionChanged.connect(self._update_undo_state)
        root.addWidget(self.table, 1)

        self.reload()

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        self.model.set_theme(theme)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.reload()

    def reload(self) -> None:
        self._all_entries = self._journal.load_entries(limit=1500)
        self._apply_filter()

    def _apply_filter(self) -> None:
        q = self.search_edit.text().strip().lower()
        mode = str(self.type_combo.currentData() or "")
        rows: list[JournalEntry] = []
        for entry in self._all_entries:
            if mode == "__reversible__" and not self._journal.can_undo(entry):
                continue
            if mode == "__error__" and entry.status != "error":
                continue
            if q:
                hay = f"{entry.action_type} {entry.title} {entry.details} {entry.timestamp}".lower()
                if q not in hay:
                    continue
            rows.append(entry)
        self.model.set_rows(rows)
        self.count_label.setText(f"Записей: {len(rows)}")
        if rows:
            idx = self.model.index(0, 0)
            self.table.selectionModel().select(
                idx,
                QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
            )
            self.table.setCurrentIndex(idx)
        self._update_undo_state()

    def _open_log_file(self) -> None:
        if not self._journal.path.exists():
            QMessageBox.information(self, "Журнал действий", "Файл журнала ещё не создан.")
            return
        open_in_explorer(self._journal.path)

    def _selected_entry(self) -> JournalEntry | None:
        sel = self.table.selectionModel().selectedRows()
        if not sel:
            return None
        return self.model.entry_at(sel[0].row())

    def _update_undo_state(self) -> None:
        entry = self._selected_entry()
        if entry and self._journal.can_undo(entry):
            self.undo_btn.setToolTip("Выполнить откат выбранного действия")
        elif entry and entry.undone:
            self.undo_btn.setToolTip("Это действие уже было отменено")
        else:
            self.undo_btn.setToolTip("Выбранное действие не поддерживает автоматический откат")

    def _undo_selected(self) -> None:
        entry = self._selected_entry()
        if not entry:
            QMessageBox.information(self, "Журнал действий", "Выберите запись в таблице.")
            return
        if entry.undone:
            QMessageBox.information(self, "Журнал действий", "Это действие уже было отменено.")
            return
        if not self._journal.can_undo(entry):
            QMessageBox.information(
                self,
                "Журнал действий",
                "Выбранное действие носит информационный характер или не поддерживает автоматический откат.",
            )
            return
        ans = QMessageBox.question(
            self,
            "Отменить действие",
            f"Выполнить откат действия?\n\n{entry.title}\n{entry.details}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        ok, msg = self._journal.undo(entry.id)
        self.undo_completed.emit(entry.id, ok, msg)
        if ok:
            QMessageBox.information(self, "Откат выполнен", msg)
        else:
            QMessageBox.warning(self, "Ошибка отката", msg)
        self.reload()
