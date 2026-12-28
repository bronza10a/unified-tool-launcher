"""Installed Software UI view with leftover quarantine search and optional winget support."""

from __future__ import annotations

import os
import threading

from PyQt6.QtCore import QAbstractTableModel, QItemSelectionModel, QModelIndex, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from src.disk_sweep.models import format_bytes
from src.models import ThemeConfig
from src.software_manager import (
    InstalledProgram,
    find_leftover_folders,
    is_winget_available,
    launch_uninstaller,
    list_installed_programs,
    quarantine_leftovers,
    winget_install_batch,
    winget_upgrade_all,
)
from src.win_utils import open_in_explorer

_HEADERS = ["Название", "Версия", "Издатель", "Размер", "Область"]


class _SoftwareModel(QAbstractTableModel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[InstalledProgram] = []

    def set_rows(self, rows: list[InstalledProgram]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def program_at(self, row: int) -> InstalledProgram | None:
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
        p = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return p.name
            if col == 1:
                return p.version
            if col == 2:
                return p.publisher
            if col == 3:
                return p.formatted_size
            if col == 4:
                return p.scope
        elif role == Qt.ItemDataRole.TextAlignmentRole and col == 3:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        elif role == Qt.ItemDataRole.ToolTipRole:
            vals = (p.name, p.version, p.publisher, p.formatted_size, p.scope)
            return str(vals[col] or "")
        return None


class SoftwareView(QWidget):
    _loaded = pyqtSignal(object, bool)
    _leftovers_ready = pyqtSignal(str, object)
    _winget_done = pyqtSignal(bool, str)

    def __init__(self, theme: ThemeConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = theme
        self._programs: list[InstalledProgram] = []
        self._winget_cancel = threading.Event()
        self._selected_name: str | None = None
        self._restoring_sel = False
        self._loaded.connect(self._on_loaded)
        self._leftovers_ready.connect(self._on_leftovers_ready)
        self._winget_done.connect(self._on_winget_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(2)
        title = QLabel("Установленные программы")
        title.setObjectName("PageTitle")
        self.status_lbl = QLabel("Реестр Uninstall, поиск остатков в карантин DiskSweep")
        self.status_lbl.setObjectName("PageSubtitle")
        col.addWidget(title)
        col.addWidget(self.status_lbl)
        head.addLayout(col, 1)

        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.clicked.connect(self.reload)
        head.addWidget(self.refresh_btn)

        self.open_dir_btn = QPushButton("Открыть папку")
        self.open_dir_btn.clicked.connect(self._open_selected_dir)
        head.addWidget(self.open_dir_btn)

        self.leftovers_btn = QPushButton("Найти остатки...")
        self.leftovers_btn.clicked.connect(self._scan_leftovers)
        head.addWidget(self.leftovers_btn)

        self.uninstall_btn = QPushButton("Удалить")
        self.uninstall_btn.setObjectName("DangerBtn")
        self.uninstall_btn.clicked.connect(self._uninstall_selected)
        head.addWidget(self.uninstall_btn)
        root.addLayout(head)

        # Optional winget bar (hidden if winget is not installed)
        self.winget_bar = QFrame()
        self.winget_bar.setObjectName("PanelCard")
        wl = QHBoxLayout(self.winget_bar)
        wl.setContentsMargins(14, 10, 14, 10)
        wl.setSpacing(8)
        wl.addWidget(QLabel("winget:"))
        self.btn_winget_upgrade = QPushButton("Обновить всё")
        self.btn_winget_upgrade.setObjectName("AccentBtn")
        self.btn_winget_upgrade.clicked.connect(self._winget_upgrade_all)
        self.btn_winget_batch = QPushButton("Пакетная установка...")
        self.btn_winget_batch.clicked.connect(self._winget_batch_install)
        self.btn_winget_cancel = QPushButton("Отмена")
        self.btn_winget_cancel.setEnabled(False)
        self.btn_winget_cancel.clicked.connect(lambda: self._winget_cancel.set())
        wl.addWidget(self.btn_winget_upgrade)
        wl.addWidget(self.btn_winget_batch)
        wl.addWidget(self.btn_winget_cancel)
        wl.addStretch(1)
        self.winget_bar.hide()
        root.addWidget(self.winget_bar)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Поиск по названию или издателю...")
        self.search_edit.textChanged.connect(self._apply_filter)
        root.addWidget(self.search_edit)

        self.model = _SoftwareModel(self)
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
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(1, 125)
        self.table.setColumnWidth(2, 210)
        self.table.setColumnWidth(3, 100)
        self.table.setColumnWidth(4, 100)
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        root.addWidget(self.table, 1)

        self.reload()

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme

    def cleanup(self) -> None:
        self._winget_cancel.set()

    def reload(self) -> None:
        self.status_lbl.setText("Чтение списка программ из реестра...")

        def _worker() -> None:
            progs = list_installed_programs()
            has_wg = is_winget_available()
            self._loaded.emit(progs, has_wg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_loaded(self, progs: object, has_winget: bool) -> None:
        self._programs = list(progs) if isinstance(progs, list) else []
        self._apply_filter()
        self.winget_bar.setVisible(bool(has_winget))
        self.status_lbl.setText(f"Программ: {len(self._programs)}" + (" · winget доступен" if has_winget else " · winget не найден"))

    def _on_selection_changed(self) -> None:
        if self._restoring_sel:
            return
        sel = self.table.selectionModel().selectedRows()
        if sel:
            p = self.model.program_at(sel[0].row())
            self._selected_name = p.name if p else None
        else:
            self._selected_name = None

    def _apply_filter(self) -> None:
        q = self.search_edit.text().strip().lower()
        rows = [
            p for p in self._programs
            if not q or q in f"{p.name} {p.publisher}".lower()
        ]
        keep_name = self._selected_name
        self._restoring_sel = True
        try:
            self.model.set_rows(rows)
            target_row = -1
            if keep_name:
                for i, p in enumerate(rows):
                    if p.name == keep_name:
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
                self._selected_name = rows[target_row].name
            else:
                self._selected_name = None
        finally:
            self._restoring_sel = False

    def _selected_program(self) -> InstalledProgram | None:
        sel = self.table.selectionModel().selectedRows()
        if sel:
            return self.model.program_at(sel[0].row())
        if self._selected_name:
            for idx in range(self.model.rowCount()):
                p = self.model.program_at(idx)
                if p and p.name == self._selected_name:
                    return p
        return None

    def _open_selected_dir(self) -> None:
        prog = self._selected_program()
        if not prog:
            QMessageBox.information(self, "Программы", "Выберите программу в таблице.")
            return
        loc = (prog.install_location or "").strip().strip('"')
        if not loc or not os.path.exists(loc):
            QMessageBox.information(
                self,
                "Программы",
                f"Для «{prog.name}» в реестре не указана папка установки.",
            )
            return
        open_in_explorer(loc)

    def _uninstall_selected(self) -> None:
        prog = self._selected_program()
        if not prog:
            QMessageBox.information(self, "Программы", "Выберите программу в таблице.")
            return
        ans = QMessageBox.question(
            self,
            "Удаление программы",
            f"Запустить штатный деинсталлятор «{prog.name}»?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        ok, msg = launch_uninstaller(prog)
        if ok:
            QMessageBox.information(self, "Удаление", msg)
        else:
            QMessageBox.warning(self, "Ошибка", msg)

    def _scan_leftovers(self) -> None:
        prog = self._selected_program()
        default_name = prog.name if prog else ""
        name, ok = QInputDialog.getText(
            self,
            "Поиск остатков программы",
            "Введите имя удалённой программы (минимум 3 символа):",
            text=default_name,
        )
        if not ok or len(name.strip()) < 3:
            return
        target = name.strip()
        self.status_lbl.setText(f"Поиск остатков для «{target}»...")
        active_names = {p.name for p in self._programs}

        def _worker() -> None:
            found = find_leftover_folders(target, active_names=active_names)
            self._leftovers_ready.emit(target, found)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_leftovers_ready(self, name: str, found_obj: object) -> None:
        found = list(found_obj) if isinstance(found_obj, list) else []
        self.status_lbl.setText(f"Программ: {len(self._programs)}")
        if not found:
            QMessageBox.information(self, "Остатки", f"Папок-остатков для «{name}» не найдено.")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Остатки: {name}")
        dlg.resize(620, 400)
        vl = QVBoxLayout(dlg)
        vl.addWidget(QLabel("Отметьте папки для перемещения в карантин DiskSweep (можно восстановить):"))
        lw = QListWidget(dlg)
        for item in found:
            li = QListWidgetItem(f"{item['path']}  ({format_bytes(int(item['size_bytes']))}, {item['files']} ф.)")
            li.setData(Qt.ItemDataRole.UserRole, item["path"])
            li.setFlags(li.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            li.setCheckState(Qt.CheckState.Unchecked)
            lw.addItem(li)
        vl.addWidget(lw, 1)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.button(QDialogButtonBox.StandardButton.Ok).setText("В карантин")
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        vl.addWidget(btns)
        if dlg.exec():
            chosen = [
                str(lw.item(i).data(Qt.ItemDataRole.UserRole))
                for i in range(lw.count())
                if lw.item(i).checkState() == Qt.CheckState.Checked
            ]
            if chosen:
                _moved, _sid, msg = quarantine_leftovers(chosen)
                QMessageBox.information(self, "Карантин DiskSweep", msg)

    def _winget_upgrade_all(self) -> None:
        ans = QMessageBox.question(
            self,
            "winget upgrade --all",
            "Обновить все доступные пакеты через winget?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._winget_cancel.clear()
        self.btn_winget_upgrade.setEnabled(False)
        self.btn_winget_batch.setEnabled(False)
        self.btn_winget_cancel.setEnabled(True)
        self.status_lbl.setText("Выполняется winget upgrade --all...")

        def _worker() -> None:
            try:
                ok, out = winget_upgrade_all(cancel_event=self._winget_cancel)
                self._winget_done.emit(ok, out)
            except Exception as exc:
                self._winget_done.emit(False, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _winget_batch_install(self) -> None:
        text, ok = QInputDialog.getText(
            self,
            "Пакетная установка winget",
            "Введите ID пакетов через запятую (например: 7zip.7zip, Notepad++.Notepad++):",
        )
        if not ok or not text.strip():
            return
        ids = [x.strip() for x in text.split(",") if x.strip()]
        self._winget_cancel.clear()
        self.btn_winget_upgrade.setEnabled(False)
        self.btn_winget_batch.setEnabled(False)
        self.btn_winget_cancel.setEnabled(True)
        self.status_lbl.setText(f"Установка {len(ids)} пакетов через winget...")

        def _worker() -> None:
            try:
                ok_res, out = winget_install_batch(ids, cancel_event=self._winget_cancel)
                self._winget_done.emit(ok_res, out)
            except Exception as exc:
                self._winget_done.emit(False, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_winget_done(self, ok: bool, out: str) -> None:
        self.btn_winget_upgrade.setEnabled(True)
        self.btn_winget_batch.setEnabled(True)
        self.btn_winget_cancel.setEnabled(False)
        self.status_lbl.setText(f"Программ: {len(self._programs)}")
        if ok:
            QMessageBox.information(self, "winget", out or "Готово.")
        else:
            QMessageBox.warning(self, "winget", out or "Операция завершилась с ошибкой.")
