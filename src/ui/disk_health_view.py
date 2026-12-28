"""Disk Health UI view: SMART status, interactive Treemap space analyzer, and SHA-256 duplicates to quarantine."""

from __future__ import annotations

import threading
from pathlib import Path

from PyQt6.QtCore import QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics, QMouseEvent, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.action_journal import get_action_journal
from src.disk_health import PhysicalDiskHealth, query_physical_disks_health, query_physical_disks_health_elevated
from src.disk_sweep.drives import list_drives
from src.disk_sweep.models import DirectoryNode, DuplicateGroup, ScanProfile, ScanProfileKind, format_bytes
from src.disk_sweep.quarantine import QuarantineManager
from src.disk_sweep.rules import RulesEngine
from src.disk_sweep.safety import SafetyGuard
from src.disk_sweep.scanner import DiskScanner
from src.disk_sweep.storage import DiskSweepStorage
from src.models import ThemeConfig

_PALETTE = ("#6C8CFF", "#34D399", "#F59E0B", "#EC4899", "#8B5CF6", "#06B6D4", "#F87171", "#10B981")


class TreemapWidget(QWidget):
    """Interactive QPainter treemap of directory sizes; click to drill down."""

    node_clicked = pyqtSignal(object)  # DirectoryNode

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(240)
        self.setMouseTracking(True)
        self._node: DirectoryNode | None = None
        self._rects: list[tuple[QRectF, DirectoryNode]] = []
        self._hover_idx = -1
        self._bg = QColor("#1A1D24")
        self._text = QColor("#FFFFFF")

    def set_theme(self, theme: ThemeConfig) -> None:
        self._bg = QColor(theme.bg_input)
        self._text = QColor(theme.text_primary)
        self.update()

    def set_root_node(self, node: DirectoryNode | None) -> None:
        self._node = node
        self._hover_idx = -1
        self._layout_rects()
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_rects()

    def _layout_rects(self) -> None:
        self._rects.clear()
        if not self._node:
            return
        items = [c for c in self._node.children if c.total_size_bytes > 0][:24]
        if not items and self._node.total_size_bytes > 0:
            items = [
                DirectoryNode(
                    path=self._node.path,
                    name=f"[Файлы в папке: {self._node.name}]",
                    total_size_bytes=self._node.total_size_bytes,
                    file_count=self._node.file_count,
                    share_percent=100.0,
                )
            ]
        total = sum(c.total_size_bytes for c in items)
        if total <= 0:
            return
        rx, ry, rw, rh = 4.0, 4.0, max(10.0, float(self.width() - 8)), max(10.0, float(self.height() - 8))
        remaining = total
        for i, child in enumerate(items):
            if rw <= 2 or rh <= 2:
                break
            frac = child.total_size_bytes / max(1, remaining)
            remaining -= child.total_size_bytes
            if i == len(items) - 1:
                self._rects.append((QRectF(rx, ry, rw, rh), child))
                break
            if rw >= rh:
                cw = max(2.0, rw * frac)
                self._rects.append((QRectF(rx, ry, cw - 2, rh), child))
                rx += cw
                rw -= cw
            else:
                ch = max(2.0, rh * frac)
                self._rects.append((QRectF(rx, ry, rw, ch - 2), child))
                ry += ch
                rh -= ch

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), self._bg)
        if not self._rects:
            p.setPen(self._text)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Запустите анализ папки или диска для построения карты места")
            p.end()
            return
        for idx, (rect, child) in enumerate(self._rects):
            col = QColor(_PALETTE[idx % len(_PALETTE)])
            col.setAlpha(220 if idx == self._hover_idx else 170)
            p.setBrush(col)
            p.setPen(QPen(QColor("#FFFFFF") if idx == self._hover_idx else self._bg, 1.5))
            p.drawRoundedRect(rect, 6, 6)
            if rect.width() >= 68 and rect.height() >= 34:
                p.setPen(QColor("#FFFFFF"))
                fm = QFontMetrics(p.font())
                max_w = int(max(12.0, rect.width() - 12))
                name_txt = fm.elidedText(child.name, Qt.TextElideMode.ElideRight, max_w)
                size_txt = fm.elidedText(format_bytes(child.total_size_bytes), Qt.TextElideMode.ElideRight, max_w)
                p.drawText(rect.adjusted(6, 4, -6, -4), Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft, f"{name_txt}\n{size_txt}")
        p.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        hit = -1
        for idx, (rect, child) in enumerate(self._rects):
            if rect.contains(pos):
                hit = idx
                self.setToolTip(f"{child.path}\n{format_bytes(child.total_size_bytes)} ({child.share_percent:.1f}%)")
                break
        if hit != self._hover_idx:
            self._hover_idx = hit
            self.update()
        if hit < 0:
            self.setToolTip("")
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and 0 <= self._hover_idx < len(self._rects):
            _rect, child = self._rects[self._hover_idx]
            if child.children:
                self.node_clicked.emit(child)
        super().mousePressEvent(event)


class DiskHealthView(QWidget):
    _smart_ready = pyqtSignal(object, str)
    _scan_progress = pyqtSignal(str, int)
    _space_done = pyqtSignal(object, str)
    _dup_done = pyqtSignal(object, str)

    def __init__(self, theme: ThemeConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = theme
        self._space_cancel = threading.Event()
        self._dup_cancel = threading.Event()
        self._nav_stack: list[DirectoryNode] = []
        self._current_children_map: dict[str, DirectoryNode] = {}
        self._dup_groups: list[DuplicateGroup] = []
        self._smart_ready.connect(self._on_smart_ready)
        self._scan_progress.connect(self._on_scan_progress)
        self._space_done.connect(self._on_space_done)
        self._dup_done.connect(self._on_dup_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(2)
        title = QLabel("Здоровье дисков и место")
        title.setObjectName("PageTitle")
        self.status_lbl = QLabel("SMART-диагностика, карта занятого места (Treemap) и дубликаты через карантин")
        self.status_lbl.setObjectName("PageSubtitle")
        col.addWidget(title)
        col.addWidget(self.status_lbl)
        head.addLayout(col, 1)
        root.addLayout(head)

        self.tabs = QTabWidget(self)
        root.addWidget(self.tabs, 1)

        # Tab 1: SMART
        smart_tab = QWidget()
        stl = QVBoxLayout(smart_tab)
        st_bar = QHBoxLayout()
        st_bar.setSpacing(8)
        self.btn_smart = QPushButton("Обновить SMART")
        self.btn_smart.setObjectName("AccentBtn")
        self.btn_smart.clicked.connect(lambda: self.refresh_smart(elevated=False))
        self.btn_smart_uac = QPushButton("Расширенный SMART [UAC]")
        self.btn_smart_uac.setToolTip("Запросить температуру, износ и PredictFailure с правами администратора")
        self.btn_smart_uac.clicked.connect(lambda: self.refresh_smart(elevated=True))
        st_bar.addWidget(self.btn_smart)
        st_bar.addWidget(self.btn_smart_uac)
        st_bar.addStretch(1)
        stl.addLayout(st_bar)
        self.smart_table = QTableWidget(0, 7)
        self.smart_table.setHorizontalHeaderLabels(["Модель", "Тип", "Шина", "Объём", "Здоровье", "Темп.", "Износ / Отказ"])
        self.smart_table.setAlternatingRowColors(True)
        self.smart_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.smart_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.smart_table.setWordWrap(False)
        self.smart_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.smart_table.verticalHeader().setVisible(False)
        self.smart_table.verticalHeader().setDefaultSectionSize(32)
        shdr = self.smart_table.horizontalHeader()
        shdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        shdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        shdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        shdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        shdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        shdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        shdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Interactive)
        self.smart_table.setColumnWidth(1, 78)
        self.smart_table.setColumnWidth(2, 84)
        self.smart_table.setColumnWidth(3, 98)
        self.smart_table.setColumnWidth(4, 108)
        self.smart_table.setColumnWidth(5, 82)
        self.smart_table.setColumnWidth(6, 160)
        stl.addWidget(self.smart_table, 1)
        self.tabs.addTab(smart_tab, "SMART")

        # Tab 2: Space Analyzer + Treemap (fast, no SHA-256 hashing)
        space_tab = QWidget()
        spl = QVBoxLayout(space_tab)
        sp_row1 = QHBoxLayout()
        sp_row1.setSpacing(8)
        self.target_combo = QComboBox()
        self.target_combo.setMinimumWidth(200)
        for drv in list_drives(include_recycle_bin=False):
            self.target_combo.addItem(f"{drv.letter}\\ ({drv.label})", f"{drv.letter}\\")
        btn_browse = QPushButton("Папка...")
        btn_browse.clicked.connect(lambda: self._pick_folder(self.target_combo))
        sp_row1.addWidget(self.target_combo, 1)
        sp_row1.addWidget(btn_browse)
        spl.addLayout(sp_row1)

        sp_row2 = QHBoxLayout()
        sp_row2.setSpacing(8)
        self.btn_analyze = QPushButton("Анализировать место")
        self.btn_analyze.setObjectName("AccentBtn")
        self.btn_analyze.clicked.connect(self._start_space_analysis)
        self.btn_up = QPushButton("↑ Наверх")
        self.btn_up.setEnabled(False)
        self.btn_up.clicked.connect(self._drill_up)
        self.btn_space_cancel = QPushButton("Отмена")
        self.btn_space_cancel.setEnabled(False)
        self.btn_space_cancel.clicked.connect(lambda: self._space_cancel.set())
        sp_row2.addWidget(self.btn_analyze)
        sp_row2.addWidget(self.btn_up)
        sp_row2.addWidget(self.btn_space_cancel)
        sp_row2.addStretch(1)
        spl.addLayout(sp_row2)

        self.space_progress = QProgressBar()
        self.space_progress.setRange(0, 100)
        self.space_progress.setValue(0)
        self.space_progress.setTextVisible(False)
        self.space_progress.hide()
        spl.addWidget(self.space_progress)

        space_split = QSplitter(Qt.Orientation.Vertical)
        space_split.setChildrenCollapsible(False)
        space_split.setHandleWidth(6)

        self.treemap = TreemapWidget(space_tab)
        self.treemap.set_theme(theme)
        self.treemap.node_clicked.connect(self._drill_down)
        space_split.addWidget(self.treemap)

        self.size_tree = QTreeWidget(space_tab)
        self.size_tree.setMinimumHeight(140)
        self.size_tree.setHeaderLabels(["Папка", "Размер", "Доля", "Файлов"])
        self.size_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.size_tree.itemDoubleClicked.connect(self._on_size_tree_double_click)
        space_split.addWidget(self.size_tree)
        space_split.setStretchFactor(0, 3)
        space_split.setStretchFactor(1, 2)
        space_split.setSizes([280, 200])
        spl.addWidget(space_split, 1)
        self.tabs.addTab(space_tab, "Анализ места (Treemap)")

        # Tab 3: Duplicates -> Quarantine (independent scan)
        dup_tab = QWidget()
        dl = QVBoxLayout(dup_tab)
        d_row1 = QHBoxLayout()
        d_row1.setSpacing(8)
        self.dup_target_combo = QComboBox()
        self.dup_target_combo.setMinimumWidth(200)
        for drv in list_drives(include_recycle_bin=False):
            self.dup_target_combo.addItem(f"{drv.letter}\\ ({drv.label})", f"{drv.letter}\\")
        btn_dup_browse = QPushButton("Папка...")
        btn_dup_browse.clicked.connect(lambda: self._pick_folder(self.dup_target_combo))
        d_row1.addWidget(self.dup_target_combo, 1)
        d_row1.addWidget(btn_dup_browse)
        dl.addLayout(d_row1)

        d_bar = QHBoxLayout()
        d_bar.setSpacing(8)
        self.btn_dup_scan = QPushButton("Найти дубликаты")
        self.btn_dup_scan.setObjectName("AccentBtn")
        self.btn_dup_scan.clicked.connect(self._start_dup_scan)
        self.btn_dup_cancel = QPushButton("Отмена")
        self.btn_dup_cancel.setEnabled(False)
        self.btn_dup_cancel.clicked.connect(lambda: self._dup_cancel.set())
        self.btn_dup_quarantine = QPushButton("В карантин")
        self.btn_dup_quarantine.setObjectName("DangerBtn")
        self.btn_dup_quarantine.clicked.connect(self._quarantine_duplicates)
        d_bar.addWidget(self.btn_dup_scan)
        d_bar.addWidget(self.btn_dup_cancel)
        d_bar.addStretch(1)
        d_bar.addWidget(self.btn_dup_quarantine)
        dl.addLayout(d_bar)

        self.dup_progress = QProgressBar()
        self.dup_progress.setRange(0, 100)
        self.dup_progress.setValue(0)
        self.dup_progress.setTextVisible(False)
        self.dup_progress.hide()
        dl.addWidget(self.dup_progress)

        self.dup_tree = QTreeWidget(dup_tab)
        self.dup_tree.setHeaderLabels(["Группа / Файл", "Размер", "SHA-256"])
        self.dup_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        dl.addWidget(self.dup_tree, 1)
        self.tabs.addTab(dup_tab, "Дубликаты (SHA-256)")

        self.refresh_smart(elevated=False)

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        self.treemap.set_theme(theme)

    def cleanup(self) -> None:
        self._space_cancel.set()
        self._dup_cancel.set()

    def refresh_smart(self, *, elevated: bool = False) -> None:
        self.btn_smart.setEnabled(False)
        self.btn_smart_uac.setEnabled(False)
        self.status_lbl.setText(
            "Запрос расширенного SMART [UAC]..." if elevated else "Опрос SMART-статуса физических дисков..."
        )

        def _worker() -> None:
            try:
                if elevated:
                    ok, disks, err = query_physical_disks_health_elevated()
                    self._smart_ready.emit(disks if ok else [], err if not ok else "")
                else:
                    disks = query_physical_disks_health()
                    self._smart_ready.emit(disks, "")
            except Exception as exc:
                self._smart_ready.emit([], str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_smart_ready(self, disks_obj: object, err: str) -> None:
        self.btn_smart.setEnabled(True)
        self.btn_smart_uac.setEnabled(True)
        if err:
            self.status_lbl.setText(f"Ошибка SMART: {err}")
            QMessageBox.warning(self, "SMART", err)
            return
        disks: list[PhysicalDiskHealth] = list(disks_obj) if isinstance(disks_obj, list) else []
        self.smart_table.setRowCount(len(disks))
        for r, d in enumerate(disks):
            temp_txt = f"{d.temperature_c} °C" if d.temperature_c is not None else "—"
            wear_parts = []
            if d.wear_percent is not None:
                wear_parts.append(f"Износ {d.wear_percent}%")
            if d.predict_failure is True:
                wear_parts.append("РИСК ОТКАЗА")
            elif d.predict_failure is False:
                wear_parts.append("Норма")
            vals = [d.model, d.media_type, d.bus_type, f"{d.size_gb:.1f} ГБ", d.health_status, temp_txt, ", ".join(wear_parts) or "—"]
            for c, val in enumerate(vals):
                item = QTableWidgetItem(val)
                item.setToolTip(val)
                if c == 4:
                    item.setForeground(QColor(self._theme.status_running if d.health_status.lower() == "healthy" else self._theme.status_error))
                self.smart_table.setItem(r, c, item)
        self.status_lbl.setText(f"Обнаружено физических дисков: {len(disks)}")

    def _pick_folder(self, combo: QComboBox) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Выберите папку для анализа")
        if folder:
            combo.addItem(folder, folder)
            combo.setCurrentIndex(combo.count() - 1)

    def _on_scan_progress(self, msg: str, _files: int) -> None:
        self.status_lbl.setText(msg)

    def _start_space_analysis(self) -> None:
        target = str(self.target_combo.currentData() or "").strip()
        if not target or not Path(target).exists():
            return
        self._space_cancel.clear()
        self.btn_analyze.setEnabled(False)
        self.btn_space_cancel.setEnabled(True)
        self.space_progress.setRange(0, 0)
        self.space_progress.show()

        def _worker() -> None:
            try:
                storage = DiskSweepStorage()
                safety = SafetyGuard(storage.base_dir)
                scanner = DiskScanner(safety, RulesEngine([]))
                prof = ScanProfile(
                    id="space-scan",
                    name="Space",
                    description="",
                    kind=ScanProfileKind.CUSTOM,
                    use_rules=False,
                    build_directory_tree=True,
                    find_duplicates=False,
                )
                res = scanner.scan(
                    prof,
                    target_roots=[target],
                    cancel_event=self._space_cancel,
                    progress_cb=lambda p: self._scan_progress.emit(f"{p.phase} {p.files_scanned} ф. ({p.current_path})", int(p.files_scanned)),
                )
                self._space_done.emit(res, "")
            except Exception as exc:
                self._space_done.emit(None, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_space_done(self, res: object, err: str) -> None:
        self.btn_analyze.setEnabled(True)
        self.btn_space_cancel.setEnabled(False)
        self.space_progress.setRange(0, 100)
        self.space_progress.setValue(0)
        self.space_progress.hide()
        if err or res is None:
            self.status_lbl.setText(f"Ошибка анализа: {err}")
            return
        self._nav_stack.clear()
        if res.directory_tree:
            self._show_node(res.directory_tree[0], push=True)
        self.status_lbl.setText(
            f"Анализ места завершён: {res.total_files_scanned} файлов"
            + (" (отменено)" if res.was_cancelled else "")
        )

    def _start_dup_scan(self) -> None:
        target = str(self.dup_target_combo.currentData() or "").strip()
        if not target or not Path(target).exists():
            return
        self._dup_cancel.clear()
        self.btn_dup_scan.setEnabled(False)
        self.btn_dup_cancel.setEnabled(True)
        self.dup_progress.setRange(0, 0)
        self.dup_progress.show()

        def _worker() -> None:
            try:
                storage = DiskSweepStorage()
                safety = SafetyGuard(storage.base_dir)
                scanner = DiskScanner(safety, RulesEngine([]))
                prof = ScanProfile(
                    id="dup-scan",
                    name="Duplicates",
                    description="",
                    kind=ScanProfileKind.CUSTOM,
                    use_rules=False,
                    build_directory_tree=False,
                    find_duplicates=True,
                    min_duplicate_bytes=1024 * 1024,
                )
                res = scanner.scan(
                    prof,
                    target_roots=[target],
                    cancel_event=self._dup_cancel,
                    progress_cb=lambda p: self._scan_progress.emit(f"{p.phase} {p.files_scanned} ф. ({p.current_path})", int(p.files_scanned)),
                )
                self._dup_done.emit(res, "")
            except Exception as exc:
                self._dup_done.emit(None, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_dup_done(self, res: object, err: str) -> None:
        self.btn_dup_scan.setEnabled(True)
        self.btn_dup_cancel.setEnabled(False)
        self.dup_progress.setRange(0, 100)
        self.dup_progress.setValue(0)
        self.dup_progress.hide()
        if err or res is None:
            self.status_lbl.setText(f"Ошибка поиска дубликатов: {err}")
            return
        self._dup_groups = list(res.duplicate_groups)
        self._render_duplicates()
        self.status_lbl.setText(
            f"Найдено дубликатов: {len(self._dup_groups)} групп ({res.total_files_scanned} файлов проверено)"
            + (" (отменено)" if res.was_cancelled else "")
        )

    def _show_node(self, node: DirectoryNode, *, push: bool = False) -> None:
        if push:
            self._nav_stack.append(node)
        self.btn_up.setEnabled(len(self._nav_stack) > 1)
        self.treemap.set_root_node(node)
        self.size_tree.clear()
        self._current_children_map.clear()
        for ch in node.children[:100]:
            tw = QTreeWidgetItem([ch.name, format_bytes(ch.total_size_bytes), f"{ch.share_percent:.1f}%", str(ch.file_count)])
            tw.setData(0, Qt.ItemDataRole.UserRole, ch.path)
            self._current_children_map[ch.path] = ch
            self.size_tree.addTopLevelItem(tw)

    def _on_size_tree_double_click(self, item: QTreeWidgetItem, _col: int) -> None:
        path = str(item.data(0, Qt.ItemDataRole.UserRole) or "")
        node = self._current_children_map.get(path)
        if node and node.children:
            self._drill_down(node)

    def _drill_down(self, node: DirectoryNode) -> None:
        self._show_node(node, push=True)

    def _drill_up(self) -> None:
        if len(self._nav_stack) > 1:
            self._nav_stack.pop()
            self._show_node(self._nav_stack[-1], push=False)

    def _render_duplicates(self) -> None:
        self.dup_tree.clear()
        for g in self._dup_groups[:300]:
            grp = QTreeWidgetItem([f"Группа {g.group_id} ({len(g.files)} копий, лишних {format_bytes(g.wasted_bytes)})", format_bytes(g.file_size_bytes), g.sha256[:16]])
            for idx, f in enumerate(g.files):
                ch = QTreeWidgetItem([f.path, format_bytes(f.size_bytes), ""])
                ch.setData(0, Qt.ItemDataRole.UserRole, f.path)
                ch.setFlags(ch.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                ch.setCheckState(0, Qt.CheckState.Unchecked if idx == 0 else Qt.CheckState.Checked)
                grp.addChild(ch)
            self.dup_tree.addTopLevelItem(grp)
        self.dup_tree.expandToDepth(0)

    def _quarantine_duplicates(self) -> None:
        paths: list[str] = []
        for i in range(self.dup_tree.topLevelItemCount()):
            grp = self.dup_tree.topLevelItem(i)
            for j in range(grp.childCount()):
                ch = grp.child(j)
                if ch.checkState(0) == Qt.CheckState.Checked:
                    paths.append(str(ch.data(0, Qt.ItemDataRole.UserRole) or ""))
        if not paths:
            QMessageBox.information(self, "Дубликаты", "Нет отмеченных копий.")
            return
        ans = QMessageBox.question(
            self,
            "Отправка в карантин",
            f"Переместить {len(paths)} дубликатов в карантин DiskSweep?\n(Их можно восстановить из карантина или журнала.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        storage = DiskSweepStorage()
        safety = SafetyGuard(storage.base_dir)
        qm = QuarantineManager(storage.quarantine_dir, safety)
        from src.disk_sweep.models import ScanItem

        session = qm.create_session("disk-health-duplicates")
        moved = 0
        for p in paths:
            if Path(p).exists():
                res = qm.move_item_to_quarantine(session, ScanItem(path=p, size_bytes=Path(p).stat().st_size))
                if res.success:
                    moved += 1
        qm.finalize_session(session)
        if moved > 0:
            get_action_journal().log(
                "quarantine_duplicates",
                f"Дубликаты отправлены в карантин ({moved})",
                f"Сессия: {session.session_id}",
                undo_kind="quarantine_session",
                undo_payload={"session_id": session.session_id},
            )
        QMessageBox.information(self, "Карантин", f"Перемещено в карантин: {moved}.")
