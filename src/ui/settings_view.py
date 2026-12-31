"""Themes & Settings view with preset switcher, live color/glow/radius customizer, and import/export."""

from __future__ import annotations

from pathlib import Path
import webbrowser

from PyQt6.QtCore import QPoint, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QMouseEvent
from PyQt6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
    QWidget,
)

from src.catalog_client import DEFAULT_CATALOG_URL
from src.hotkey_manager import HOTKEY_PRESETS
from src.i18n import build_problem_report_zip, set_language, tr
from src.logger import set_log_level
from src.models import (
    MANAGEMENT_SECTIONS,
    TOGGLEABLE_SECTION_IDS,
    AppSettings,
    ThemeConfig,
    new_id,
)
from src.paths import get_data_dir
from src.safety_center import create_system_restore_point, export_data_zip, import_data_zip
from src.self_updater import (
    LAUNCHER_GITHUB_OWNER,
    LAUNCHER_GITHUB_REPO,
    LAUNCHER_GITHUB_REPO_URL,
    get_current_exe_backup_path,
    get_launcher_backup_info,
    inspect_update_binary,
    launch_offline_self_update,
)
from src.theme_engine import ThemeEngine
from src.ui.flow_layout import FlowLayout
from src.ui.widgets import SmoothSlider, ToggleSwitch
from src.version import APP_VERSION
from src.win_utils import get_windows_autostart, open_in_explorer, set_windows_autostart

SETTINGS_SECTIONS: list[tuple[str, str]] = [
    ("appearance", "settings.tab.appearance"),
    ("system", "settings.tab.system"),
    ("sections", "settings.tab.sections"),
    ("scheduler", "settings.tab.scheduler"),
    ("updates", "settings.tab.updates"),
    ("data_safety", "settings.tab.data_safety"),
]

COLOR_FIELDS: list[tuple[str, str]] = [
    ("bg_window", "Фон окна"),
    ("bg_sidebar", "Фон сайдбара"),
    ("bg_card", "Фон карточек"),
    ("accent", "Акцентный цвет"),
    ("status_running", "Статус: Работает"),
    ("status_stopped", "Статус: Остановлено"),
    ("status_error", "Статус: Ошибка"),
    ("status_pending", "Статус: Переход"),
    ("text_primary", "Основной текст"),
    ("border_color", "Цвет рамок"),
]


class ThemePresetCard(QFrame):
    clicked = pyqtSignal(str)
    delete_requested = pyqtSignal(str)

    def __init__(self, theme: ThemeConfig, selected: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme_id = theme.id
        self.setObjectName("ThemePresetCard")
        self.setProperty("selected", selected)
        self.setFixedSize(172, 92)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(4)
        name = QLabel(theme.name)
        name.setStyleSheet("font-size: 13px; font-weight: 600;")
        top_row.addWidget(name, 1)
        if not theme.is_builtin:
            self.delete_btn = QPushButton("✕")
            self.delete_btn.setObjectName("ThemePresetDeleteBtn")
            self.delete_btn.setToolTip("Удалить тему")
            self.delete_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self.delete_btn.clicked.connect(lambda _c=False: self.delete_requested.emit(self.theme_id))
            top_row.addWidget(self.delete_btn)
        layout.addLayout(top_row)

        swatches = QHBoxLayout()
        swatches.setSpacing(6)
        for col in (theme.bg_window, theme.bg_card, theme.accent, theme.status_running, theme.status_error):
            dot = QLabel()
            dot.setFixedSize(20, 20)
            dot.setStyleSheet(f"background-color: {col}; border: 1px solid rgba(255,255,255,0.22); border-radius: 10px;")
            swatches.addWidget(dot)
        swatches.addStretch(1)
        layout.addLayout(swatches)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.theme_id)
            event.accept()
            return
        super().mousePressEvent(event)


class SettingsView(QWidget):
    theme_updated = pyqtSignal(object)      # ThemeConfig (live preview)
    settings_changed = pyqtSignal(object)   # AppSettings
    language_changed = pyqtSignal(str)
    hotkey_changed = pyqtSignal(bool, str)
    data_imported = pyqtSignal()
    quit_for_update_requested = pyqtSignal()
    disabled_sections_changed = pyqtSignal(list)
    check_launcher_update_requested = pyqtSignal()
    install_launcher_update_requested = pyqtSignal()
    install_selected_launcher_version_requested = pyqtSignal(object)  # CatalogLauncherRelease
    _bg_result = pyqtSignal(str, bool, str)  # kind, ok, message
    _update_inspected = pyqtSignal(object)   # UpdateBinaryInfo

    def __init__(
        self,
        theme_engine: ThemeEngine,
        settings: AppSettings,
        parent: QWidget | None = None,
        *,
        scheduler=None,
    ) -> None:
        super().__init__(parent)
        self._engine = theme_engine
        self._settings = settings
        self._scheduler = scheduler
        self._scheduler_view: QWidget | None = None
        self._current_theme: ThemeConfig = self._resolve_active_theme()
        self._color_buttons: dict[str, QPushButton] = {}
        self.section_buttons: dict[str, QPushButton] = {}
        self._section_pages: dict[str, QWidget] = {}
        self._section_switches: dict[str, ToggleSwitch] = {}
        self._section_desc_labels: dict[str, QLabel] = {}
        self._all_switches: list[ToggleSwitch] = []
        self._launcher_catalog_releases: list[object] = []
        self._current_section = "appearance"

        self._theme_timer = QTimer(self)
        self._theme_timer.setSingleShot(True)
        self._theme_timer.setInterval(35)
        self._theme_timer.timeout.connect(lambda: self.theme_updated.emit(self._current_theme))

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(350)
        self._save_timer.timeout.connect(lambda: self.settings_changed.emit(self._settings))

        self._bg_result.connect(self._on_bg_result)
        self._update_inspected.connect(self._on_update_inspected)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 16)
        root.setSpacing(12)

        self.title_lbl = QLabel(tr("settings.title"))
        self.title_lbl.setObjectName("PageTitle")
        root.addWidget(self.title_lbl)

        # Top section switcher bar
        self.section_bar = QFrame(self)
        self.section_bar.setObjectName("SettingsTabBar")
        sb_layout = QHBoxLayout(self.section_bar)
        sb_layout.setContentsMargins(6, 6, 6, 6)
        sb_layout.setSpacing(6)
        for sec_key, label_key in SETTINGS_SECTIONS:
            btn = QPushButton(tr(label_key))
            btn.setObjectName("SettingsSectionBtn")
            btn.setProperty("active", False)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, k=sec_key: self.set_active_section(k))
            self.section_buttons[sec_key] = btn
            sb_layout.addWidget(btn)
        sb_layout.addStretch(1)
        root.addWidget(self.section_bar)

        self.section_stack = QStackedWidget(self)
        root.addWidget(self.section_stack, 1)

        def _make_section_page() -> tuple[QScrollArea, QVBoxLayout]:
            scroll = QScrollArea(self.section_stack)
            scroll.setWidgetResizable(True)
            page = QWidget()
            layout = QVBoxLayout(page)
            layout.setContentsMargins(0, 2, 8, 12)
            layout.setSpacing(16)
            scroll.setWidget(page)
            return scroll, layout

        # ---- Section 1: Appearance ----
        app_scroll, cl = _make_section_page()
        self._section_pages["appearance"] = app_scroll
        self.section_stack.addWidget(app_scroll)

        presets_card = QFrame()
        presets_card.setObjectName("PanelCard")
        pl = QVBoxLayout(presets_card)
        pl.setContentsMargins(18, 14, 18, 16)
        pl.setSpacing(10)
        p_head = QHBoxLayout()
        p_lbl = QLabel("Готовые палитры")
        p_lbl.setObjectName("SectionTitle")
        p_head.addWidget(p_lbl, 1)
        imp_btn = QPushButton("Импорт .json")
        imp_btn.clicked.connect(self._import_theme)
        exp_btn = QPushButton("Экспорт .json")
        exp_btn.clicked.connect(self._export_theme)
        self.delete_theme_btn = QPushButton("Удалить тему")
        self.delete_theme_btn.setObjectName("DangerBtn")
        self.delete_theme_btn.clicked.connect(self._delete_active_theme)
        p_head.addWidget(imp_btn)
        p_head.addWidget(exp_btn)
        p_head.addWidget(self.delete_theme_btn)
        pl.addLayout(p_head)

        self.presets_host = QWidget()
        self.presets_flow = FlowLayout(self.presets_host, margin=0, h_spacing=12, v_spacing=12)
        pl.addWidget(self.presets_host)
        cl.addWidget(presets_card)

        cust_card = QFrame()
        cust_card.setObjectName("PanelCard")
        cul = QVBoxLayout(cust_card)
        cul.setContentsMargins(18, 14, 18, 16)
        cul.setSpacing(12)
        c_head = QHBoxLayout()
        c_lbl = QLabel("Кастомизация темы (живое превью)")
        c_lbl.setObjectName("SectionTitle")
        c_head.addWidget(c_lbl, 1)
        reset_btn = QPushButton("Сбросить правки")
        reset_btn.clicked.connect(self._reset_overrides)
        save_preset_btn = QPushButton("Сохранить как пресет")
        save_preset_btn.setObjectName("AccentBtn")
        save_preset_btn.clicked.connect(self._save_as_preset)
        c_head.addWidget(reset_btn)
        c_head.addWidget(save_preset_btn)
        cul.addLayout(c_head)

        color_grid = QGridLayout()
        color_grid.setSpacing(10)
        for i, (field_key, label) in enumerate(COLOR_FIELDS):
            row = i // 2
            col = (i % 2) * 2
            lbl = QLabel(label)
            btn = QPushButton()
            btn.setFixedWidth(120)
            btn.clicked.connect(lambda _c=False, fk=field_key: self._pick_color(fk))
            self._color_buttons[field_key] = btn
            color_grid.addWidget(lbl, row, col)
            color_grid.addWidget(btn, row, col + 1)
        cul.addLayout(color_grid)

        sliders_grid = QGridLayout()
        sliders_grid.setSpacing(10)

        sliders_grid.addWidget(QLabel("Скругление углов:"), 0, 0)
        self.radius_slider = SmoothSlider(Qt.Orientation.Horizontal)
        self.radius_slider.setRange(0, 26)
        self.radius_slider.valueChanged.connect(self._on_slider_changed)
        self.radius_slider.sliderReleased.connect(self._flush_slider_timers)
        self.radius_val = QLabel("14 px")
        self.radius_val.setFixedWidth(56)
        sliders_grid.addWidget(self.radius_slider, 0, 1)
        sliders_grid.addWidget(self.radius_val, 0, 2)

        sliders_grid.addWidget(QLabel("Интенсивность свечения:"), 1, 0)
        self.glow_slider = SmoothSlider(Qt.Orientation.Horizontal)
        self.glow_slider.setRange(0, 100)
        self.glow_slider.valueChanged.connect(self._on_slider_changed)
        self.glow_slider.sliderReleased.connect(self._flush_slider_timers)
        self.glow_val = QLabel("45%")
        self.glow_val.setFixedWidth(56)
        sliders_grid.addWidget(self.glow_slider, 1, 1)
        sliders_grid.addWidget(self.glow_val, 1, 2)

        sliders_grid.addWidget(QLabel("Радиус размытия (glow):"), 2, 0)
        self.blur_slider = SmoothSlider(Qt.Orientation.Horizontal)
        self.blur_slider.setRange(0, 44)
        self.blur_slider.valueChanged.connect(self._on_slider_changed)
        self.blur_slider.sliderReleased.connect(self._flush_slider_timers)
        self.blur_val = QLabel("22 px")
        self.blur_val.setFixedWidth(56)
        sliders_grid.addWidget(self.blur_slider, 2, 1)
        sliders_grid.addWidget(self.blur_val, 2, 2)

        cul.addLayout(sliders_grid)

        glass_div = QFrame()
        glass_div.setObjectName("SidebarDivider")
        glass_div.setFixedHeight(1)
        cul.addWidget(glass_div)

        self.chk_glass = ToggleSwitch("Режим «Жидкое стекло» (прозрачность окна)")
        self.chk_glass.setChecked(settings.glass_enabled)
        self.chk_glass.toggled.connect(self._on_glass_changed)
        self._all_switches.append(self.chk_glass)
        cul.addWidget(self.chk_glass)

        glass_row = QHBoxLayout()
        glass_row.setContentsMargins(52, 0, 0, 0)
        glass_row.setSpacing(10)
        self.glass_lbl = QLabel("Непрозрачность стекла:")
        self.glass_lbl.setObjectName("ToolMeta")
        self.glass_slider = SmoothSlider(Qt.Orientation.Horizontal)
        self.glass_slider.setRange(35, 98)
        self.glass_slider.setValue(int(round(settings.glass_opacity * 100)))
        self.glass_slider.setEnabled(settings.glass_enabled)
        self.glass_slider.valueChanged.connect(self._on_glass_changed)
        self.glass_slider.sliderReleased.connect(self._flush_slider_timers)
        self.glass_val = QLabel(f"{int(round(settings.glass_opacity * 100))}%")
        self.glass_val.setFixedWidth(56)
        glass_row.addWidget(self.glass_lbl)
        glass_row.addWidget(self.glass_slider, 1)
        glass_row.addWidget(self.glass_val)
        cul.addLayout(glass_row)

        preview_wrap = QWidget()
        preview_row = QHBoxLayout(preview_wrap)
        preview_row.setContentsMargins(18, 18, 18, 18)
        preview_row.setSpacing(24)

        preview_lbl = QLabel("Превью:")
        preview_lbl.setObjectName("ToolMeta")
        preview_row.addWidget(preview_lbl)

        self.preview_running_card = QFrame()
        self.preview_running_card.setFixedSize(168, 56)
        pr_layout = QHBoxLayout(self.preview_running_card)
        pr_layout.setContentsMargins(14, 0, 14, 0)
        pr_layout.setSpacing(8)
        self.preview_running_dot = QLabel()
        self.preview_running_dot.setFixedSize(10, 10)
        pr_text = QLabel("Работает")
        pr_text.setStyleSheet("font-weight: 600; font-size: 12px; background: transparent; border: none;")
        pr_layout.addWidget(self.preview_running_dot)
        pr_layout.addWidget(pr_text, 1)
        self.preview_running_shadow = QGraphicsDropShadowEffect(self.preview_running_card)
        self.preview_running_shadow.setOffset(0, 2)
        self.preview_running_card.setGraphicsEffect(self.preview_running_shadow)
        preview_row.addWidget(self.preview_running_card)

        self.preview_hover_card = QFrame()
        self.preview_hover_card.setFixedSize(168, 56)
        ph_layout = QHBoxLayout(self.preview_hover_card)
        ph_layout.setContentsMargins(14, 0, 14, 0)
        ph_layout.setSpacing(8)
        self.preview_hover_dot = QLabel()
        self.preview_hover_dot.setFixedSize(10, 10)
        ph_text = QLabel("Наведение")
        ph_text.setStyleSheet("font-weight: 600; font-size: 12px; background: transparent; border: none;")
        ph_layout.addWidget(self.preview_hover_dot)
        ph_layout.addWidget(ph_text, 1)
        self.preview_hover_shadow = QGraphicsDropShadowEffect(self.preview_hover_card)
        self.preview_hover_shadow.setOffset(0, 2)
        self.preview_hover_card.setGraphicsEffect(self.preview_hover_shadow)
        preview_row.addWidget(self.preview_hover_card)

        preview_row.addStretch(1)
        cul.addWidget(preview_wrap)
        cl.addWidget(cust_card)
        cl.addStretch(1)

        # ---- Section 2: System ----
        sys_scroll, sys_page_l = _make_section_page()
        self._section_pages["system"] = sys_scroll
        self.section_stack.addWidget(sys_scroll)

        sys_card = QFrame()
        sys_card.setObjectName("PanelCard")
        sl = QVBoxLayout(sys_card)
        sl.setContentsMargins(18, 14, 18, 16)
        sl.setSpacing(10)
        s_lbl = QLabel("Окно, запуск и интерфейс")
        s_lbl.setObjectName("SectionTitle")
        sl.addWidget(s_lbl)

        self.chk_start_maximized = ToggleSwitch("Открывать приложение в полноэкранном режиме")
        self.chk_start_maximized.setChecked(settings.start_maximized)
        self.chk_start_maximized.toggled.connect(self._on_system_changed)
        self._all_switches.append(self.chk_start_maximized)
        sl.addWidget(self.chk_start_maximized)

        self.chk_close_tray = ToggleSwitch("Сразу сворачивать в трей при нажатии на ✕ (без диалога выбора)")
        self.chk_close_tray.setChecked(settings.minimize_to_tray_on_close)
        self.chk_close_tray.toggled.connect(self._on_system_changed)
        self._all_switches.append(self.chk_close_tray)
        sl.addWidget(self.chk_close_tray)

        self.chk_start_tray = ToggleSwitch("Запускать лаунчер свёрнутым в трей")
        self.chk_start_tray.setChecked(settings.start_minimized_to_tray)
        self.chk_start_tray.toggled.connect(self._on_system_changed)
        self._all_switches.append(self.chk_start_tray)
        sl.addWidget(self.chk_start_tray)

        self.chk_autostart_win = ToggleSwitch("Автозапуск с Windows (HKCU Run, без прав администратора)")
        self.chk_autostart_win.setChecked(get_windows_autostart() or settings.autostart_windows)
        self.chk_autostart_win.toggled.connect(self._on_autostart_win_toggled)
        self._all_switches.append(self.chk_autostart_win)
        sl.addWidget(self.chk_autostart_win)

        self.chk_hotkey = ToggleSwitch("Глобальная горячая клавиша вызова окна")
        self.chk_hotkey.setChecked(settings.hotkey_enabled)
        self.chk_hotkey.toggled.connect(self._on_hotkey_changed)
        self._all_switches.append(self.chk_hotkey)
        sl.addWidget(self.chk_hotkey)

        hk_row = QHBoxLayout()
        hk_row.setContentsMargins(52, 0, 0, 0)
        hk_row.addWidget(QLabel("Комбинация:"))
        self.hk_combo = QComboBox()
        self.hk_combo.setMinimumWidth(190)
        for spec, label in HOTKEY_PRESETS:
            self.hk_combo.addItem(label, spec)
        hk_idx = self.hk_combo.findData(settings.global_hotkey)
        self.hk_combo.setCurrentIndex(hk_idx if hk_idx >= 0 else 0)
        self.hk_combo.setEnabled(settings.hotkey_enabled)
        self.hk_combo.currentIndexChanged.connect(self._on_hotkey_changed)
        hk_row.addWidget(self.hk_combo)
        hk_row.addStretch(1)
        sl.addLayout(hk_row)

        lang_row = QHBoxLayout()
        lang_row.addWidget(QLabel("Язык интерфейса:"))
        self.lang_combo = QComboBox()
        self.lang_combo.setMinimumWidth(155)
        self.lang_combo.addItem("Русский (RU)", "ru")
        self.lang_combo.addItem("English (EN)", "en")
        l_idx = self.lang_combo.findData(settings.language)
        self.lang_combo.setCurrentIndex(l_idx if l_idx >= 0 else 0)
        self.lang_combo.currentIndexChanged.connect(self._on_language_changed)
        lang_row.addWidget(self.lang_combo)
        lang_row.addStretch(1)
        sl.addLayout(lang_row)
        sys_page_l.addWidget(sys_card)

        mon_card = QFrame()
        mon_card.setObjectName("PanelCard")
        ml = QVBoxLayout(mon_card)
        ml.setContentsMargins(18, 14, 18, 16)
        ml.setSpacing(10)
        m_lbl = QLabel("Мониторинг, логи и уведомления")
        m_lbl.setObjectName("SectionTitle")
        ml.addWidget(m_lbl)

        poll_row = QHBoxLayout()
        poll_row.addWidget(QLabel("Интервал проверки процессов:"))
        self.poll_spin = QSpinBox()
        self.poll_spin.setMinimumWidth(124)
        self.poll_spin.setRange(500, 15000)
        self.poll_spin.setSingleStep(250)
        self.poll_spin.setSuffix(" мс")
        self.poll_spin.setValue(settings.poll_interval_ms)
        self.poll_spin.valueChanged.connect(self._on_system_changed)
        poll_row.addWidget(self.poll_spin)
        poll_row.addSpacing(20)
        poll_row.addWidget(QLabel("Уровень логов:"))
        self.log_level_combo = QComboBox()
        self.log_level_combo.setMinimumWidth(118)
        for lvl in ("DEBUG", "INFO", "WARNING", "ERROR"):
            self.log_level_combo.addItem(lvl, lvl)
        ll_idx = self.log_level_combo.findData(settings.log_level)
        self.log_level_combo.setCurrentIndex(ll_idx if ll_idx >= 0 else 1)
        self.log_level_combo.currentIndexChanged.connect(self._on_system_changed)
        poll_row.addWidget(self.log_level_combo)
        poll_row.addStretch(1)
        ml.addLayout(poll_row)

        notif_row = QHBoxLayout()
        self.chk_notify_complete = QCheckBox("Toast: завершение задач")
        self.chk_notify_complete.setChecked(settings.notify_on_complete)
        self.chk_notify_complete.toggled.connect(self._on_system_changed)
        self.chk_notify_net = QCheckBox("Toast: обрыв сети")
        self.chk_notify_net.setChecked(settings.notify_on_net_drop)
        self.chk_notify_net.toggled.connect(self._on_system_changed)
        notif_row.addWidget(self.chk_notify_complete)
        notif_row.addWidget(self.chk_notify_net)
        notif_row.addSpacing(12)
        notif_row.addWidget(QLabel("Порог диска:"))
        self.low_disk_spin = QSpinBox()
        self.low_disk_spin.setMinimumWidth(116)
        self.low_disk_spin.setRange(1, 500)
        self.low_disk_spin.setSuffix(" ГБ")
        self.low_disk_spin.setValue(settings.notify_low_disk_gb)
        self.low_disk_spin.valueChanged.connect(self._on_system_changed)
        notif_row.addWidget(self.low_disk_spin)
        notif_row.addStretch(1)
        ml.addLayout(notif_row)
        sys_page_l.addWidget(mon_card)
        sys_page_l.addStretch(1)

        # ---- Section 3: Management Menu Sections ----
        sec_scroll, sec_page_l = _make_section_page()
        self._section_pages["sections"] = sec_scroll
        self.section_stack.addWidget(sec_scroll)

        sec_card = QFrame()
        sec_card.setObjectName("PanelCard")
        secl = QVBoxLayout(sec_card)
        secl.setContentsMargins(18, 14, 18, 16)
        secl.setSpacing(12)

        sec_head = QHBoxLayout()
        sec_lbl = QLabel("Функции меню «Управление»")
        sec_lbl.setObjectName("SectionTitle")
        sec_head.addWidget(sec_lbl, 1)
        self.btn_enable_all_sections = QPushButton("Включить все")
        self.btn_enable_all_sections.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_enable_all_sections.clicked.connect(lambda _c=False: self._set_all_sections_enabled(True))
        self.btn_disable_all_sections = QPushButton("Отключить все")
        self.btn_disable_all_sections.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_disable_all_sections.clicked.connect(lambda _c=False: self._set_all_sections_enabled(False))
        sec_head.addWidget(self.btn_enable_all_sections)
        sec_head.addWidget(self.btn_disable_all_sections)
        secl.addLayout(sec_head)

        sec_hint = QLabel(
            "Отключённые функции скрываются из левого меню «Управление», меню трея и палитры команд (Ctrl+K), "
            "а фоновый мониторинг ставится на паузу. "
            "Включать и отключать разделы можно также по ПКМ на любом пункте меню «Управление». "
            "Раздел «Темы и настройки» всегда остаётся доступным."
        )
        sec_hint.setObjectName("ToolMeta")
        sec_hint.setWordWrap(True)
        secl.addWidget(sec_hint)

        sec_grid = QGridLayout()
        sec_grid.setSpacing(10)
        disabled_set = set(settings.disabled_sections)
        for idx, (sec_id, label_key) in enumerate(MANAGEMENT_SECTIONS):
            item_box = QFrame()
            item_box.setObjectName("PanelCard")
            ibl = QVBoxLayout(item_box)
            ibl.setContentsMargins(12, 10, 12, 10)
            ibl.setSpacing(4)
            sw = ToggleSwitch(tr(label_key))
            sw.setChecked(sec_id not in disabled_set)
            sw.toggled.connect(lambda checked, k=sec_id: self._on_section_switch_toggled(k, checked))
            self._section_switches[sec_id] = sw
            self._all_switches.append(sw)
            ibl.addWidget(sw)

            desc = QLabel(tr(f"sec_desc.{sec_id}"))
            desc.setObjectName("ToolMeta")
            desc.setWordWrap(True)
            desc.setContentsMargins(52, 0, 0, 0)
            self._section_desc_labels[sec_id] = desc
            ibl.addWidget(desc)

            row = idx // 2
            col = idx % 2
            sec_grid.addWidget(item_box, row, col)
        sec_grid.setColumnStretch(0, 1)
        sec_grid.setColumnStretch(1, 1)
        secl.addLayout(sec_grid)
        sec_page_l.addWidget(sec_card)
        sec_page_l.addStretch(1)

        # ---- Section 4: Scheduler ----
        sched_scroll, sched_page_l = _make_section_page()
        self._section_pages["scheduler"] = sched_scroll
        self.section_stack.addWidget(sched_scroll)
        if self._scheduler is not None:
            from src.ui.scheduler_view import SchedulerView

            self._scheduler_view = SchedulerView(self._scheduler, self._current_theme, parent=sched_scroll)
            sched_page_l.addWidget(self._scheduler_view)
        else:
            sched_ph = QLabel("Планировщик задач недоступен в этом контексте.")
            sched_ph.setObjectName("PageSubtitle")
            sched_page_l.addWidget(sched_ph)
        sched_page_l.addStretch(1)

        # ---- Section 5: Updates ----
        upd_scroll, upd_page_l = _make_section_page()
        self._section_pages["updates"] = upd_scroll
        self.section_stack.addWidget(upd_scroll)

        gh_self_card = QFrame()
        gh_self_card.setObjectName("PanelCard")
        gsl = QVBoxLayout(gh_self_card)
        gsl.setContentsMargins(18, 14, 18, 16)
        gsl.setSpacing(10)

        gs_head = QHBoxLayout()
        gs_lbl = QLabel(f"Обновление Unified Tool Launcher (v{APP_VERSION})")
        gs_lbl.setObjectName("SectionTitle")
        gs_head.addWidget(gs_lbl, 1)
        repo_lbl = QLabel(f"GitHub: {LAUNCHER_GITHUB_OWNER}/{LAUNCHER_GITHUB_REPO}")
        repo_lbl.setObjectName("ToolMeta")
        gs_head.addWidget(repo_lbl)
        gsl.addLayout(gs_head)

        self.chk_launcher_update_on_start = ToggleSwitch("Проверять обновления лаунчера при запуске")
        self.chk_launcher_update_on_start.setChecked(settings.check_launcher_updates_on_start)
        self.chk_launcher_update_on_start.toggled.connect(self._on_system_changed)
        self._all_switches.append(self.chk_launcher_update_on_start)
        gsl.addWidget(self.chk_launcher_update_on_start)

        self.launcher_upd_status_lbl = QLabel("Нажмите «Проверить обновления», чтобы загрузить catalog.json.")
        self.launcher_upd_status_lbl.setObjectName("ToolMeta")
        self.launcher_upd_status_lbl.setWordWrap(True)
        gsl.addWidget(self.launcher_upd_status_lbl)

        self.launcher_cache_badge_lbl = QLabel("")
        self.launcher_cache_badge_lbl.setObjectName("ToolMeta")
        self.launcher_cache_badge_lbl.setWordWrap(True)
        self.launcher_cache_badge_lbl.hide()
        gsl.addWidget(self.launcher_cache_badge_lbl)

        self.launcher_upd_notes_lbl = QLabel("")
        self.launcher_upd_notes_lbl.setObjectName("ToolMeta")
        self.launcher_upd_notes_lbl.setWordWrap(True)
        self.launcher_upd_notes_lbl.hide()
        gsl.addWidget(self.launcher_upd_notes_lbl)

        self.launcher_upd_progress = QProgressBar()
        self.launcher_upd_progress.setRange(0, 100)
        self.launcher_upd_progress.setValue(0)
        self.launcher_upd_progress.hide()
        gsl.addWidget(self.launcher_upd_progress)

        gs_row = QHBoxLayout()
        gs_row.setSpacing(8)
        self.btn_check_launcher_update = QPushButton(f"↻ {tr('settings.check_launcher_update')}")
        self.btn_check_launcher_update.setObjectName("AccentBtn")
        self.btn_check_launcher_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_check_launcher_update.clicked.connect(self.check_launcher_update_requested.emit)

        self.btn_install_launcher_update = QPushButton("⬇ Скачать и обновить")
        self.btn_install_launcher_update.setObjectName("SuccessBtn")
        self.btn_install_launcher_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_install_launcher_update.hide()
        self.btn_install_launcher_update.clicked.connect(self.install_launcher_update_requested.emit)

        self.btn_open_launcher_github = QPushButton("Открыть GitHub Releases")
        self.btn_open_launcher_github.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_launcher_github.clicked.connect(
            lambda _c=False: webbrowser.open(f"{LAUNCHER_GITHUB_REPO_URL}/releases")
        )
        gs_row.addWidget(self.btn_check_launcher_update)
        gs_row.addWidget(self.btn_install_launcher_update)
        gs_row.addWidget(self.btn_open_launcher_github)
        gs_row.addStretch(1)
        gsl.addLayout(gs_row)

        ver_div = QFrame()
        ver_div.setObjectName("SidebarDivider")
        ver_div.setFixedHeight(1)
        gsl.addWidget(ver_div)

        ver_lbl = QLabel("Выбор версии и откат (из catalog.json):")
        ver_lbl.setObjectName("ToolMeta")
        gsl.addWidget(ver_lbl)

        ver_row = QHBoxLayout()
        ver_row.setSpacing(8)
        self.launcher_channel_combo = QComboBox()
        self.launcher_channel_combo.setMinimumWidth(170)
        self.launcher_channel_combo.addItem("Стабильные (stable)", "stable")
        self.launcher_channel_combo.addItem("Все (вкл. pre-release)", "prerelease")
        self.launcher_channel_combo.currentIndexChanged.connect(self._populate_launcher_version_combo)

        self.launcher_version_combo = QComboBox()
        self.launcher_version_combo.setMinimumWidth(260)
        self.launcher_version_combo.currentIndexChanged.connect(self._on_launcher_version_selected)

        self.btn_install_selected_launcher_ver = QPushButton("Установить выбранную")
        self.btn_install_selected_launcher_ver.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_install_selected_launcher_ver.setEnabled(False)
        self.btn_install_selected_launcher_ver.clicked.connect(self._on_install_selected_launcher_ver)

        ver_row.addWidget(self.launcher_channel_combo)
        ver_row.addWidget(self.launcher_version_combo, 1)
        ver_row.addWidget(self.btn_install_selected_launcher_ver)
        gsl.addLayout(ver_row)
        upd_page_l.addWidget(gh_self_card)

        upd_card = QFrame()
        upd_card.setObjectName("PanelCard")
        ul = QVBoxLayout(upd_card)
        ul.setContentsMargins(18, 14, 18, 16)
        ul.setSpacing(8)
        u_lbl = QLabel("Локальное офлайн-обновление (.exe) и быстрый откат")
        u_lbl.setObjectName("SectionTitle")
        ul.addWidget(u_lbl)
        u_hint = QLabel(
            "Обновление самого UnifiedToolLauncher.exe из локального файла с проверкой PE-версии и SHA-256. "
            "Предыдущий .exe сохраняется локально (data\\backups\\launcher_prev и .bak) для офлайн-отката."
        )
        u_hint.setObjectName("ToolMeta")
        u_hint.setWordWrap(True)
        ul.addWidget(u_hint)

        u_row = QHBoxLayout()
        u_row.setSpacing(8)
        self.btn_self_update = QPushButton("Обновить из файла (.exe)...")
        self.btn_self_update.clicked.connect(self._pick_self_update_exe)
        self.btn_self_rollback = QPushButton("Откатить из бэкапа")
        self.btn_self_rollback.clicked.connect(self._rollback_self_update)
        self.refresh_launcher_backup_state()
        u_row.addWidget(self.btn_self_update)
        u_row.addWidget(self.btn_self_rollback)
        u_row.addStretch(1)
        ul.addLayout(u_row)
        upd_page_l.addWidget(upd_card)

        gh_tools_card = QFrame()
        gh_tools_card.setObjectName("PanelCard")
        gtl = QVBoxLayout(gh_tools_card)
        gtl.setContentsMargins(18, 14, 18, 16)
        gtl.setSpacing(10)
        gt_lbl = QLabel("Статический каталог catalog.json и кэш")
        gt_lbl.setObjectName("SectionTitle")
        gtl.addWidget(gt_lbl)

        cat_url_row = QHBoxLayout()
        cat_url_row.addWidget(QLabel("URL манифеста:"))
        self.catalog_url_edit = QLineEdit(settings.catalog_url)
        self.catalog_url_edit.setPlaceholderText(DEFAULT_CATALOG_URL)
        self.catalog_url_edit.editingFinished.connect(self._on_system_changed)
        self.btn_reset_catalog_url = QPushButton("По умолчанию")
        self.btn_reset_catalog_url.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_catalog_url.clicked.connect(self._reset_catalog_url)
        cat_url_row.addWidget(self.catalog_url_edit, 1)
        cat_url_row.addWidget(self.btn_reset_catalog_url)
        gtl.addLayout(cat_url_row)

        gh_hint = QLabel(
            "Обновления лаунчера и утилит из вашего репозитория загружаются из статического catalog.json "
            "с проверкой SHA-256 — без токенов и без лимитов GitHub REST API."
        )
        gh_hint.setObjectName("ToolMeta")
        gh_hint.setWordWrap(True)
        gtl.addWidget(gh_hint)

        ttl_row = QHBoxLayout()
        ttl_row.addWidget(QLabel("TTL локального кэша (ETag / If-Modified-Since):"))
        self.catalog_ttl_spin = QSpinBox()
        self.catalog_ttl_spin.setMinimumWidth(128)
        self.catalog_ttl_spin.setRange(15, 30)
        self.catalog_ttl_spin.setSingleStep(5)
        self.catalog_ttl_spin.setSuffix(" мин")
        self.catalog_ttl_spin.setValue(max(15, min(30, int(settings.catalog_cache_ttl_min or 20))))
        self.catalog_ttl_spin.valueChanged.connect(self._on_system_changed)
        ttl_row.addWidget(self.catalog_ttl_spin)
        ttl_row.addStretch(1)
        gtl.addLayout(ttl_row)

        gh_int_row = QHBoxLayout()
        gh_int_row.addWidget(QLabel("Автопроверка обновлений:"))
        self.gh_interval_spin = QSpinBox()
        self.gh_interval_spin.setMinimumWidth(128)
        self.gh_interval_spin.setRange(0, 1440)
        self.gh_interval_spin.setSingleStep(10)
        self.gh_interval_spin.setSuffix(" мин")
        self.gh_interval_spin.setSpecialValueText("Выключена")
        self.gh_interval_spin.setValue(settings.github_check_interval_min)
        self.gh_interval_spin.valueChanged.connect(self._on_system_changed)
        gh_int_row.addWidget(self.gh_interval_spin)
        gh_int_row.addStretch(1)
        gtl.addLayout(gh_int_row)
        upd_page_l.addWidget(gh_tools_card)
        upd_page_l.addStretch(1)

        # ---- Section 5: Data & Safety ----
        ds_scroll, ds_page_l = _make_section_page()
        self._section_pages["data_safety"] = ds_scroll
        self.section_stack.addWidget(ds_scroll)

        safety_card = QFrame()
        safety_card.setObjectName("PanelCard")
        sfl = QVBoxLayout(safety_card)
        sfl.setContentsMargins(18, 14, 18, 16)
        sfl.setSpacing(10)
        sf_lbl = QLabel("Безопасность, бэкапы и диагностика")
        sf_lbl.setObjectName("SectionTitle")
        sfl.addWidget(sf_lbl)

        sf_grid = QGridLayout()
        sf_grid.setSpacing(10)
        self.btn_restore_point = QPushButton("Точка восстановления [UAC]")
        self.btn_restore_point.clicked.connect(self._create_restore_point)
        self.btn_export_data = QPushButton("Экспорт data\\ (.zip)")
        self.btn_export_data.clicked.connect(self._export_data)
        self.btn_import_data = QPushButton("Импорт data\\ (.zip)")
        self.btn_import_data.clicked.connect(self._import_data)
        self.btn_problem_report = QPushButton("Отчёт о проблеме (.zip)")
        self.btn_problem_report.setObjectName("AccentBtn")
        self.btn_problem_report.clicked.connect(self._make_problem_report)
        sf_grid.addWidget(self.btn_restore_point, 0, 0)
        sf_grid.addWidget(self.btn_export_data, 0, 1)
        sf_grid.addWidget(self.btn_import_data, 1, 0)
        sf_grid.addWidget(self.btn_problem_report, 1, 1)
        sf_grid.setColumnStretch(0, 1)
        sf_grid.setColumnStretch(1, 1)
        sfl.addLayout(sf_grid)
        ds_page_l.addWidget(safety_card)

        data_card = QFrame()
        data_card.setObjectName("PanelCard")
        dl = QVBoxLayout(data_card)
        dl.setContentsMargins(18, 14, 18, 16)
        dl.setSpacing(10)
        d_lbl = QLabel("Папка данных и портативный режим")
        d_lbl.setObjectName("SectionTitle")
        dl.addWidget(d_lbl)

        data_path_row = QHBoxLayout()
        data_lbl = QLabel(f"Папка данных: {get_data_dir()}")
        data_lbl.setObjectName("ToolMeta")
        data_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        data_lbl.setWordWrap(True)
        data_path_row.addWidget(data_lbl, 1)
        self.btn_open_data_dir = QPushButton("Открыть папку data\\")
        self.btn_open_data_dir.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_data_dir.clicked.connect(lambda _c=False: open_in_explorer(str(get_data_dir())))
        data_path_row.addWidget(self.btn_open_data_dir)
        dl.addLayout(data_path_row)

        data_hint = QLabel(
            "Портативный режим: все настройки, профили, темы, журналы и базы хранятся в папке data\\ рядом с .exe. "
            "Если файл повреждён, лаунчер восстанавливает резервную копию (.bak) или пересоздаёт значения по умолчанию."
        )
        data_hint.setObjectName("ToolMeta")
        data_hint.setWordWrap(True)
        dl.addWidget(data_hint)
        ds_page_l.addWidget(data_card)
        ds_page_l.addStretch(1)

        self.set_active_section("appearance")
        self._rebuild_presets()
        self._sync_controls()

    def set_theme(self, theme: ThemeConfig) -> None:
        self._current_theme = theme
        if self._scheduler_view is not None and hasattr(self._scheduler_view, "set_theme"):
            self._scheduler_view.set_theme(theme)

    def current_section(self) -> str:
        return self._current_section

    def set_active_section(self, key: str) -> None:
        if key not in self._section_pages:
            key = "appearance"
        self._current_section = key
        self.section_stack.setCurrentWidget(self._section_pages[key])
        for k, btn in self.section_buttons.items():
            btn.setProperty("active", k == key)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def retranslate(self) -> None:
        self.title_lbl.setText(tr("settings.title"))
        for sec_key, label_key in SETTINGS_SECTIONS:
            btn = self.section_buttons.get(sec_key)
            if btn is not None:
                btn.setText(tr(label_key))
        for sec_id, label_key in MANAGEMENT_SECTIONS:
            sw = self._section_switches.get(sec_id)
            if sw is not None:
                sw.setText(tr(label_key))
            desc = self._section_desc_labels.get(sec_id)
            if desc is not None:
                desc.setText(tr(f"sec_desc.{sec_id}"))
        self.btn_check_launcher_update.setText(f"↻ {tr('settings.check_launcher_update')}")

    def sync_disabled_sections(self, disabled: list[str] | set[str]) -> None:
        disabled_set = {str(k) for k in disabled if str(k) in TOGGLEABLE_SECTION_IDS}
        self._settings.disabled_sections = [k for k in TOGGLEABLE_SECTION_IDS if k in disabled_set]
        for sec_id, sw in self._section_switches.items():
            sw.set_checked_silent(sec_id not in disabled_set)

    def _on_section_switch_toggled(self, section_id: str, enabled: bool) -> None:
        cur = set(self._settings.disabled_sections)
        if enabled:
            cur.discard(section_id)
        elif section_id in TOGGLEABLE_SECTION_IDS:
            cur.add(section_id)
        ordered = [k for k in TOGGLEABLE_SECTION_IDS if k in cur]
        self._settings.disabled_sections = ordered
        self.disabled_sections_changed.emit(list(ordered))

    def _set_all_sections_enabled(self, enabled: bool) -> None:
        ordered = [] if enabled else list(TOGGLEABLE_SECTION_IDS)
        self.sync_disabled_sections(ordered)
        self.disabled_sections_changed.emit(list(ordered))

    def refresh_launcher_backup_state(self) -> None:
        info = get_launcher_backup_info()
        if info is not None:
            ver = str(info.get("version") or "").strip()
            self.btn_self_rollback.setText(f"Откатить офлайн (v{ver.lstrip('vV')})" if ver else "Откатить из бэкапа")
            self.btn_self_rollback.setEnabled(True)
        else:
            self.btn_self_rollback.setText("Откатить из бэкапа")
            self.btn_self_rollback.setEnabled(False)

    def _reset_catalog_url(self) -> None:
        self.catalog_url_edit.setText(DEFAULT_CATALOG_URL)
        self._on_system_changed()

    def _populate_launcher_version_combo(self) -> None:
        ch = str(self.launcher_channel_combo.currentData() or "stable")
        eligible = [
            r
            for r in self._launcher_catalog_releases
            if ch == "prerelease" or str(getattr(r, "channel", "stable")) != "prerelease"
        ]
        if not eligible:
            eligible = list(self._launcher_catalog_releases)
        self.launcher_version_combo.blockSignals(True)
        self.launcher_version_combo.clear()
        cur_norm = APP_VERSION.lstrip("vV").strip()
        for r in eligible:
            ver = str(getattr(r, "version", "") or "").strip()
            label = str(getattr(r, "display_label", "") or ver)
            if ver.lstrip("vV").strip() == cur_norm:
                label += " (текущая)"
            self.launcher_version_combo.addItem(label, r)
        self.launcher_version_combo.blockSignals(False)
        self._on_launcher_version_selected()

    def _on_launcher_version_selected(self) -> None:
        rel = self.launcher_version_combo.currentData()
        if rel is None:
            self.btn_install_selected_launcher_ver.setEnabled(False)
            return
        self.btn_install_selected_launcher_ver.setEnabled(bool(str(getattr(rel, "url", "") or "").strip()))
        ver = str(getattr(rel, "version", "") or "").strip()
        ch = str(getattr(rel, "channel", "stable") or "stable")
        dt = str(getattr(rel, "date", "") or "")[:10]
        sha = str(getattr(rel, "sha256", "") or "")
        notes = str(getattr(rel, "notes", "") or "").strip()
        meta_parts = [f"v{ver.lstrip('vV')}", ch]
        if dt:
            meta_parts.append(dt)
        if sha:
            meta_parts.append(f"SHA-256: {sha[:12]}…")
        text = " · ".join(meta_parts)
        if notes:
            snippet = "\n".join(notes.splitlines()[:5]).strip()
            if len(snippet) > 400:
                snippet = snippet[:397] + "…"
            text += f"\n{snippet}"
        self.launcher_upd_notes_lbl.setText(text)
        self.launcher_upd_notes_lbl.show()

    def _on_install_selected_launcher_ver(self) -> None:
        rel = self.launcher_version_combo.currentData()
        if rel is not None:
            self.install_selected_launcher_version_requested.emit(rel)

    def set_launcher_update_state(
        self,
        state: str,
        message: str,
        result: object = None,
        progress: int = -1,
    ) -> None:
        self.launcher_upd_status_lbl.setText(message)
        if result is not None:
            all_rels = list(getattr(result, "all_releases", None) or [])
            if all_rels:
                self._launcher_catalog_releases = all_rels
                self._populate_launcher_version_combo()
            is_stale = bool(getattr(result, "is_stale_cache", False))
            from_cache = bool(getattr(result, "from_cache", False))
            warning = str(getattr(result, "cache_warning", "") or "").strip()
            fetched_iso = str(getattr(result, "fetched_at_iso", "") or "").replace("T", " ")[:16]
            if is_stale and warning:
                self.launcher_cache_badge_lbl.setText(f"⚠ {warning}")
                self.launcher_cache_badge_lbl.show()
            elif from_cache and fetched_iso:
                self.launcher_cache_badge_lbl.setText(f"Источник: локальный кэш (обновлён {fetched_iso} UTC).")
                self.launcher_cache_badge_lbl.show()
            else:
                self.launcher_cache_badge_lbl.hide()
        elif state == "checking":
            self.launcher_cache_badge_lbl.hide()

        self.refresh_launcher_backup_state()

        if state == "checking":
            self.btn_check_launcher_update.setEnabled(False)
            self.btn_check_launcher_update.setText("⟳ Проверка…")
            self.btn_install_launcher_update.hide()
            self.launcher_upd_progress.hide()
        elif state == "downloading":
            self.btn_check_launcher_update.setEnabled(False)
            self.btn_install_launcher_update.setEnabled(False)
            self.btn_install_launcher_update.show()
            self.launcher_upd_progress.show()
            if progress >= 0:
                self.launcher_upd_progress.setValue(max(0, min(100, int(progress))))
        elif state == "available":
            self.btn_check_launcher_update.setEnabled(True)
            self.btn_check_launcher_update.setText(f"↻ {tr('settings.check_launcher_update')}")
            self.btn_install_launcher_update.setEnabled(True)
            self.btn_install_launcher_update.show()
            self.launcher_upd_progress.hide()
            rel = getattr(result, "release", None)
            body = str(getattr(rel, "body", "") or "").strip() if rel is not None else ""
            if body:
                snippet = "\n".join(body.splitlines()[:6]).strip()
                if len(snippet) > 420:
                    snippet = snippet[:417] + "…"
                self.launcher_upd_notes_lbl.setText(snippet)
                self.launcher_upd_notes_lbl.show()
            elif not self._launcher_catalog_releases:
                self.launcher_upd_notes_lbl.hide()
        elif state == "up_to_date":
            self.btn_check_launcher_update.setEnabled(True)
            self.btn_check_launcher_update.setText(f"↻ {tr('settings.check_launcher_update')}")
            self.btn_install_launcher_update.hide()
            self.launcher_upd_progress.hide()
            if not self._launcher_catalog_releases:
                self.launcher_upd_notes_lbl.hide()
        elif state == "error":
            self.btn_check_launcher_update.setEnabled(True)
            self.btn_check_launcher_update.setText(f"↻ {tr('settings.check_launcher_update')}")
            self.btn_install_launcher_update.setEnabled(True)
            self.launcher_upd_progress.hide()
        else:
            self.btn_check_launcher_update.setEnabled(True)
            self.btn_check_launcher_update.setText(f"↻ {tr('settings.check_launcher_update')}")
            self.btn_install_launcher_update.hide()
            self.launcher_upd_progress.hide()
            if not self._launcher_catalog_releases:
                self.launcher_upd_notes_lbl.hide()

    def _resolve_active_theme(self) -> ThemeConfig:
        base = self._engine.get_theme(self._settings.active_theme_id)
        if self._settings.custom_theme:
            return self._engine.apply_overrides(base, self._settings.custom_theme)
        return base

    def _rebuild_presets(self) -> None:
        while self.presets_flow.count():
            item = self.presets_flow.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        for theme in self._engine.list_themes():
            card = ThemePresetCard(theme, theme.id == self._settings.active_theme_id, self.presets_host)
            card.clicked.connect(self._select_preset)
            card.delete_requested.connect(self._delete_theme)
            card.show()
            self.presets_flow.addWidget(card)
        self.presets_flow.invalidate()
        self.presets_flow.activate()
        self.presets_host.adjustSize()
        self.presets_host.updateGeometry()

    def _sync_controls(self) -> None:
        t = self._current_theme
        for key, btn in self._color_buttons.items():
            hex_val = str(getattr(t, key))
            btn.setText(hex_val.upper())
            c = QColor(hex_val)
            txt = "#000000" if (0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()) > 150 else "#FFFFFF"
            btn.setStyleSheet(
                f"background-color: {hex_val}; color: {txt}; border: 1px solid rgba(128,128,128,0.5); border-radius: 6px; padding: 5px 10px; font-weight: 600;"
            )

        self.radius_slider.blockSignals(True)
        self.glow_slider.blockSignals(True)
        self.blur_slider.blockSignals(True)
        self.radius_slider.setValue(t.border_radius)
        self.radius_val.setText(f"{t.border_radius} px")
        self.glow_slider.setValue(int(round(t.glow_intensity * 100)))
        self.glow_val.setText(f"{int(round(t.glow_intensity * 100))}%")
        self.blur_slider.setValue(t.glow_blur_radius)
        self.blur_val.setText(f"{t.glow_blur_radius} px")
        self.radius_slider.blockSignals(False)
        self.glow_slider.blockSignals(False)
        self.blur_slider.blockSignals(False)
        active_base = self._engine.get_theme(self._settings.active_theme_id)
        self.delete_theme_btn.setEnabled(not active_base.is_builtin)
        for sw in self._all_switches:
            sw.set_theme_colors(t.accent, t.border_color, t.text_primary)
        self._update_preview_cards()

    def _on_glass_changed(self) -> None:
        enabled = self.chk_glass.isChecked()
        pct = self.glass_slider.value()
        self.glass_slider.setEnabled(enabled)
        self.glass_lbl.setEnabled(enabled)
        self.glass_val.setText(f"{pct}%")
        self._settings.glass_enabled = enabled
        self._settings.glass_opacity = round(pct / 100.0, 2)
        self._theme_timer.start()
        self._save_timer.start()

    def _update_preview_cards(self) -> None:
        t = self._current_theme
        r = t.border_radius
        base_blur = float(max(0, t.glow_blur_radius))
        enabled = t.glow_intensity > 0.001 and base_blur > 0.5

        self.preview_running_card.setStyleSheet(
            f"background-color: {t.bg_card}; border: 1.5px solid {t.status_running}; border-radius: {r}px;"
        )
        self.preview_running_dot.setStyleSheet(
            f"background-color: {t.status_running}; border-radius: 5px; border: none;"
        )
        rc = QColor(t.status_running) if enabled else QColor(0, 0, 0, 0)
        if enabled:
            rc.setAlpha(int(max(0, min(255, t.glow_intensity * 235))))
        self.preview_running_shadow.setColor(rc)
        self.preview_running_shadow.setBlurRadius(base_blur * 1.15 if enabled else 0.0)

        self.preview_hover_card.setStyleSheet(
            f"background-color: {t.bg_card_hover}; border: 1.5px solid {t.accent}; border-radius: {r}px;"
        )
        self.preview_hover_dot.setStyleSheet(
            f"background-color: {t.accent}; border-radius: 5px; border: none;"
        )
        hc = QColor(t.accent) if enabled else QColor(0, 0, 0, 0)
        if enabled:
            hc.setAlpha(int(max(0, min(255, t.glow_intensity * 225))))
        self.preview_hover_shadow.setColor(hc)
        self.preview_hover_shadow.setBlurRadius(base_blur * 1.15 if enabled else 0.0)

    def _flush_slider_timers(self) -> None:
        if self._theme_timer.isActive():
            self._theme_timer.stop()
            self.theme_updated.emit(self._current_theme)
        if self._save_timer.isActive():
            self._save_timer.stop()
            self.settings_changed.emit(self._settings)

    def _select_preset(self, theme_id: str) -> None:
        self._settings.active_theme_id = theme_id
        self._settings.custom_theme = {}
        self._current_theme = self._engine.get_theme(theme_id)
        self._rebuild_presets()
        self._sync_controls()
        self.settings_changed.emit(self._settings)
        self.theme_updated.emit(self._current_theme)

    def _pick_color(self, field_key: str) -> None:
        cur = QColor(getattr(self._current_theme, field_key))
        chosen = QColorDialog.getColor(cur, self, "Выберите цвет")
        if not chosen.isValid():
            return
        hex_str = chosen.name()
        setattr(self._current_theme, field_key, hex_str)
        self._settings.custom_theme[field_key] = hex_str
        self._sync_controls()
        self.settings_changed.emit(self._settings)
        self.theme_updated.emit(self._current_theme)

    def _on_slider_changed(self) -> None:
        r = self.radius_slider.value()
        g = round(self.glow_slider.value() / 100.0, 2)
        b = self.blur_slider.value()
        self.radius_val.setText(f"{r} px")
        self.glow_val.setText(f"{int(round(g * 100))}%")
        self.blur_val.setText(f"{b} px")

        self._current_theme.border_radius = r
        self._current_theme.glow_intensity = g
        self._current_theme.glow_blur_radius = b
        self._settings.custom_theme["border_radius"] = r
        self._settings.custom_theme["glow_intensity"] = g
        self._settings.custom_theme["glow_blur_radius"] = b
        self._update_preview_cards()
        self._theme_timer.start()
        self._save_timer.start()

    def _reset_overrides(self) -> None:
        self._settings.custom_theme = {}
        self._current_theme = self._engine.get_theme(self._settings.active_theme_id)
        self._sync_controls()
        self.settings_changed.emit(self._settings)
        self.theme_updated.emit(self._current_theme)

    def _save_as_preset(self) -> None:
        name, ok = QInputDialog.getText(self, "Сохранить тему", "Название нового пресета:", text="Моя тема")
        if not ok or not name.strip():
            return
        saved = ThemeConfig.from_dict(self._current_theme.to_dict())
        saved.id = new_id("custom")
        saved.name = name.strip()
        saved.is_builtin = False
        self._engine.save_custom_theme(saved)
        self._settings.active_theme_id = saved.id
        self._settings.custom_theme = {}
        self._current_theme = saved
        self._rebuild_presets()
        self._sync_controls()
        self.settings_changed.emit(self._settings)
        self.theme_updated.emit(self._current_theme)

    def _delete_active_theme(self) -> None:
        self._delete_theme(self._settings.active_theme_id)

    def _delete_theme(self, theme_id: str) -> None:
        theme = self._engine.get_theme(theme_id)
        if theme.id != theme_id or theme.is_builtin:
            return
        ans = QMessageBox.question(
            self,
            "Удалить тему",
            f"Удалить пользовательскую тему «{theme.name}»?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if not self._engine.delete_custom_theme(theme_id):
            return
        if self._settings.active_theme_id == theme_id:
            self._settings.active_theme_id = "soft_dark"
            self._settings.custom_theme = {}
            self._current_theme = self._engine.get_theme("soft_dark")
            self.settings_changed.emit(self._settings)
            self.theme_updated.emit(self._current_theme)
        self._rebuild_presets()
        self._sync_controls()

    def _export_theme(self) -> None:
        default_name = f"{self._current_theme.id}.json"
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт темы", default_name, "JSON (*.json)")
        if not path:
            return
        try:
            self._engine.export_theme(self._current_theme, path)
            QMessageBox.information(self, "Экспорт", f"Тема сохранена в:\n{path}")
        except Exception as exc:
            QMessageBox.warning(self, "Ошибка экспорта", str(exc))

    def _import_theme(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Импорт темы", "", "JSON (*.json)")
        if not path:
            return
        try:
            theme = self._engine.import_theme(path)
            self._settings.active_theme_id = theme.id
            self._settings.custom_theme = {}
            self._current_theme = theme
            self._rebuild_presets()
            self._sync_controls()
            self.settings_changed.emit(self._settings)
            self.theme_updated.emit(self._current_theme)
        except Exception as exc:
            QMessageBox.warning(self, "Ошибка импорта", str(exc))

    def _on_system_changed(self) -> None:
        self._settings.start_maximized = self.chk_start_maximized.isChecked()
        self._settings.minimize_to_tray_on_close = self.chk_close_tray.isChecked()
        self._settings.start_minimized_to_tray = self.chk_start_tray.isChecked()
        self._settings.poll_interval_ms = self.poll_spin.value()
        self._settings.catalog_url = self.catalog_url_edit.text().strip() or DEFAULT_CATALOG_URL
        self._settings.catalog_cache_ttl_min = self.catalog_ttl_spin.value()
        self._settings.github_check_interval_min = self.gh_interval_spin.value()
        self._settings.log_level = str(self.log_level_combo.currentData() or "INFO")
        self._settings.notify_on_complete = self.chk_notify_complete.isChecked()
        self._settings.notify_on_net_drop = self.chk_notify_net.isChecked()
        self._settings.notify_low_disk_gb = self.low_disk_spin.value()
        self._settings.check_launcher_updates_on_start = self.chk_launcher_update_on_start.isChecked()
        set_log_level(self._settings.log_level)
        self.settings_changed.emit(self._settings)

    def _on_language_changed(self) -> None:
        lang = str(self.lang_combo.currentData() or "ru")
        self._settings.language = lang
        set_language(lang)
        self.settings_changed.emit(self._settings)
        self.language_changed.emit(lang)

    def _on_hotkey_changed(self) -> None:
        enabled = self.chk_hotkey.isChecked()
        spec = str(self.hk_combo.currentData() or "Ctrl+Alt+Space")
        self.hk_combo.setEnabled(enabled)
        self._settings.hotkey_enabled = enabled
        self._settings.global_hotkey = spec
        self.settings_changed.emit(self._settings)
        self.hotkey_changed.emit(enabled, spec)

    def _on_bg_result(self, kind: str, ok: bool, msg: str) -> None:
        if kind == "restore_point":
            self.btn_restore_point.setEnabled(True)
        elif kind == "report":
            self.btn_problem_report.setEnabled(True)
        elif kind == "export":
            self.btn_export_data.setEnabled(True)
        elif kind == "import":
            self.btn_import_data.setEnabled(True)
        if ok:
            QMessageBox.information(self, "Готово", msg)
            if kind == "report":
                parts = msg.splitlines()
                if len(parts) >= 2:
                    open_in_explorer(parts[-1].strip())
            elif kind == "export":
                parts = msg.splitlines()
                if len(parts) >= 2:
                    open_in_explorer(parts[-1].strip())
            elif kind == "import":
                self.data_imported.emit()
        else:
            QMessageBox.warning(self, "Ошибка", msg)

    def _create_restore_point(self) -> None:
        import threading

        ans = QMessageBox.question(
            self,
            "Точка восстановления Windows",
            "Создать точку восстановления системы перед изменениями?\nБудет запрошено подтверждение UAC.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.btn_restore_point.setEnabled(False)

        def _worker() -> None:
            ok, msg = create_system_restore_point()
            self._bg_result.emit("restore_point", ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _export_data(self) -> None:
        import threading

        path, _ = QFileDialog.getSaveFileName(self, "Экспорт data\\", "utl_backup.zip", "ZIP (*.zip)")
        if not path:
            return
        self.btn_export_data.setEnabled(False)
        dest = Path(path)

        def _worker() -> None:
            ok, msg, _ = export_data_zip(dest)
            self._bg_result.emit("export", ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _import_data(self) -> None:
        import threading

        path, _ = QFileDialog.getOpenFileName(self, "Импорт data\\", "", "ZIP (*.zip)")
        if not path:
            return
        ans = QMessageBox.question(
            self,
            "Импорт резервной копии",
            "Текущие настройки, инструменты, профили и темы будут заменены содержимым архива.\n"
            "Перед заменой будет создан автоматический бэкап в data\\backups\\.\n\nПродолжить?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.btn_import_data.setEnabled(False)
        src = Path(path)

        def _worker() -> None:
            ok, msg = import_data_zip(src)
            self._bg_result.emit("import", ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _make_problem_report(self) -> None:
        import threading

        self.btn_problem_report.setEnabled(False)

        def _worker() -> None:
            try:
                zp = build_problem_report_zip()
                self._bg_result.emit("report", True, f"Отчёт сохранён:\n{zp}")
            except Exception as exc:
                self._bg_result.emit("report", False, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _pick_self_update_exe(self) -> None:
        import threading

        path, _ = QFileDialog.getOpenFileName(self, "Выберите новый UnifiedToolLauncher.exe", "", "Исполняемые файлы (*.exe)")
        if not path:
            return
        self.btn_self_update.setEnabled(False)

        def _worker() -> None:
            info = inspect_update_binary(path)
            self._update_inspected.emit(info)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_inspected(self, info: object) -> None:
        self.btn_self_update.setEnabled(True)
        if info is None or not getattr(info, "pe_valid", False):
            QMessageBox.warning(self, "Проверка файла", getattr(info, "error", "Некорректный файл."))
            return
        size_mb = info.size_bytes / (1024 * 1024)
        ver = info.file_version or "не указана"
        ans = QMessageBox.question(
            self,
            "Подтверждение обновления",
            f"Файл: {info.path.name} ({size_mb:.1f} МБ)\n"
            f"Текущая версия: {APP_VERSION}\n"
            f"Версия в файле: {ver}\n"
            f"SHA-256: {info.sha256}\n\n"
            "Заменить текущий .exe? Старая версия сохранится как .exe.bak.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        ok, msg = launch_offline_self_update(info.path, is_rollback=False)
        if ok:
            QMessageBox.information(self, "Обновление", msg)
            self.quit_for_update_requested.emit()
        else:
            QMessageBox.warning(self, "Обновление", msg)

    def _rollback_self_update(self) -> None:
        bak = get_current_exe_backup_path()
        if bak is None:
            QMessageBox.information(self, "Откат", "Резервная копия .exe.bak не найдена.")
            return
        ans = QMessageBox.question(
            self,
            "Откат версии",
            f"Восстановить предыдущую версию из:\n{bak}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        ok, msg = launch_offline_self_update(bak, is_rollback=True)
        if ok:
            QMessageBox.information(self, "Откат", msg)
            self.quit_for_update_requested.emit()
        else:
            QMessageBox.warning(self, "Откат", msg)

    def _on_autostart_win_toggled(self, checked: bool) -> None:
        ok, msg = set_windows_autostart(checked)
        if not ok:
            self.chk_autostart_win.blockSignals(True)
            self.chk_autostart_win.setChecked(not checked)
            self.chk_autostart_win.blockSignals(False)
            QMessageBox.warning(self, "Автозапуск Windows", msg)
            return
        self._settings.autostart_windows = checked
        self.settings_changed.emit(self._settings)
