"""Native PyQt6 DiskSweep view integrated with Unified Tool Launcher themes."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFontMetrics
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.disk_sweep.cleaner import CleanerService
from src.disk_sweep.drives import (
    empty_recycle_bin_for_drives,
    extract_drive_letter,
    get_logical_drives_bitmask,
    get_system_drive,
    list_drives,
    query_recycle_bin,
)
from src.disk_sweep.locks import LocksInspector
from src.disk_sweep.models import (
    CleanupActionMode,
    CleanupExecutionResult,
    CleanupRule,
    DirectoryNode,
    DriveInfo,
    DriveKind,
    DryRunPlan,
    DuplicateKeepStrategy,
    QuarantineSession,
    RiskLevel,
    RunHistoryEntry,
    ScanItem,
    ScanProfile,
    ScanProfileKind,
    ScanProgress,
    ScanResult,
    format_bytes,
)
from src.disk_sweep.quarantine import QuarantineManager
from src.disk_sweep.rules import RulesEngine, create_default_profiles, create_default_rules
from src.disk_sweep.safety import SafetyGuard
from src.disk_sweep.scanner import DiskScanner, choose_duplicate_paths_to_remove
from src.disk_sweep.storage import DiskSweepStorage
from src.models import ThemeConfig
from src.ui.flow_layout import FlowLayout
from src.ui.widgets import StyledMenu
from src.win_utils import open_in_explorer


def _make_table(headers: list[str], stretch_col: int = -1) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setAlternatingRowColors(True)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setWordWrap(False)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(30)
    hdr = table.horizontalHeader()
    for i in range(len(headers)):
        mode = QHeaderView.ResizeMode.Stretch if i == stretch_col else QHeaderView.ResizeMode.Interactive
        hdr.setSectionResizeMode(i, mode)
    return table


def _fit_cols(table: QTableWidget, mins: tuple[int, ...]) -> None:
    fm = QFontMetrics(table.font())
    h_fm = QFontMetrics(table.horizontalHeader().font())
    for col, min_w in enumerate(mins):
        if col >= table.columnCount():
            break
        if table.horizontalHeader().sectionResizeMode(col) == QHeaderView.ResizeMode.Stretch:
            continue
        hdr_item = table.horizontalHeaderItem(col)
        hdr_text = hdr_item.text() if hdr_item is not None else ""
        needed = max(min_w, h_fm.horizontalAdvance(hdr_text) + 26)
        for row in range(min(table.rowCount(), 120)):
            item = table.item(row, col)
            if item is not None:
                needed = max(needed, fm.horizontalAdvance(item.text()) + 26)
        table.setColumnWidth(col, min(needed, 340))


def _set_cell(
    table: QTableWidget,
    row: int,
    col: int,
    text: str,
    align_right: bool = False,
    color: str | None = None,
) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setToolTip(text)
    if align_right:
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    if color:
        item.setForeground(QColor(color))
    table.setItem(row, col, item)
    return item


class _AddRuleDialog(QDialog):
    """Simple dialog to add a custom cleanup rule."""

    def __init__(self, safety: SafetyGuard, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._safety = safety
        self.result_rule: CleanupRule | None = None
        self.setWindowTitle("Новое правило очистки")
        self.resize(480, 360)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Например: Кэш проекта")
        form.addRow("Название:", self.name_edit)

        self.cat_edit = QLineEdit("Пользовательские правила")
        form.addRow("Категория:", self.cat_edit)

        path_row = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText(r"Например: C:\Temp\my_cache")
        browse_btn = QPushButton("Обзор...")
        browse_btn.clicked.connect(self._browse)
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(browse_btn)
        form.addRow("Целевая папка:", path_row)

        self.inc_edit = QLineEdit("*")
        self.inc_edit.setPlaceholderText("*.tmp, *.log")
        form.addRow("Маски (через запятую):", self.inc_edit)

        self.age_spin = QSpinBox()
        self.age_spin.setRange(0, 3650)
        self.age_spin.setSuffix(" дн.")
        form.addRow("Мин. возраст:", self.age_spin)

        self.size_spin = QSpinBox()
        self.size_spin.setRange(0, 1024 * 1024)
        self.size_spin.setSuffix(" КБ")
        form.addRow("Мин. размер:", self.size_spin)

        self.risk_combo = QComboBox()
        self.risk_combo.addItem("Safe (низкий риск)", RiskLevel.SAFE.value)
        self.risk_combo.addItem("Review (требует проверки)", RiskLevel.REVIEW.value)
        form.addRow("Уровень риска:", self.risk_combo)

        self.desc_edit = QLineEdit()
        self.desc_edit.setPlaceholderText("Краткое описание (необязательно)")
        form.addRow("Описание:", self.desc_edit)

        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("AccentBtn")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Выберите целевую папку")
        if folder:
            self.path_edit.setText(folder)

    def _accept(self) -> None:
        name = self.name_edit.text().strip()
        raw_path = self.path_edit.text().strip()
        if not name or not raw_path:
            QMessageBox.warning(self, "Проверка", "Укажите название и целевую папку.")
            return
        ok, msg = self._safety.validate_rule_target_path(raw_path, allow_elevated=False)
        if not ok:
            QMessageBox.warning(self, "Безопасность", f"Нельзя добавить эту папку:\n{msg}")
            return
        incs = [x.strip() for x in self.inc_edit.text().split(",") if x.strip()] or ["*"]
        self.result_rule = CleanupRule(
            name=name,
            category=self.cat_edit.text().strip() or "Пользовательские правила",
            description=self.desc_edit.text().strip() or f"Пользовательское правило для {msg}",
            risk_description="Проверьте список находок перед удалением.",
            recreation_cost="Зависит от приложения.",
            risk_level=RiskLevel(str(self.risk_combo.currentData())),
            target_paths=[msg],
            include_patterns=incs,
            min_age_days=self.age_spin.value(),
            min_size_bytes=self.size_spin.value() * 1024,
        )
        self.accept()


def _make_share_bar(percent: float) -> str:
    pct = max(0.0, min(100.0, percent))
    filled = int(round(pct / 10.0))
    return f"{'█' * filled}{'░' * (10 - filled)} {pct:.1f}%"


class _DriveCard(QFrame):
    """Compact interactive drive selection card with usage bar and live cleanup forecast."""

    toggled = pyqtSignal(str, bool)

    def __init__(self, info: DriveInfo, checked: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.info = info
        self.setObjectName("PanelCard")
        self.setMinimumWidth(225)
        self.setMaximumWidth(285)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(3)

        title = f"{info.letter}\\"
        if info.label:
            title += f" {info.label}"
        meta = info.kind_badge
        if info.fstype:
            meta += f" • {info.fstype}"

        self.checkbox = QCheckBox(f"{title} ({meta})")
        self.checkbox.setChecked(checked)
        self.checkbox.setToolTip(f"{info.root_path} — {info.kind_badge}")
        self.checkbox.toggled.connect(lambda state: self.toggled.emit(self.info.letter, state))
        layout.addWidget(self.checkbox)

        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(int(round(info.used_percent)))
        self.bar.setFixedHeight(6)
        self.bar.setTextVisible(False)
        layout.addWidget(self.bar)

        self.info_label = QLabel()
        self.info_label.setObjectName("ToolMeta")
        self.info_label.setWordWrap(True)
        layout.addWidget(self.info_label)

        self.forecast_label = QLabel()
        self.forecast_label.setObjectName("ToolMeta")
        self.forecast_label.setWordWrap(True)
        self.forecast_label.setVisible(False)
        layout.addWidget(self.forecast_label)

        self.update_info(info)

    def update_info(self, info: DriveInfo, quarantine_bytes: int = 0) -> None:
        self.info = info
        self.info.quarantine_bytes = quarantine_bytes
        self.bar.setValue(int(round(info.used_percent)))
        parts = [f"Своб. {format_bytes(info.free_bytes)} / {format_bytes(info.total_bytes)}"]
        extras: list[str] = []
        if info.recycle_bin_bytes > 0 or info.recycle_bin_items > 0:
            extras.append(f"Корзина: {format_bytes(info.recycle_bin_bytes)}")
        if quarantine_bytes > 0:
            extras.append(f"Карантин: {format_bytes(quarantine_bytes)}")
        if extras:
            parts.append(" • ".join(extras))
        self.info_label.setText("\n".join(parts))

    def set_forecast(self, reclaim_bytes: int, accent_color: str = "") -> None:
        if reclaim_bytes <= 0:
            self.forecast_label.setVisible(False)
            self.forecast_label.setText("")
            return
        after_free = min(self.info.total_bytes, self.info.free_bytes + reclaim_bytes) if self.info.total_bytes > 0 else (self.info.free_bytes + reclaim_bytes)
        self.forecast_label.setText(f"Прогноз: +{format_bytes(reclaim_bytes)} → своб. {format_bytes(after_free)}")
        if accent_color:
            self.forecast_label.setStyleSheet(f"color: {accent_color}; font-weight: 600;")
        self.forecast_label.setVisible(True)


class DiskSweepView(QWidget):
    """Safe disk analysis, multi-drive selector, duplicate finder, quarantine & cleanup page."""

    scan_progress = pyqtSignal(object)          # ScanProgress
    scan_finished = pyqtSignal(object, str)     # ScanResult | None, error
    clean_progress = pyqtSignal(int, int, str, int)
    clean_finished = pyqtSignal(object, str)    # CleanupExecutionResult | None, error
    recycle_stats_ready = pyqtSignal(object)    # dict[str, tuple[int, int]]
    recycle_empty_finished = pyqtSignal(int, int, object)  # freed, count, errors
    dry_run_ready = pyqtSignal(object, object, str, str, object)
    restore_done = pyqtSignal(str, int, int)
    purge_done = pyqtSignal(bool, str)

    def __init__(
        self,
        theme: ThemeConfig,
        storage: DiskSweepStorage | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._theme = theme
        self.storage = storage or DiskSweepStorage()
        self.settings = self.storage.load_settings()
        self.rules_list = self.storage.load_rules()
        self.whitelist = self.storage.load_whitelist()

        self.safety = SafetyGuard(self.storage.base_dir, whitelist=self.whitelist)
        self.rules_engine = RulesEngine(self.rules_list)
        self.locks = LocksInspector()
        self.quarantine = QuarantineManager(self.storage.quarantine_dir, self.safety)
        self.scanner = DiskScanner(self.safety, self.rules_engine)
        self.cleaner = CleanerService(self.safety, self.locks, self.quarantine)

        self._profiles: list[ScanProfile] = create_default_profiles()
        self._profiles.append(
            ScanProfile(
                id="custom-folder",
                name="Своя папка",
                description="Аудит выбранной папки (тяжёлые файлы + дубликаты).",
                kind=ScanProfileKind.CUSTOM,
                use_rules=False,
                build_directory_tree=True,
                find_duplicates=True,
                min_duplicate_bytes=1024 * 1024,
            )
        )

        self._drives: list[DriveInfo] = []
        self._drive_cards: dict[str, _DriveCard] = {}
        self._last_drives_mask: int = get_logical_drives_bitmask()
        self._last_scan_used_custom_target: bool = False
        self._quarantine_usage_cache: dict[str, int] = {}
        self._scan_result: ScanResult | None = None
        self._visible_findings: list[ScanItem] = []
        self._sessions: list[QuarantineSession] = []
        self._busy = False
        self._closing = False
        self._cancel_event = threading.Event()
        self._pause_event = threading.Event()

        self.scan_progress.connect(self._on_scan_progress)
        self.scan_finished.connect(self._on_scan_finished)
        self.clean_progress.connect(self._on_clean_progress)
        self.clean_finished.connect(self._on_clean_finished)
        self.recycle_stats_ready.connect(self._on_recycle_stats_ready)
        self.recycle_empty_finished.connect(self._on_recycle_empty_finished)
        self.dry_run_ready.connect(self._on_dry_run_ready)
        self.restore_done.connect(self._on_restore_done)
        self.purge_done.connect(self._on_purge_done)

        self._build_ui()
        if self.settings.auto_purge_quarantine:
            purged, reclaimed = self.quarantine.apply_auto_retention(
                self.settings.quarantine_max_age_days,
                self.settings.quarantine_max_total_bytes,
            )
            if purged > 0:
                self.storage.append_history(
                    RunHistoryEntry(
                        action="Автоочистка карантина",
                        details=f"Удалено сессий старше {self.settings.quarantine_max_age_days} дн.: {purged}",
                        items_count=purged,
                        bytes_affected=reclaimed,
                        status="OK",
                    )
                )
        self._reload_quarantine_and_history()
        self._refresh_drives_summary(async_recycle=True)
        self._render_rules()
        self._render_whitelist()

        # Hot-plug watcher for USB / removable drives
        self._drive_timer = QTimer(self)
        self._drive_timer.setInterval(4000)
        self._drive_timer.timeout.connect(self._poll_drive_changes)
        self._drive_timer.start()

    # ---- UI Build ----
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 14)
        root.setSpacing(10)

        # Header
        hdr = QHBoxLayout()
        hdr.setSpacing(10)
        h_left = QVBoxLayout()
        h_left.setSpacing(2)
        title = QLabel("Очистка диска")
        title.setObjectName("PageTitle")
        self.drives_label = QLabel("DiskSweep — безопасный анализ, поиск дубликатов и карантин")
        self.drives_label.setObjectName("PageSubtitle")
        self.drives_label.setWordWrap(True)
        h_left.addWidget(title)
        h_left.addWidget(self.drives_label)
        hdr.addLayout(h_left, 1)

        self.btn_toggle_ctrl = QPushButton("Скрыть панель ▴")
        self.btn_toggle_ctrl.setToolTip("Свернуть или развернуть верхнюю панель сканирования для большего пространства таблиц")
        self.btn_toggle_ctrl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle_ctrl.clicked.connect(self._toggle_ctrl_card)
        hdr.addWidget(self.btn_toggle_ctrl)

        btn_export = QPushButton("Экспорт ▾")
        btn_export.setCursor(Qt.CursorShape.PointingHandCursor)
        exp_menu = StyledMenu(self)
        exp_menu.addAction("Экспорт находок в CSV...").triggered.connect(lambda: self._export("csv"))
        exp_menu.addAction("Экспорт находок в JSON...").triggered.connect(lambda: self._export("json"))
        btn_export.setMenu(exp_menu)
        hdr.addWidget(btn_export)
        root.addLayout(hdr)

        # Control bar
        self.ctrl_card = QFrame()
        self.ctrl_card.setObjectName("PanelCard")
        cl = QVBoxLayout(self.ctrl_card)
        cl.setContentsMargins(14, 10, 14, 10)
        cl.setSpacing(8)

        # Drive selection panel inside control card
        drv_hdr = QHBoxLayout()
        drv_hdr.setSpacing(6)
        drv_title = QLabel("Выбор дисков:")
        drv_title.setObjectName("SectionTitle")
        self.btn_sel_local_drives = QPushButton("Все локальные")
        self.btn_sel_local_drives.clicked.connect(lambda: self._apply_drive_preset("local"))
        self.btn_sel_sys_drive = QPushButton("Только системный")
        self.btn_sel_sys_drive.clicked.connect(lambda: self._apply_drive_preset("system"))
        self.btn_empty_recycle = QPushButton("🗑 Очистить корзины...")
        self.btn_empty_recycle.clicked.connect(self._empty_selected_recycle_bins)
        self.btn_refresh_drives = QPushButton("↻ Обновить")
        self.btn_refresh_drives.clicked.connect(lambda: self._refresh_drives_summary(async_recycle=True))
        drv_hdr.addWidget(drv_title)
        drv_hdr.addStretch(1)
        drv_hdr.addWidget(self.btn_sel_local_drives)
        drv_hdr.addWidget(self.btn_sel_sys_drive)
        drv_hdr.addWidget(self.btn_empty_recycle)
        drv_hdr.addWidget(self.btn_refresh_drives)
        cl.addLayout(drv_hdr)

        self.drives_container = QWidget()
        self.drives_flow = FlowLayout(self.drives_container, margin=0, h_spacing=8, v_spacing=6)
        cl.addWidget(self.drives_container)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.profile_combo = QComboBox()
        for p in self._profiles:
            self.profile_combo.addItem(p.name, p.id)
            if p.id == self.settings.last_profile_id:
                self.profile_combo.setCurrentIndex(self.profile_combo.count() - 1)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        row1.addWidget(self.profile_combo)

        self.target_edit = QLineEdit(self.settings.last_scan_path)
        self.target_edit.setClearButtonEnabled(True)
        self.target_edit.setPlaceholderText("Своя папка (оставьте пустым для сканирования выбранных дисков)")
        self.browse_btn = QPushButton("Обзор...")
        self.browse_btn.clicked.connect(self._browse_target)
        row1.addWidget(self.target_edit, 1)
        row1.addWidget(self.browse_btn)

        self.chk_elevated = QCheckBox("Системные (UAC)")
        self.chk_elevated.setToolTip("Включить системные правила Windows Temp и SoftwareDistribution\\Download")
        row1.addWidget(self.chk_elevated)

        self.btn_scan = QPushButton("▶ Сканировать")
        self.btn_scan.setObjectName("AccentBtn")
        self.btn_scan.clicked.connect(self._start_scan)
        self.btn_pause = QPushButton("Пауза")
        self.btn_pause.setEnabled(False)
        self.btn_pause.clicked.connect(self._toggle_pause)
        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.setObjectName("DangerBtn")
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.clicked.connect(self._cancel_active)
        row1.addWidget(self.btn_scan)
        row1.addWidget(self.btn_pause)
        row1.addWidget(self.btn_cancel)
        cl.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.status_label = QLabel("Готов к сканированию")
        self.status_label.setObjectName("ToolMeta")
        row2.addWidget(self.progress_bar, 1)
        row2.addWidget(self.status_label)
        cl.addLayout(row2)
        root.addWidget(self.ctrl_card)

        # Tabs
        self.tabs = QTabWidget()
        self.tabs.tabBar().setUsesScrollButtons(True)
        self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
        self.tabs.tabBar().setCursor(Qt.CursorShape.PointingHandCursor)
        self.tabs.addTab(self._build_findings_tab(), "Находки (Dry-run)")
        self.tabs.addTab(self._build_heavy_tab(), "Тяжёлые папки и файлы")
        self.tabs.addTab(self._build_duplicates_tab(), "Дубликаты")
        self.tabs.addTab(self._build_quarantine_tab(), "Карантин")
        self.tabs.addTab(self._build_history_tab(), "История операций")
        self.tabs.addTab(self._build_rules_tab(), "Правила и исключения")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.tabs, 1)

        self._ctrl_user_hidden = False
        for btn in self.findChildren(QPushButton):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)

        self._on_profile_changed()
        self._on_tab_changed(self.tabs.currentIndex())

    def _on_tab_changed(self, idx: int) -> None:
        # Show scan/drive controls on scan-result tabs (0..2); give full vertical space on Quarantine/History/Rules (3..5)
        is_scan_tab = idx in (0, 1, 2)
        visible = is_scan_tab and not self._ctrl_user_hidden
        self.ctrl_card.setVisible(visible)
        self.btn_toggle_ctrl.setText("Скрыть панель ▴" if visible else "Панель скана ▾")

    def _toggle_ctrl_card(self) -> None:
        visible = not self.ctrl_card.isVisible()
        self._ctrl_user_hidden = not visible
        self.ctrl_card.setVisible(visible)
        self.btn_toggle_ctrl.setText("Скрыть панель ▴" if visible else "Панель скана ▾")

    def _build_findings_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)

        act_bar = QHBoxLayout()
        act_bar.setSpacing(8)
        self.findings_summary = QLabel("Находок нет. Запустите сканирование.")
        self.findings_summary.setObjectName("ToolMeta")
        act_bar.addWidget(self.findings_summary, 1)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Карантин (безопасно)", CleanupActionMode.QUARANTINE.value)
        self.mode_combo.addItem("Корзина Windows", CleanupActionMode.RECYCLE_BIN.value)
        if self.settings.default_cleanup_mode == CleanupActionMode.RECYCLE_BIN:
            self.mode_combo.setCurrentIndex(1)
        act_bar.addWidget(self.mode_combo)

        btn_sel_safe = QPushButton("Выбрать Safe")
        btn_sel_safe.clicked.connect(lambda: self._select_findings(only_safe=True))
        btn_clear_sel = QPushButton("Снять выбор")
        btn_clear_sel.clicked.connect(lambda: self._select_findings(clear=True))
        self.btn_dry_run = QPushButton("Dry-run")
        self.btn_dry_run.clicked.connect(self._preview_dry_run)
        self.btn_clean = QPushButton("Очистить выбранное")
        self.btn_clean.setObjectName("DangerBtn")
        self.btn_clean.clicked.connect(self._execute_selected_findings)
        for b in (btn_sel_safe, btn_clear_sel, self.btn_dry_run, self.btn_clean):
            act_bar.addWidget(b)
        layout.addLayout(act_bar)

        flt_row = QHBoxLayout()
        flt_row.setSpacing(8)
        self.findings_search = QLineEdit()
        self.findings_search.setPlaceholderText("Поиск по имени или пути...")
        self.findings_search.textChanged.connect(self._render_findings)
        self.findings_drive_filter = QComboBox()
        self.findings_drive_filter.addItem("Все диски", "")
        self.findings_drive_filter.currentIndexChanged.connect(self._render_findings)
        self.cat_filter = QComboBox()
        self.cat_filter.addItem("Все категории", "")
        self.cat_filter.currentIndexChanged.connect(self._render_findings)
        self.risk_filter = QComboBox()
        self.risk_filter.addItem("Любой риск", "")
        self.risk_filter.addItem("Safe", RiskLevel.SAFE.value)
        self.risk_filter.addItem("Review", RiskLevel.REVIEW.value)
        self.risk_filter.addItem("Locked / Restricted", RiskLevel.LOCKED_RESTRICTED.value)
        self.risk_filter.currentIndexChanged.connect(self._render_findings)
        flt_row.addWidget(self.findings_search, 1)
        flt_row.addWidget(self.findings_drive_filter)
        flt_row.addWidget(self.cat_filter)
        flt_row.addWidget(self.risk_filter)
        layout.addLayout(flt_row)

        self.findings_table = _make_table(["Вкл", "Файл", "Размер", "Категория", "Риск", "Путь"], stretch_col=5)
        self.findings_table.itemChanged.connect(self._on_finding_check_changed)
        self.findings_table.itemSelectionChanged.connect(self._on_finding_selected)
        self.findings_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.findings_table.customContextMenuRequested.connect(self._on_findings_context_menu)
        layout.addWidget(self.findings_table, 1)

        detail_card = QFrame()
        detail_card.setObjectName("PanelCard")
        dl = QVBoxLayout(detail_card)
        dl.setContentsMargins(12, 8, 12, 8)
        self.finding_detail = QLabel("Выберите строку, чтобы увидеть описание, риск и стоимость пересоздания.")
        self.finding_detail.setObjectName("ToolMeta")
        self.finding_detail.setWordWrap(True)
        dl.addWidget(self.finding_detail)
        layout.addWidget(detail_card)
        return page

    def _build_heavy_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(6)

        tree_wrap = QFrame()
        tree_wrap.setObjectName("PanelCard")
        tree_wrap.setMinimumHeight(150)
        tl = QVBoxLayout(tree_wrap)
        tl.setContentsMargins(12, 10, 12, 10)
        t_head = QHBoxLayout()
        t_lbl = QLabel("Дерево размеров папок")
        t_lbl.setObjectName("SectionTitle")
        self.heavy_drive_filter = QComboBox()
        self.heavy_drive_filter.addItem("Все диски", "")
        self.heavy_drive_filter.currentIndexChanged.connect(self._on_heavy_drive_filter_changed)
        t_head.addWidget(t_lbl, 1)
        t_head.addWidget(self.heavy_drive_filter)
        self.dir_tree = QTreeWidget()
        self.dir_tree.setHeaderLabels(["Папка", "Размер", "Доля %", "Файлов"])
        self.dir_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.dir_tree.setColumnWidth(2, 155)
        self.dir_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.dir_tree.customContextMenuRequested.connect(self._on_dir_tree_menu)
        tl.addLayout(t_head)
        tl.addWidget(self.dir_tree, 1)
        splitter.addWidget(tree_wrap)

        top_wrap = QFrame()
        top_wrap.setObjectName("PanelCard")
        top_wrap.setMinimumHeight(150)
        fl = QVBoxLayout(top_wrap)
        fl.setContentsMargins(12, 10, 12, 10)
        f_head = QHBoxLayout()
        f_lbl = QLabel("Топ крупных файлов")
        f_lbl.setObjectName("SectionTitle")
        btn_clean_top = QPushButton("Удалить выбранные")
        btn_clean_top.setObjectName("DangerBtn")
        btn_clean_top.clicked.connect(self._execute_selected_top_files)
        f_head.addWidget(f_lbl, 1)
        f_head.addWidget(btn_clean_top)
        fl.addLayout(f_head)
        self.top_files_table = _make_table(["Вкл", "Файл", "Размер", "Путь"], stretch_col=3)
        self.top_files_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.top_files_table.customContextMenuRequested.connect(self._on_top_files_menu)
        fl.addWidget(self.top_files_table, 1)
        splitter.addWidget(top_wrap)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([300, 220])

        layout.addWidget(splitter, 1)
        return page

    def _build_duplicates_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.dup_summary = QLabel("Дубликаты ещё не искались (выберите «Глубокий аудит» или «Поиск дубликатов»).")
        self.dup_summary.setObjectName("ToolMeta")
        bar.addWidget(self.dup_summary, 1)
        layout.addLayout(bar)

        bar2 = QHBoxLayout()
        bar2.setSpacing(6)
        self.dup_drive_filter = QComboBox()
        self.dup_drive_filter.addItem("Все диски", "")
        self.dup_drive_filter.addItem("Кросс-дисковые (между дисками)", "__CROSS__")
        self.dup_drive_filter.currentIndexChanged.connect(self._render_duplicates)
        self.dup_strategy_combo = QComboBox()
        self.dup_strategy_combo.addItem("Оставить на несистемном диске", DuplicateKeepStrategy.NON_SYSTEM_DRIVE.value)
        self.dup_strategy_combo.addItem("Оставить на системном диске", DuplicateKeepStrategy.SYSTEM_DRIVE.value)
        self.dup_strategy_combo.addItem("Оставить самый старый", DuplicateKeepStrategy.OLDEST.value)
        self.dup_strategy_combo.addItem("Оставить самый новый", DuplicateKeepStrategy.NEWEST.value)
        btn_pick_copies = QPushButton("Выбрать копии")
        btn_pick_copies.setObjectName("AccentBtn")
        btn_pick_copies.clicked.connect(self._select_duplicate_copies)
        btn_clear_dup = QPushButton("Снять выбор")
        btn_clear_dup.clicked.connect(self._clear_duplicate_selection)
        btn_clean_dup = QPushButton("Очистить выбранные дубли")
        btn_clean_dup.setObjectName("DangerBtn")
        btn_clean_dup.clicked.connect(self._execute_selected_duplicates)
        bar2.addWidget(self.dup_drive_filter)
        bar2.addWidget(self.dup_strategy_combo, 1)
        bar2.addWidget(btn_pick_copies)
        bar2.addWidget(btn_clear_dup)
        bar2.addWidget(btn_clean_dup)
        layout.addLayout(bar2)

        self.dup_tree = QTreeWidget()
        self.dup_tree.setHeaderLabels(["Группа / Файл", "Размер", "SHA-256", "Путь"])
        self.dup_tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        self.dup_tree.header().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.dup_tree.setColumnWidth(0, 260)
        self.dup_tree.setColumnWidth(1, 100)
        self.dup_tree.setColumnWidth(2, 110)
        self.dup_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.dup_tree.customContextMenuRequested.connect(self._on_dup_tree_menu)
        self.dup_tree.itemChanged.connect(self._on_dup_item_changed)
        layout.addWidget(self.dup_tree, 1)
        return page

    def _build_quarantine_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(6)

        q_top = QFrame()
        q_top.setObjectName("PanelCard")
        q_top.setMinimumHeight(160)
        ql = QVBoxLayout(q_top)
        ql.setContentsMargins(12, 10, 12, 10)
        ql.setSpacing(8)

        qh1 = QHBoxLayout()
        qh1.setSpacing(8)
        q_lbl = QLabel("Сессии карантина")
        q_lbl.setObjectName("SectionTitle")
        self.q_summary = QLabel("Всего: 0 Б")
        self.q_summary.setObjectName("ToolMeta")
        self.chk_auto_purge = QCheckBox("Автоочистка старше:")
        self.chk_auto_purge.setChecked(self.settings.auto_purge_quarantine)
        self.chk_auto_purge.toggled.connect(self._on_auto_purge_changed)
        self.spin_purge_days = QSpinBox()
        self.spin_purge_days.setRange(1, 365)
        self.spin_purge_days.setSuffix(" дн.")
        self.spin_purge_days.setMinimumWidth(110)
        self.spin_purge_days.setValue(self.settings.quarantine_max_age_days)
        self.spin_purge_days.valueChanged.connect(self._on_auto_purge_changed)
        qh1.addWidget(q_lbl)
        qh1.addWidget(self.q_summary, 1)
        qh1.addWidget(self.chk_auto_purge)
        qh1.addWidget(self.spin_purge_days)
        ql.addLayout(qh1)

        qh2 = QHBoxLayout()
        qh2.setSpacing(8)
        btn_restore_sess = QPushButton("Восстановить сессию")
        btn_restore_sess.setObjectName("AccentBtn")
        btn_restore_sess.clicked.connect(self._restore_selected_session)
        btn_purge_sess = QPushButton("Удалить сессию")
        btn_purge_sess.setObjectName("DangerBtn")
        btn_purge_sess.clicked.connect(self._purge_selected_session)
        btn_retention = QPushButton("Проверить лимиты")
        btn_retention.clicked.connect(self._check_retention)
        btn_reload_q = QPushButton("↻ Обновить")
        btn_reload_q.clicked.connect(self._reload_quarantine_and_history)
        qh2.addWidget(btn_restore_sess)
        qh2.addWidget(btn_purge_sess)
        qh2.addWidget(btn_retention)
        qh2.addStretch(1)
        qh2.addWidget(btn_reload_q)
        ql.addLayout(qh2)

        self.sessions_table = _make_table(["ID сессии", "Дата", "Файлов (акт.)", "Размер"], stretch_col=0)
        self.sessions_table.itemSelectionChanged.connect(self._render_session_entries)
        ql.addWidget(self.sessions_table, 1)
        splitter.addWidget(q_top)

        q_mid = QFrame()
        q_mid.setObjectName("PanelCard")
        q_mid.setMinimumHeight(180)
        el = QVBoxLayout(q_mid)
        el.setContentsMargins(12, 10, 12, 10)
        el.setSpacing(8)
        eh = QHBoxLayout()
        e_lbl = QLabel("Файлы выбранной сессии")
        e_lbl.setObjectName("SectionTitle")
        btn_restore_file = QPushButton("Восстановить файл")
        btn_restore_file.setObjectName("AccentBtn")
        btn_restore_file.clicked.connect(self._restore_selected_entry)
        eh.addWidget(e_lbl, 1)
        eh.addWidget(btn_restore_file)
        el.addLayout(eh)
        self.entries_table = _make_table(["Файл", "Размер", "Статус", "Исходный путь"], stretch_col=3)
        el.addWidget(self.entries_table, 1)
        splitter.addWidget(q_mid)

        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([240, 320])

        layout.addWidget(splitter, 1)
        return page

    def _build_history_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)

        h_card = QFrame()
        h_card.setObjectName("PanelCard")
        hl = QVBoxLayout(h_card)
        hl.setContentsMargins(12, 10, 12, 10)
        hl.setSpacing(8)
        hh = QHBoxLayout()
        h_lbl = QLabel("История операций очистки и сканирования")
        h_lbl.setObjectName("SectionTitle")
        btn_reload_h = QPushButton("↻ Обновить")
        btn_reload_h.clicked.connect(self._reload_quarantine_and_history)
        hh.addWidget(h_lbl, 1)
        hh.addWidget(btn_reload_h)
        hl.addLayout(hh)
        self.history_table = _make_table(["Время", "Действие", "Элементов", "Объём", "Детали"], stretch_col=4)
        hl.addWidget(self.history_table, 1)
        layout.addWidget(h_card, 1)
        return page

    def _build_rules_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(6)

        r_card = QFrame()
        r_card.setObjectName("PanelCard")
        r_card.setMinimumHeight(160)
        rl = QVBoxLayout(r_card)
        rl.setContentsMargins(12, 10, 12, 10)
        rh = QHBoxLayout()
        r_lbl = QLabel("Правила очистки")
        r_lbl.setObjectName("SectionTitle")
        btn_add_rule = QPushButton("+ Добавить")
        btn_add_rule.setObjectName("AccentBtn")
        btn_add_rule.clicked.connect(self._add_rule)
        btn_del_rule = QPushButton("Удалить")
        btn_del_rule.setObjectName("DangerBtn")
        btn_del_rule.clicked.connect(self._delete_rule)
        btn_reset_rules = QPushButton("Сбросить по умолчанию")
        btn_reset_rules.clicked.connect(self._reset_rules)
        rh.addWidget(r_lbl, 1)
        rh.addWidget(btn_add_rule)
        rh.addWidget(btn_del_rule)
        rh.addWidget(btn_reset_rules)
        rl.addLayout(rh)
        self.rules_table = _make_table(["Вкл", "Название", "Категория", "Риск", "Возраст", "Пути"], stretch_col=5)
        self.rules_table.itemChanged.connect(self._on_rule_toggled)
        rl.addWidget(self.rules_table, 1)

        dev_bar = QHBoxLayout()
        dev_bar.setSpacing(8)
        self.chk_dev_artifacts = QCheckBox("Искать старые артефакты разработки (node_modules, .venv, __pycache__, target, .gradle, build/dist)")
        self.chk_dev_artifacts.setChecked(self.settings.scan_dev_artifacts)
        self.chk_dev_artifacts.toggled.connect(self._on_dev_artifact_settings_changed)
        self.spin_dev_age = QSpinBox()
        self.spin_dev_age.setRange(0, 365)
        self.spin_dev_age.setSuffix(" дн.")
        self.spin_dev_age.setValue(self.settings.dev_artifact_min_age_days)
        self.spin_dev_age.valueChanged.connect(self._on_dev_artifact_settings_changed)
        dev_bar.addWidget(self.chk_dev_artifacts, 1)
        dev_bar.addWidget(QLabel("Старше:"))
        dev_bar.addWidget(self.spin_dev_age)
        rl.addLayout(dev_bar)
        splitter.addWidget(r_card)

        w_card = QFrame()
        w_card.setObjectName("PanelCard")
        w_card.setMinimumHeight(140)
        wl = QVBoxLayout(w_card)
        wl.setContentsMargins(12, 10, 12, 10)
        wh = QHBoxLayout()
        w_lbl = QLabel("Белый список (Whitelist — никогда не удаляется)")
        w_lbl.setObjectName("SectionTitle")
        btn_add_dir = QPushButton("+ Папка")
        btn_add_dir.clicked.connect(self._add_whitelist_dir)
        btn_add_pat = QPushButton("+ Путь/маска")
        btn_add_pat.clicked.connect(self._add_whitelist_pattern)
        btn_del_wl = QPushButton("Удалить")
        btn_del_wl.setObjectName("DangerBtn")
        btn_del_wl.clicked.connect(self._remove_whitelist_item)
        wh.addWidget(w_lbl, 1)
        wh.addWidget(btn_add_dir)
        wh.addWidget(btn_add_pat)
        wh.addWidget(btn_del_wl)
        wl.addLayout(wh)
        self.wl_list = QListWidget()
        wl.addWidget(self.wl_list, 1)
        splitter.addWidget(w_card)

        layout.addWidget(splitter, 1)
        return page

    # ---- Public API ----
    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        if self._scan_result is not None:
            self._render_findings()
        self._update_drive_forecasts()

    def cleanup(self) -> None:
        self._closing = True
        self._cancel_event.set()
        self._pause_event.clear()
        if hasattr(self, "_drive_timer") and self._drive_timer is not None:
            self._drive_timer.stop()

    def get_selected_drives(self) -> list[str]:
        return [drv for drv, card in self._drive_cards.items() if card.checkbox.isChecked()]

    # ---- Drives & Profile ----
    def _clear_drive_cards(self) -> None:
        while self.drives_flow.count():
            item = self.drives_flow.takeAt(0)
            wid = item.widget() if item is not None else None
            if wid is not None:
                wid.setParent(None)
                wid.deleteLater()
        self._drive_cards.clear()

    def _poll_drive_changes(self) -> None:
        if self._busy or self._closing:
            return
        cur_mask = get_logical_drives_bitmask()
        if cur_mask != self._last_drives_mask:
            self._last_drives_mask = cur_mask
            self._refresh_drives_summary(async_recycle=True)

    def _refresh_drives_summary(self, async_recycle: bool = False) -> None:
        self._last_drives_mask = get_logical_drives_bitmask()
        drives = list_drives(include_recycle_bin=False)
        self._drives = drives
        saved = set(self.settings.selected_drives)
        use_saved = bool(saved)

        prev_checked = {drv: card.checkbox.isChecked() for drv, card in self._drive_cards.items()}
        self._clear_drive_cards()

        summary_parts: list[str] = []
        for info in drives:
            if info.letter in prev_checked:
                checked = prev_checked[info.letter]
            elif use_saved:
                checked = info.letter in saved
            else:
                checked = info.default_selected
            card = _DriveCard(info, checked=checked, parent=self.drives_container)
            card.update_info(info, quarantine_bytes=self._quarantine_usage_cache.get(info.letter, 0))
            card.toggled.connect(self._on_drive_card_toggled)
            self.drives_flow.addWidget(card)
            self._drive_cards[info.letter] = card
            summary_parts.append(f"{info.letter} свободно {format_bytes(info.free_bytes)} / {format_bytes(info.total_bytes)}")

        if summary_parts:
            self.drives_label.setText("Диски: " + "  •  ".join(summary_parts))
        else:
            self.drives_label.setText("DiskSweep — безопасный анализ, поиск дубликатов и карантин")

        self._refresh_drive_filters()
        self._update_drive_forecasts()
        self._update_recycle_button_label()

        if async_recycle and drives and not self._closing:
            targets = [d.root_path for d in drives if d.kind in (DriveKind.FIXED, DriveKind.REMOVABLE)]
            if targets:
                def _rb_worker() -> None:
                    stats: dict[str, tuple[int, int]] = {}
                    for root in targets:
                        if self._closing:
                            return
                        drv = extract_drive_letter(root)
                        if drv:
                            stats[drv] = query_recycle_bin(root)
                    if not self._closing:
                        self.recycle_stats_ready.emit(stats)

                threading.Thread(target=_rb_worker, daemon=True).start()

    def _on_recycle_stats_ready(self, stats: object) -> None:
        if not isinstance(stats, dict):
            return
        for info in self._drives:
            if info.letter in stats:
                rb_b, rb_cnt = stats[info.letter]
                info.recycle_bin_bytes = int(rb_b)
                info.recycle_bin_items = int(rb_cnt)
                card = self._drive_cards.get(info.letter)
                if card is not None:
                    card.update_info(info, quarantine_bytes=self._quarantine_usage_cache.get(info.letter, 0))
        self._update_recycle_button_label()

    def _update_recycle_button_label(self) -> None:
        sel = set(self.get_selected_drives())
        rb_total = sum(d.recycle_bin_bytes for d in self._drives if d.letter in sel)
        if rb_total > 0:
            self.btn_empty_recycle.setText(f"🗑 Очистить корзины ({format_bytes(rb_total)})")
        else:
            self.btn_empty_recycle.setText("🗑 Очистить корзины...")

    def _on_drive_card_toggled(self, _letter: str, _checked: bool) -> None:
        self.settings.selected_drives = self.get_selected_drives()
        self.storage.save_settings(self.settings)
        self._update_recycle_button_label()
        self._update_drive_forecasts()

    def _apply_drive_preset(self, preset: str) -> None:
        sys_drv = get_system_drive()
        for drv, card in self._drive_cards.items():
            card.checkbox.blockSignals(True)
            if preset == "system":
                card.checkbox.setChecked(drv == sys_drv)
            else:
                card.checkbox.setChecked(card.info.kind == DriveKind.FIXED)
            card.checkbox.blockSignals(False)
        self.settings.selected_drives = self.get_selected_drives()
        self.storage.save_settings(self.settings)
        self._update_recycle_button_label()
        self._update_drive_forecasts()

    def _empty_selected_recycle_bins(self) -> None:
        if self._busy:
            return
        sel = self.get_selected_drives()
        if not sel:
            QMessageBox.information(self, "Корзина", "Отметьте хотя бы один диск галочкой.")
            return
        lines: list[str] = []
        total_b = 0
        for d in self._drives:
            if d.letter in sel:
                rb_b, rb_cnt = query_recycle_bin(d.root_path)
                d.recycle_bin_bytes = rb_b
                d.recycle_bin_items = rb_cnt
                total_b += rb_b
                lines.append(f"• {d.letter}\\ — {format_bytes(rb_b)} ({rb_cnt} объектов)")
        if total_b == 0:
            self._update_recycle_button_label()
            QMessageBox.information(
                self,
                "Корзина",
                "Корзины на выбранных дисках уже пусты:\n" + "\n".join(lines),
            )
            return
        ans = QMessageBox.question(
            self,
            "Очистка корзин выбранных дисков",
            "Будет безвозвратно очищена Корзина Windows ТОЛЬКО на выбранных дисках:\n\n"
            + "\n".join(lines)
            + f"\n\nВсего к освобождению: {format_bytes(total_b)}. Продолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        self._set_busy(True)
        self.status_label.setText("Очистка корзин выбранных дисков...")

        def _worker() -> None:
            freed, count, errors = empty_recycle_bin_for_drives(sel)
            self.recycle_empty_finished.emit(freed, count, errors)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_recycle_empty_finished(self, freed: int, count: int, errors: object) -> None:
        self._set_busy(False)
        err_list = list(errors) if isinstance(errors, list) else []
        details = f"Дисков очищено: {count}"
        if err_list:
            details += f", ошибок: {len(err_list)}"
        self.storage.append_history(
            RunHistoryEntry(
                action="Очистка корзин",
                details=details,
                items_count=count,
                bytes_affected=freed,
                status="OK" if not err_list else "С ошибками",
            )
        )
        self._reload_quarantine_and_history()
        self._refresh_drives_summary(async_recycle=True)
        msg = f"Очищено корзин: {count}\nОсвобождено примерно: {format_bytes(freed)}"
        if err_list:
            msg += "\n\nОшибки:\n" + "\n".join(err_list)
        QMessageBox.information(self, "Очистка корзин", msg)
        self.status_label.setText(f"Корзины очищены ({format_bytes(freed)})")

    def _refresh_drive_filters(self) -> None:
        known: set[str] = {d.letter for d in self._drives if d.letter}
        if self._scan_result:
            for drv in self._scan_result.selected_drives:
                known.add(drv)
            for f in self._scan_result.findings:
                if f.drive_letter:
                    known.add(f.drive_letter)
            for n in self._scan_result.directory_tree:
                d = extract_drive_letter(n.path)
                if d:
                    known.add(d)
            for f in self._scan_result.top_files:
                if f.drive_letter:
                    known.add(f.drive_letter)
            for g in self._scan_result.duplicate_groups:
                for f in g.files:
                    if f.drive_letter:
                        known.add(f.drive_letter)
        sorted_drives = sorted(known)

        for combo, include_cross in (
            (self.findings_drive_filter, False),
            (self.heavy_drive_filter, False),
            (self.dup_drive_filter, True),
        ):
            cur = str(combo.currentData() or "")
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("Все диски", "")
            if include_cross:
                combo.addItem("Кросс-дисковые (между дисками)", "__CROSS__")
            for drv in sorted_drives:
                combo.addItem(f"Диск {drv}\\", drv)
            idx = combo.findData(cur)
            combo.setCurrentIndex(idx if idx >= 0 else 0)
            combo.blockSignals(False)

    def _update_drive_forecasts(self) -> None:
        reclaim: dict[str, int] = {}
        if self._scan_result:
            for drv, val in self._scan_result.reclaimable_by_drive(only_selected=True).items():
                reclaim[drv] = reclaim.get(drv, 0) + val
            # Also include checked duplicates
            dup_paths: set[str] = set()
            for i in range(self.dup_tree.topLevelItemCount()):
                grp = self.dup_tree.topLevelItem(i)
                for j in range(grp.childCount()):
                    ch = grp.child(j)
                    if ch.checkState(0) == Qt.CheckState.Checked:
                        dup_paths.add(str(ch.data(0, Qt.ItemDataRole.UserRole) or "").lower())
            if dup_paths:
                seen_paths = {f.path.lower() for f in self._scan_result.findings if f.is_selected}
                for g in self._scan_result.duplicate_groups:
                    for f in g.files:
                        low = f.path.lower()
                        if low in dup_paths and low not in seen_paths and f.drive_letter:
                            seen_paths.add(low)
                            reclaim[f.drive_letter] = reclaim.get(f.drive_letter, 0) + f.size_bytes
        for drv, card in self._drive_cards.items():
            card.set_forecast(reclaim.get(drv, 0), accent_color=self._theme.status_running)

    def _format_by_drive_forecast(self, by_drive: dict[str, int]) -> str:
        if not by_drive:
            return ""
        parts: list[str] = []
        drive_map = {d.letter: d for d in self._drives}
        for drv in sorted(by_drive):
            gain = by_drive[drv]
            info = drive_map.get(drv)
            if info and info.total_bytes > 0:
                after = min(info.total_bytes, info.free_bytes + gain)
                parts.append(f"{drv} +{format_bytes(gain)} (своб. {format_bytes(info.free_bytes)} → {format_bytes(after)})")
            else:
                parts.append(f"{drv} +{format_bytes(gain)}")
        return "\n".join(parts)

    def _on_auto_purge_changed(self) -> None:
        self.settings.auto_purge_quarantine = self.chk_auto_purge.isChecked()
        self.settings.quarantine_max_age_days = self.spin_purge_days.value()
        self.storage.save_settings(self.settings)

    def _on_dev_artifact_settings_changed(self) -> None:
        self.settings.scan_dev_artifacts = self.chk_dev_artifacts.isChecked()
        self.settings.dev_artifact_min_age_days = self.spin_dev_age.value()
        self.storage.save_settings(self.settings)

    def _current_profile(self) -> ScanProfile:
        pid = str(self.profile_combo.currentData() or "quick-clean")
        return next((p for p in self._profiles if p.id == pid), self._profiles[0])

    def _on_profile_changed(self) -> None:
        prof = self._current_profile()
        self.target_edit.setToolTip(prof.description)
        self.settings.last_profile_id = prof.id
        self.storage.save_settings(self.settings)

    def _browse_target(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Выберите папку или диск для анализа", self.target_edit.text() or "")
        if folder:
            self.target_edit.setText(folder)
            self.settings.last_scan_path = folder
            self.storage.save_settings(self.settings)

    # ---- Scan / Pause / Cancel ----
    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.btn_scan.setEnabled(not busy)
        self.btn_clean.setEnabled(not busy)
        self.btn_dry_run.setEnabled(not busy)
        self.btn_pause.setEnabled(busy)
        self.btn_cancel.setEnabled(busy)
        if not busy:
            self.btn_pause.setText("Пауза")

    def _start_scan(self) -> None:
        if self._busy:
            return
        prof = self._current_profile()
        target = self.target_edit.text().strip()
        if prof.kind == ScanProfileKind.CUSTOM and not target:
            QMessageBox.information(self, "Сканирование", "Выберите папку для профиля «Своя папка».")
            return

        if target:
            roots: list[str] | None = [target]
            allowed_drives: list[str] | None = None
            self._last_scan_used_custom_target = True
            self.settings.last_scan_path = target
            self.storage.save_settings(self.settings)
        else:
            sel_drives = self.get_selected_drives()
            if not sel_drives:
                QMessageBox.information(
                    self,
                    "Выбор дисков",
                    "Отметьте хотя бы один диск галочкой или укажите путь в поле «Своя папка».",
                )
                return
            roots = None
            allowed_drives = sel_drives
            self._last_scan_used_custom_target = False
            self.settings.last_scan_path = ""
            self.settings.selected_drives = sel_drives
            self.storage.save_settings(self.settings)

        eff_profile = ScanProfile(
            id=prof.id,
            name=prof.name,
            description=prof.description,
            kind=prof.kind,
            use_rules=prof.use_rules,
            build_directory_tree=prof.build_directory_tree,
            find_duplicates=prof.find_duplicates,
            min_duplicate_bytes=prof.min_duplicate_bytes,
            include_elevated_rules=prof.include_elevated_rules,
            custom_paths=list(prof.custom_paths),
            find_dev_artifacts=(prof.find_dev_artifacts and self.settings.scan_dev_artifacts) or prof.kind == ScanProfileKind.DEV_ARTIFACTS,
            dev_artifact_min_age_days=self.settings.dev_artifact_min_age_days,
            dev_artifact_min_size_bytes=self.settings.dev_artifact_min_size_bytes,
        )

        self._cancel_event.clear()
        self._pause_event.clear()
        self._set_busy(True)
        self.progress_bar.setValue(0)
        self.status_label.setText("Запуск сканирования...")
        include_elev = self.chk_elevated.isChecked()
        top_limit = self.settings.top_files_limit

        def _worker() -> None:
            try:
                res = self.scanner.scan(
                    profile=eff_profile,
                    target_roots=roots,
                    include_elevated=include_elev,
                    top_files_limit=top_limit,
                    cancel_event=self._cancel_event,
                    pause_event=self._pause_event,
                    progress_cb=lambda prog: self.scan_progress.emit(prog),
                    allowed_drives=allowed_drives,
                    dev_artifact_min_age_days=self.settings.dev_artifact_min_age_days,
                    dev_artifact_min_size_bytes=self.settings.dev_artifact_min_size_bytes,
                )
                self.scan_finished.emit(res, "")
            except Exception as exc:
                self.scan_finished.emit(None, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _toggle_pause(self) -> None:
        if self._pause_event.is_set():
            self._pause_event.clear()
            self.btn_pause.setText("Пауза")
        else:
            self._pause_event.set()
            self.btn_pause.setText("Продолжить")

    def _cancel_active(self) -> None:
        self._cancel_event.set()
        self._pause_event.clear()
        self.status_label.setText("Отмена...")

    def _on_scan_progress(self, prog: object) -> None:
        if not isinstance(prog, ScanProgress):
            return
        if prog.percent > 0:
            self.progress_bar.setValue(int(min(100, prog.percent)))
        self.status_label.setText(
            f"{prog.phase} • Файлов: {prog.files_scanned} • {format_bytes(prog.bytes_scanned)} • "
            f"Пропущено: {prog.skipped_count}"
        )

    def _on_scan_finished(self, res: object, err: str) -> None:
        self._set_busy(False)
        if err:
            self.status_label.setText(f"Ошибка: {err}")
            QMessageBox.warning(self, "Очистка диска", f"Ошибка сканирования:\n{err}")
            return
        if not isinstance(res, ScanResult):
            return
        self._scan_result = res
        self.progress_bar.setValue(100)
        self.status_label.setText(
            f"{'Отменено' if res.was_cancelled else 'Готово'} за {res.duration_sec:.1f} с • "
            f"Файлов: {res.total_files_scanned} • Найдено: {len(res.findings)} ({format_bytes(res.reclaimable_bytes)})"
        )
        self._refresh_drive_filters()
        self._refresh_category_filter()
        self._render_findings()
        self._render_dir_tree()
        self._render_top_files()
        self._render_duplicates()
        self._update_drive_forecasts()

        self.storage.append_history(
            RunHistoryEntry(
                action=f"Скан: {res.profile_name}",
                details=f"Файлов: {res.total_files_scanned}, пропущено: {len(res.skipped_entries)}",
                items_count=len(res.findings),
                bytes_affected=res.reclaimable_bytes,
                status="Отменено" if res.was_cancelled else "OK",
            )
        )
        self._reload_quarantine_and_history()

    # ---- Findings rendering & actions ----
    def _refresh_category_filter(self) -> None:
        cur = str(self.cat_filter.currentData() or "")
        self.cat_filter.blockSignals(True)
        self.cat_filter.clear()
        self.cat_filter.addItem("Все категории", "")
        if self._scan_result:
            cats = sorted({f.category for f in self._scan_result.findings if f.category})
            for c in cats:
                self.cat_filter.addItem(c, c)
        idx = self.cat_filter.findData(cur)
        self.cat_filter.setCurrentIndex(idx if idx >= 0 else 0)
        self.cat_filter.blockSignals(False)

    def _risk_color(self, risk: RiskLevel) -> str:
        if risk == RiskLevel.SAFE:
            return self._theme.status_running
        if risk == RiskLevel.REVIEW:
            return self._theme.status_pending
        return self._theme.status_error

    def _render_findings(self) -> None:
        res = self._scan_result
        if not res:
            self._visible_findings = []
            self.findings_table.setRowCount(0)
            self.findings_summary.setText("Находок нет. Запустите сканирование.")
            return
        q = self.findings_search.text().strip().lower()
        drv_flt = str(self.findings_drive_filter.currentData() or "").upper()
        cat = str(self.cat_filter.currentData() or "")
        rflt = str(self.risk_filter.currentData() or "")

        visible: list[ScanItem] = []
        for f in res.findings:
            if drv_flt and f.drive_letter != drv_flt:
                continue
            if cat and f.category != cat:
                continue
            if rflt and f.risk_level.value != rflt:
                continue
            if q and q not in f.path.lower() and q not in f.file_name.lower():
                continue
            visible.append(f)
        self._visible_findings = visible

        self.findings_table.blockSignals(True)
        self.findings_table.setRowCount(len(visible))
        for row, it in enumerate(visible):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            if it.risk_level == RiskLevel.LOCKED_RESTRICTED:
                chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                chk.setCheckState(Qt.CheckState.Unchecked)
            else:
                chk.setCheckState(Qt.CheckState.Checked if it.is_selected else Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, row)
            self.findings_table.setItem(row, 0, chk)
            display_name = f"[Папка • {it.file_count} ф.] {it.file_name}" if it.is_directory else it.file_name
            _set_cell(self.findings_table, row, 1, display_name)
            _set_cell(self.findings_table, row, 2, it.formatted_size, align_right=True)
            _set_cell(self.findings_table, row, 3, it.category)
            _set_cell(self.findings_table, row, 4, it.risk_badge, color=self._risk_color(it.risk_level))
            _set_cell(self.findings_table, row, 5, it.path)
        self.findings_table.blockSignals(False)
        _fit_cols(self.findings_table, (44, 195, 95, 145, 110))
        self._update_findings_summary()

    def _update_findings_summary(self) -> None:
        if not self._scan_result:
            return
        sel = [f for f in self._scan_result.findings if f.is_selected and f.risk_level != RiskLevel.LOCKED_RESTRICTED]
        sel_bytes = sum(f.size_bytes for f in sel)
        by_drv = self._scan_result.reclaimable_by_drive(only_selected=True)
        drv_str = ""
        if by_drv:
            drv_str = " (" + ", ".join(f"{d} +{format_bytes(b)}" for d, b in sorted(by_drv.items())) + ")"
        self.findings_summary.setText(
            f"Всего находок: {len(self._scan_result.findings)} ({format_bytes(self._scan_result.reclaimable_bytes)}) • "
            f"Выбрано: {len(sel)} ({format_bytes(sel_bytes)}){drv_str}"
        )
        self._update_drive_forecasts()

    def _on_finding_check_changed(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        row = item.row()
        if 0 <= row < len(self._visible_findings):
            it = self._visible_findings[row]
            if it.risk_level != RiskLevel.LOCKED_RESTRICTED:
                it.is_selected = item.checkState() == Qt.CheckState.Checked
                self._update_findings_summary()

    def _on_finding_selected(self) -> None:
        row = self.findings_table.currentRow()
        if not (0 <= row < len(self._visible_findings)):
            return
        it = self._visible_findings[row]
        parts = [f"<b>{it.file_name}</b> — {it.formatted_size} ({it.risk_badge})"]
        if it.description:
            parts.append(f"Описание: {it.description}")
        if it.risk_description:
            parts.append(f"Риск: {it.risk_description}")
        if it.recreation_cost:
            parts.append(f"Пересоздание: {it.recreation_cost}")
        if it.status_reason:
            parts.append(f"Статус: {it.status_reason}")
        self.finding_detail.setText("<br>".join(parts))

    def _select_findings(self, only_safe: bool = False, clear: bool = False) -> None:
        if not self._scan_result:
            return
        for it in self._scan_result.findings:
            if clear:
                it.is_selected = False
            elif only_safe:
                it.is_selected = it.risk_level == RiskLevel.SAFE
        self._render_findings()

    # ---- Heavy folders & top files ----
    def _on_heavy_drive_filter_changed(self) -> None:
        self._render_dir_tree()
        self._render_top_files()

    def _render_dir_tree(self) -> None:
        self.dir_tree.clear()
        if not self._scan_result:
            return
        drv_flt = str(self.heavy_drive_filter.currentData() or "").upper()

        def add_node(parent_item: QTreeWidgetItem | None, node: DirectoryNode) -> None:
            ti = QTreeWidgetItem([node.name, node.formatted_size, _make_share_bar(node.share_percent), str(node.file_count)])
            ti.setData(0, Qt.ItemDataRole.UserRole, node.path)
            ti.setToolTip(0, node.path)
            ti.setToolTip(2, f"{node.share_percent:.1f}% от родительской папки")
            if parent_item is None:
                self.dir_tree.addTopLevelItem(ti)
            else:
                parent_item.addChild(ti)
            for child in node.children:
                add_node(ti, child)

        for root_node in self._scan_result.directory_tree:
            if drv_flt and extract_drive_letter(root_node.path) != drv_flt:
                continue
            add_node(None, root_node)
        self.dir_tree.expandToDepth(0)

    def _render_top_files(self) -> None:
        drv_flt = str(self.heavy_drive_filter.currentData() or "").upper()
        files = [
            f
            for f in (self._scan_result.top_files if self._scan_result else [])
            if not drv_flt or f.drive_letter == drv_flt
        ]
        self.top_files_table.setRowCount(len(files))
        for row, it in enumerate(files):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            chk.setCheckState(Qt.CheckState.Unchecked)
            chk.setData(Qt.ItemDataRole.UserRole, it.path)
            self.top_files_table.setItem(row, 0, chk)
            _set_cell(self.top_files_table, row, 1, it.file_name)
            _set_cell(self.top_files_table, row, 2, it.formatted_size, align_right=True)
            _set_cell(self.top_files_table, row, 3, it.path)
        _fit_cols(self.top_files_table, (44, 210, 100))

    # ---- Duplicates ----
    def _render_duplicates(self) -> None:
        self.dup_tree.clear()
        groups = self._scan_result.duplicate_groups if self._scan_result else []
        if not groups:
            self.dup_summary.setText("Дубликаты не найдены.")
            return
        drv_flt = str(self.dup_drive_filter.currentData() or "")
        filtered_groups = []
        for g in groups:
            drives_in_group = {f.drive_letter for f in g.files if f.drive_letter}
            if drv_flt == "__CROSS__":
                if len(drives_in_group) < 2:
                    continue
            elif drv_flt:
                if drv_flt.upper() not in drives_in_group:
                    continue
            filtered_groups.append(g)

        wasted = sum(g.wasted_bytes for g in filtered_groups)
        self.dup_summary.setText(
            f"Групп дубликатов: {len(filtered_groups)} / {len(groups)} • Потенциально лишнего места: {format_bytes(wasted)}"
        )
        for g in filtered_groups:
            drives_tag = ", ".join(sorted({f.drive_letter for f in g.files if f.drive_letter}))
            hdr = QTreeWidgetItem([
                f"Группа {g.group_id} ({len(g.files)} копий • {drives_tag}, лишнее: {g.formatted_wasted_size})",
                g.formatted_file_size,
                g.sha256[:10],
                "",
            ])
            hdr.setFirstColumnSpanned(False)
            self.dup_tree.addTopLevelItem(hdr)
            for idx, it in enumerate(g.files):
                tag = " (оригинал)" if idx == 0 else " (копия)"
                child = QTreeWidgetItem([it.file_name + tag, it.formatted_size, g.sha256[:10], it.path])
                child.setFlags(child.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                child.setCheckState(0, Qt.CheckState.Unchecked)
                child.setData(0, Qt.ItemDataRole.UserRole, it.path)
                child.setToolTip(3, it.path)
                hdr.addChild(child)
            hdr.setExpanded(True)

    def _on_dup_item_changed(self, _item: QTreeWidgetItem, col: int) -> None:
        if col == 0:
            self._update_drive_forecasts()

    def _select_duplicate_copies(self) -> None:
        if not self._scan_result:
            return
        raw_strat = str(self.dup_strategy_combo.currentData() or DuplicateKeepStrategy.NON_SYSTEM_DRIVE.value)
        try:
            strategy = DuplicateKeepStrategy(raw_strat)
        except ValueError:
            strategy = DuplicateKeepStrategy.OLDEST
        allowed = None if self._last_scan_used_custom_target else self.get_selected_drives()
        to_remove = {
            p.lower()
            for p in choose_duplicate_paths_to_remove(
                self._scan_result.duplicate_groups,
                strategy=strategy,
                allowed_drives=allowed,
            )
        }
        self.dup_tree.blockSignals(True)
        for i in range(self.dup_tree.topLevelItemCount()):
            grp = self.dup_tree.topLevelItem(i)
            for j in range(grp.childCount()):
                ch = grp.child(j)
                p = str(ch.data(0, Qt.ItemDataRole.UserRole) or "").lower()
                ch.setCheckState(0, Qt.CheckState.Checked if p in to_remove else Qt.CheckState.Unchecked)
        self.dup_tree.blockSignals(False)
        self._update_drive_forecasts()

    def _clear_duplicate_selection(self) -> None:
        self.dup_tree.blockSignals(True)
        for i in range(self.dup_tree.topLevelItemCount()):
            grp = self.dup_tree.topLevelItem(i)
            for j in range(grp.childCount()):
                grp.child(j).setCheckState(0, Qt.CheckState.Unchecked)
        self.dup_tree.blockSignals(False)
        self._update_drive_forecasts()

    # ---- Dry-run & Cleanup execution ----
    def _selected_mode(self) -> CleanupActionMode:
        return CleanupActionMode(str(self.mode_combo.currentData() or CleanupActionMode.QUARANTINE.value))

    def _preview_dry_run(self) -> None:
        if not self._scan_result or self._busy:
            return
        selected = [f for f in self._scan_result.findings if f.is_selected and f.risk_level != RiskLevel.LOCKED_RESTRICTED]
        if not selected:
            QMessageBox.information(self, "Dry-run", "Выберите хотя бы один файл или папку.")
            return
        allowed = None if self._last_scan_used_custom_target else self.get_selected_drives()
        self._set_busy(True)
        self.status_label.setText("Построение плана (Dry-run)...")

        def _worker() -> None:
            try:
                plan = self.cleaner.build_dry_run_plan(selected, allowed_drives=allowed)
                self.dry_run_ready.emit(plan, selected, "preview", "Dry-run", allowed)
            except Exception as exc:
                self.dry_run_ready.emit(None, selected, "preview", str(exc), allowed)

        threading.Thread(target=_worker, daemon=True).start()

    def _run_cleanup_for_items(self, items: list[ScanItem], label: str) -> None:
        if self._busy:
            return
        if not items:
            QMessageBox.information(self, "Очистка", "Выберите хотя бы один файл или папку.")
            return
        allowed = None if self._last_scan_used_custom_target else self.get_selected_drives()
        self._set_busy(True)
        self.status_label.setText("Проверка блокировок и прав (Dry-run)...")

        def _worker() -> None:
            try:
                plan = self.cleaner.build_dry_run_plan(items, allowed_drives=allowed)
                self.dry_run_ready.emit(plan, items, "execute", label, allowed)
            except Exception as exc:
                self.dry_run_ready.emit(None, items, "error", str(exc), allowed)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_dry_run_ready(self, plan: object, _items: object, mode_flag: str, label: str, allowed: object) -> None:
        self._set_busy(False)
        if plan is None or mode_flag == "error":
            QMessageBox.warning(self, "Dry-run", f"Ошибка построения плана:\n{label}")
            self.status_label.setText("Ошибка dry-run")
            return
        assert isinstance(plan, DryRunPlan)
        if mode_flag == "preview":
            msg = (
                f"К очистке: {len(plan.actionable_items)} элементов ({plan.formatted_reclaimable})\n"
                f"Будет пропущено (блокировка / защита / невыбранный диск): {len(plan.skipped_items)} ({plan.formatted_skipped})"
            )
            forecast = self._format_by_drive_forecast(plan.reclaimable_by_drive())
            if forecast:
                msg += f"\n\nПрогноз по дискам (Было → Станет):\n{forecast}"
            if plan.skipped_items:
                preview = "\n".join(f"• {Path(s.path).name}: {s.skip_reason}" for s in plan.skipped_items[:8])
                msg += f"\n\nПримеры пропусков:\n{preview}"
            self.status_label.setText("Dry-run завершён")
            QMessageBox.information(self, "Предпросмотр (Dry-run)", msg)
            return

        if not plan.actionable_items:
            self.status_label.setText("Нет доступных элементов для очистки")
            QMessageBox.information(
                self,
                "Очистка",
                f"Нет доступных элементов для очистки.\nПропущено: {len(plan.skipped_items)}.",
            )
            return
        mode = self._selected_mode()
        mode_txt = "в изолированный Карантин (можно откатить)" if mode == CleanupActionMode.QUARANTINE else "в Корзину Windows"
        forecast = self._format_by_drive_forecast(plan.reclaimable_by_drive())
        forecast_block = f"\n\nПрогноз по дискам:\n{forecast}" if forecast else ""
        ans = QMessageBox.question(
            self,
            "Подтверждение очистки",
            f"{label}: {len(plan.actionable_items)} элементов ({plan.formatted_reclaimable}).\n"
            f"Пропущено: {len(plan.skipped_items)}.{forecast_block}\n\nПереместить {mode_txt}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            self.status_label.setText("Очистка отменена")
            return

        self._cancel_event.clear()
        self._set_busy(True)
        self.progress_bar.setValue(0)
        self.status_label.setText("Выполнение очистки...")

        def _exec_worker() -> None:
            try:
                res = self.cleaner.execute_plan(
                    plan,
                    mode,
                    cancel_event=self._cancel_event,
                    progress_cb=lambda d, t, p, f: self.clean_progress.emit(d, t, p, f),
                    allowed_drives=allowed if isinstance(allowed, list) else None,
                )
                self.clean_finished.emit(res, "")
            except Exception as exc:
                self.clean_finished.emit(None, str(exc))

        threading.Thread(target=_exec_worker, daemon=True).start()

    def _execute_selected_findings(self) -> None:
        if not self._scan_result:
            return
        sel = [f for f in self._scan_result.findings if f.is_selected and f.risk_level != RiskLevel.LOCKED_RESTRICTED]
        self._run_cleanup_for_items(sel, "Очистить находки")

    def _execute_selected_top_files(self) -> None:
        if not self._scan_result:
            return
        paths = set()
        for r in range(self.top_files_table.rowCount()):
            chk = self.top_files_table.item(r, 0)
            if chk and chk.checkState() == Qt.CheckState.Checked:
                paths.add(str(chk.data(Qt.ItemDataRole.UserRole) or ""))
        sel = [f for f in self._scan_result.top_files if f.path in paths]
        self._run_cleanup_for_items(sel, "Удалить крупные файлы")

    def _execute_selected_duplicates(self) -> None:
        if not self._scan_result:
            return
        paths: set[str] = set()
        for i in range(self.dup_tree.topLevelItemCount()):
            grp = self.dup_tree.topLevelItem(i)
            for j in range(grp.childCount()):
                ch = grp.child(j)
                if ch.checkState(0) == Qt.CheckState.Checked:
                    paths.add(str(ch.data(0, Qt.ItemDataRole.UserRole) or ""))
        sel = [f for g in self._scan_result.duplicate_groups for f in g.files if f.path in paths]
        self._run_cleanup_for_items(sel, "Удалить дубликаты")

    def _on_clean_progress(self, done: int, total: int, _path: str, freed: int) -> None:
        pct = int((done / max(1, total)) * 100)
        self.progress_bar.setValue(pct)
        self.status_label.setText(f"Очистка {done}/{total} • Освобождено: {format_bytes(freed)}")

    def _on_clean_finished(self, res: object, err: str) -> None:
        self._set_busy(False)
        if err:
            QMessageBox.warning(self, "Очистка", f"Ошибка:\n{err}")
            return
        if not isinstance(res, CleanupExecutionResult):
            return
        removed = {p.lower() for p in res.succeeded_paths}
        if self._scan_result and removed:
            self._scan_result.findings = [f for f in self._scan_result.findings if f.path.lower() not in removed]
            self._scan_result.top_files = [f for f in self._scan_result.top_files if f.path.lower() not in removed]
            new_groups = []
            for g in self._scan_result.duplicate_groups:
                g.files = [f for f in g.files if f.path.lower() not in removed]
                if len(g.files) >= 2:
                    new_groups.append(g)
            self._scan_result.duplicate_groups = new_groups
            self._render_findings()
            self._render_top_files()
            self._render_duplicates()

        self.storage.append_history(
            RunHistoryEntry(
                action=f"Очистка ({res.mode.value})",
                details=f"Успешно: {res.succeeded_count}, пропущено: {res.skipped_count}, ошибок: {res.failed_count}",
                items_count=res.succeeded_count,
                bytes_affected=res.freed_bytes,
                session_id=res.quarantine_session_id or "",
                status="Отменено" if res.was_cancelled else ("OK" if res.failed_count == 0 else "С ошибками"),
            )
        )
        if self.settings.auto_purge_quarantine:
            self.quarantine.apply_auto_retention(
                self.settings.quarantine_max_age_days,
                self.settings.quarantine_max_total_bytes,
            )
        self._reload_quarantine_and_history()
        self._refresh_drives_summary(async_recycle=True)
        self.progress_bar.setValue(100)
        self.status_label.setText(f"Очищено {res.succeeded_count} шт. ({res.formatted_freed})")
        QMessageBox.information(
            self,
            "Очистка завершена",
            f"Успешно: {res.succeeded_count} ({res.formatted_freed})\n"
            f"Пропущено: {res.skipped_count}\nОшибок: {res.failed_count}",
        )

    # ---- Quarantine & History ----
    def _reload_quarantine_and_history(self) -> None:
        self._sessions = self.quarantine.list_sessions()
        total_b = sum(s.active_size_bytes for s in self._sessions)
        by_drv = self.quarantine.usage_by_drive()
        self._quarantine_usage_cache = by_drv
        drv_str = ""
        if by_drv:
            drv_str = " (" + ", ".join(f"{d}: {format_bytes(b)}" for d, b in sorted(by_drv.items())) + ")"
        self.q_summary.setText(f"Сессий: {len(self._sessions)} • Активный объём: {format_bytes(total_b)}{drv_str}")

        for drv, card in self._drive_cards.items():
            card.update_info(card.info, quarantine_bytes=by_drv.get(drv, 0))

        self.sessions_table.setRowCount(len(self._sessions))
        for r, s in enumerate(self._sessions):
            _set_cell(self.sessions_table, r, 0, s.session_id)
            _set_cell(self.sessions_table, r, 1, s.created_at[:19].replace("T", " "))
            _set_cell(self.sessions_table, r, 2, f"{s.active_entry_count}/{len(s.entries)}", align_right=True)
            _set_cell(self.sessions_table, r, 3, s.formatted_active_size, align_right=True)
        _fit_cols(self.sessions_table, (200, 145, 95, 95))
        if self._sessions and self.sessions_table.currentRow() < 0:
            self.sessions_table.selectRow(0)
        self._render_session_entries()

        hist = self.storage.load_history()
        self.history_table.setRowCount(len(hist))
        for r, h in enumerate(hist):
            _set_cell(self.history_table, r, 0, h.timestamp)
            _set_cell(self.history_table, r, 1, h.action)
            _set_cell(self.history_table, r, 2, str(h.items_count), align_right=True)
            _set_cell(self.history_table, r, 3, h.formatted_bytes, align_right=True)
            _set_cell(self.history_table, r, 4, h.details)
        _fit_cols(self.history_table, (140, 150, 80, 95))

    def _selected_session(self) -> QuarantineSession | None:
        row = self.sessions_table.currentRow()
        if 0 <= row < len(self._sessions):
            return self._sessions[row]
        return None

    def _render_session_entries(self) -> None:
        sess = self._selected_session()
        entries = sess.entries if sess else []
        self.entries_table.setRowCount(len(entries))
        for r, e in enumerate(entries):
            _set_cell(self.entries_table, r, 0, e.file_name)
            _set_cell(self.entries_table, r, 1, e.formatted_size, align_right=True)
            _set_cell(
                self.entries_table,
                r,
                2,
                e.status,
                color=self._theme.status_running if e.status == "restored" else self._theme.status_pending,
            )
            _set_cell(self.entries_table, r, 3, e.original_path)
        _fit_cols(self.entries_table, (180, 95, 100))

    def _restore_selected_session(self) -> None:
        if self._busy:
            return
        sess = self._selected_session()
        if not sess:
            QMessageBox.information(self, "Карантин", "Выберите сессию карантина в таблице.")
            return
        self._set_busy(True)
        self.status_label.setText(f"Восстановление сессии {sess.session_id}...")

        def _worker() -> None:
            results = self.quarantine.restore_session(sess)
            ok_cnt = sum(1 for r in results if r.success)
            conflicts = sum(1 for r in results if r.conflict_detected)
            self.restore_done.emit(sess.session_id, ok_cnt, conflicts)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_restore_done(self, session_id: str, ok_cnt: int, conflicts: int) -> None:
        self._set_busy(False)
        self.storage.append_history(
            RunHistoryEntry(
                action="Откат сессии",
                details=f"Восстановлено: {ok_cnt}, конфликтов: {conflicts}",
                items_count=ok_cnt,
                session_id=session_id,
            )
        )
        self._reload_quarantine_and_history()
        self.status_label.setText(f"Восстановлено: {ok_cnt}")
        QMessageBox.information(self, "Восстановление", f"Восстановлено файлов: {ok_cnt}\nКонфликтов: {conflicts}")

    def _restore_selected_entry(self) -> None:
        sess = self._selected_session()
        row = self.entries_table.currentRow()
        if not sess or not (0 <= row < len(sess.entries)):
            QMessageBox.information(self, "Карантин", "Выберите файл в таблице «Файлы выбранной сессии».")
            return
        entry = sess.entries[row]
        res = self.quarantine.restore_entry(sess, entry.id)
        if not res.success and res.conflict_detected:
            ans = QMessageBox.question(
                self,
                "Конфликт при восстановлении",
                f"Файл уже существует:\n{entry.original_path}\n\nПерезаписать?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                res = self.quarantine.restore_entry(sess, entry.id, overwrite_existing=True)
        self._reload_quarantine_and_history()
        QMessageBox.information(self, "Восстановление", res.message)

    def _purge_selected_session(self) -> None:
        if self._busy:
            return
        sess = self._selected_session()
        if not sess:
            QMessageBox.information(self, "Карантин", "Выберите сессию карантина в таблице.")
            return
        ans = QMessageBox.question(
            self,
            "Удалить сессию карантина",
            f"Окончательно удалить сессию «{sess.session_id}» ({sess.formatted_active_size})?\nОткат станет невозможен.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._set_busy(True)
            self.status_label.setText(f"Удаление сессии {sess.session_id}...")

            def _worker() -> None:
                ok, err = self.quarantine.purge_session(sess)
                self.purge_done.emit(ok, err)

            threading.Thread(target=_worker, daemon=True).start()

    def _on_purge_done(self, ok: bool, err: str) -> None:
        self._set_busy(False)
        if not ok:
            QMessageBox.warning(self, "Карантин", err)
        self._reload_quarantine_and_history()
        self.status_label.setText("Сессия удалена" if ok else "Ошибка удаления сессии")

    def _check_retention(self) -> None:
        prev = self.quarantine.preview_retention(
            self.settings.quarantine_max_age_days,
            self.settings.quarantine_max_total_bytes,
        )
        if not prev.has_warnings:
            QMessageBox.information(
                self,
                "Лимиты карантина",
                f"Всё в норме.\nТекущий объём: {format_bytes(prev.current_total_bytes)} "
                f"(лимит {format_bytes(prev.max_total_bytes)}, срок {prev.max_age_days} дн.).",
            )
            return
        to_purge = prev.sessions_to_purge
        ans = QMessageBox.question(
            self,
            "Лимиты карантина",
            f"Найдено устаревших/лишних сессий: {len(to_purge)} ({format_bytes(prev.bytes_to_reclaim)}).\n"
            "Окончательно очистить их?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            for s in to_purge:
                self.quarantine.purge_session(s)
            self._reload_quarantine_and_history()

    # ---- Rules & Whitelist ----
    def _render_rules(self) -> None:
        self.rules_table.blockSignals(True)
        self.rules_table.setRowCount(len(self.rules_list))
        for r, rule in enumerate(self.rules_list):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            chk.setCheckState(Qt.CheckState.Checked if rule.is_enabled else Qt.CheckState.Unchecked)
            self.rules_table.setItem(r, 0, chk)
            _set_cell(self.rules_table, r, 1, rule.name)
            _set_cell(self.rules_table, r, 2, rule.category)
            _set_cell(self.rules_table, r, 3, rule.risk_level.value, color=self._risk_color(rule.risk_level))
            _set_cell(self.rules_table, r, 4, f"{rule.min_age_days} дн.", align_right=True)
            _set_cell(self.rules_table, r, 5, ", ".join(rule.target_paths))
        self.rules_table.blockSignals(False)
        _fit_cols(self.rules_table, (44, 210, 145, 78, 70))

    def _on_rule_toggled(self, item: QTableWidgetItem) -> None:
        if item.column() != 0:
            return
        row = item.row()
        if 0 <= row < len(self.rules_list):
            self.rules_list[row].is_enabled = item.checkState() == Qt.CheckState.Checked
            self.rules_engine.update_rules(self.rules_list)
            self.storage.save_rules(self.rules_list)

    def _add_rule(self) -> None:
        dlg = _AddRuleDialog(self.safety, self)
        if dlg.exec() and dlg.result_rule:
            self.rules_list.append(dlg.result_rule)
            self.rules_engine.update_rules(self.rules_list)
            self.storage.save_rules(self.rules_list)
            self._render_rules()

    def _delete_rule(self) -> None:
        row = self.rules_table.currentRow()
        if not (0 <= row < len(self.rules_list)):
            return
        self.rules_list.pop(row)
        self.rules_engine.update_rules(self.rules_list)
        self.storage.save_rules(self.rules_list)
        self._render_rules()

    def _reset_rules(self) -> None:
        if QMessageBox.question(
            self,
            "Сброс правил",
            "Восстановить стандартный набор правил очистки?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.rules_list = create_default_rules()
            self.rules_engine.update_rules(self.rules_list)
            self.storage.save_rules(self.rules_list)
            self._render_rules()

    def _render_whitelist(self) -> None:
        self.wl_list.clear()
        for p in self.whitelist.exact_paths:
            self.wl_list.addItem(f"[Файл] {p}")
        for p in self.whitelist.directory_prefixes:
            self.wl_list.addItem(f"[Папка] {p}")
        for p in self.whitelist.glob_patterns:
            self.wl_list.addItem(f"[Маска] {p}")

    def _add_whitelist_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Добавить папку в белый список")
        if folder and folder not in self.whitelist.directory_prefixes:
            self.whitelist.directory_prefixes.append(folder)
            self.safety.update_whitelist(self.whitelist)
            self.storage.save_whitelist(self.whitelist)
            self._render_whitelist()

    def _add_whitelist_pattern(self) -> None:
        txt, ok = QInputDialog.getText(self, "Добавить исключение", "Путь или glob-маска (например *.iso):")
        val = txt.strip()
        if not ok or not val:
            return
        if "*" in val or "?" in val:
            self.whitelist.glob_patterns.append(val)
        else:
            self.whitelist.exact_paths.append(val)
        self.safety.update_whitelist(self.whitelist)
        self.storage.save_whitelist(self.whitelist)
        self._render_whitelist()

    def _remove_whitelist_item(self) -> None:
        row = self.wl_list.currentRow()
        if row < 0:
            return
        n_exact = len(self.whitelist.exact_paths)
        n_pref = len(self.whitelist.directory_prefixes)
        if row < n_exact:
            self.whitelist.exact_paths.pop(row)
        elif row < n_exact + n_pref:
            self.whitelist.directory_prefixes.pop(row - n_exact)
        else:
            self.whitelist.glob_patterns.pop(row - n_exact - n_pref)
        self.safety.update_whitelist(self.whitelist)
        self.storage.save_whitelist(self.whitelist)
        self._render_whitelist()

    # ---- Context menus & Export ----
    def _show_path_menu(self, path: str, global_pos: QPoint) -> None:
        if not path:
            return
        menu = StyledMenu(self)
        menu.addAction("Открыть в Проводнике").triggered.connect(lambda: open_in_explorer(path))
        menu.addAction("Копировать путь").triggered.connect(lambda: QApplication.clipboard().setText(path))
        menu.addAction("Добавить в исключения").triggered.connect(lambda: self._quick_whitelist(path))
        menu.exec(global_pos)

    def _quick_whitelist(self, path: str) -> None:
        if path not in self.whitelist.exact_paths:
            self.whitelist.exact_paths.append(path)
            self.safety.update_whitelist(self.whitelist)
            self.storage.save_whitelist(self.whitelist)
            self._render_whitelist()

    def _on_findings_context_menu(self, pos: QPoint) -> None:
        row = self.findings_table.rowAt(pos.y())
        if 0 <= row < len(self._visible_findings):
            self._show_path_menu(self._visible_findings[row].path, self.findings_table.viewport().mapToGlobal(pos))

    def _on_top_files_menu(self, pos: QPoint) -> None:
        row = self.top_files_table.rowAt(pos.y())
        if row >= 0:
            item = self.top_files_table.item(row, 3)
            if item:
                self._show_path_menu(item.text(), self.top_files_table.viewport().mapToGlobal(pos))

    def _on_dir_tree_menu(self, pos: QPoint) -> None:
        ti = self.dir_tree.itemAt(pos)
        if ti:
            path = str(ti.data(0, Qt.ItemDataRole.UserRole) or "")
            self._show_path_menu(path, self.dir_tree.viewport().mapToGlobal(pos))

    def _on_dup_tree_menu(self, pos: QPoint) -> None:
        ti = self.dup_tree.itemAt(pos)
        if ti:
            path = str(ti.data(0, Qt.ItemDataRole.UserRole) or "")
            self._show_path_menu(path, self.dup_tree.viewport().mapToGlobal(pos))

    def _export(self, fmt: str) -> None:
        if not self._scan_result or not self._scan_result.findings:
            QMessageBox.information(self, "Экспорт", "Нет данных для экспорта. Сначала выполните сканирование.")
            return
        flt = "CSV (*.csv)" if fmt == "csv" else "JSON (*.json)"
        default_name = f"disksweep_report.{fmt}"
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт отчёта", default_name, flt)
        if not path:
            return
        try:
            if fmt == "csv":
                self.storage.export_findings_csv(self._scan_result.findings, path)
            else:
                self.storage.export_findings_json(self._scan_result.findings, path)
            QMessageBox.information(self, "Экспорт", f"Сохранено:\n{path}")
        except Exception as exc:
            QMessageBox.warning(self, "Ошибка экспорта", str(exc))
