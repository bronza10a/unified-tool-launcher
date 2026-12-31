"""Main application window wiring sidebar, lazy views, GitHub updater, Command Palette, hotkey, scheduler, and tray."""

from __future__ import annotations

import threading
import time
import webbrowser
from pathlib import Path
from typing import Callable

from PyQt6.QtCore import QEvent, QMetaObject, QThreadPool, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QCloseEvent, QColor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from src.action_journal import get_action_journal
from src.hotkey_manager import GlobalHotkeyManager
from src.i18n import set_language, tr
from src.logger import get_logger
from src.models import (
    TOGGLEABLE_SECTION_IDS,
    AppSettings,
    CategoryItem,
    ProfileItem,
    ThemeConfig,
    ToolItem,
    ToolStatus,
    default_categories,
)
from src.notifications import NotificationManager
from src.paths import (
    copy_user_data,
    create_portable_data_dir,
    get_data_dir_info,
    get_resource_path,
    is_frozen,
    set_custom_data_dir,
)
from src.catalog_client import CatalogClient, CatalogLauncherRelease
from src.process_manager import ProcessManager
from src.scheduler import TaskScheduler
from src.self_updater import (
    LAUNCHER_GITHUB_REPO_URL,
    LauncherUpdateCheckResult,
    check_launcher_catalog_update,
    download_launcher_catalog_release,
    is_installer_path,
    launch_installer_self_update,
    launch_offline_self_update,
)
from src.version import APP_VERSION
from src.storage import (
    load_profiles,
    load_settings,
    load_tools,
    save_profiles,
    save_settings,
    save_tools,
)
from src.theme_engine import ThemeEngine, _is_light, generate_qss
from src.ui.card_popover import CardDropdownPopover
from src.ui.flow_layout import FlowLayout
from src.ui.frameless_window import FramelessBaseWindow
from src.ui.sidebar import Sidebar
from src.ui.tool_card import AddToolCard, CATEGORY_LABELS, ToolCard, ToolListRow
from src.ui.tray_manager import TrayManager
from src.ui.widgets import StyledMenu
from src.win_utils import (
    allow_activate_message,
    is_admin,
    open_in_explorer,
    relaunch_as_admin,
    set_window_taskbar_icon,
)

_log = get_logger("main_window")

PAGE_TITLES = {
    "all": ("Все инструменты", "Клик по карточке — быстрый запуск/остановка, стрелка v — действия"),
    "dpi": ("DPI / Сеть", "Утилиты обхода блокировок, прокси и сетевые скрипты"),
    "apps": ("Приложения", "Десктопные программы и мессенджеры"),
    "games": ("Игры", "Игровые лаунчеры и клиенты"),
    "other": ("Прочее", "Остальные скрипты и утилиты"),
}


def build_fallback_app_icon(accent_hex: str = "#6C8CFF") -> QIcon:
    ico_path = get_resource_path("assets/app.ico")
    if ico_path.exists():
        ic = QIcon(str(ico_path))
        if not ic.isNull() and not ic.pixmap(32, 32).isNull():
            return ic
    ic = QIcon()
    for sz in (16, 32, 48, 64):
        pix = QPixmap(sz, sz)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = sz / 64.0
        p.setBrush(QColor(accent_hex))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(
            int(round(4 * scale)),
            int(round(4 * scale)),
            int(round(56 * scale)),
            int(round(56 * scale)),
            16 * scale,
            16 * scale,
        )
        p.setBrush(QColor("#FFFFFF"))
        for rx, ry in ((18, 18), (34, 18), (18, 34), (34, 34)):
            p.drawRoundedRect(
                int(round(rx * scale)),
                int(round(ry * scale)),
                int(round(12 * scale)),
                int(round(12 * scale)),
                4 * scale,
                4 * scale,
            )
        p.end()
        ic.addPixmap(pix)
    return ic


class MainWindow(FramelessBaseWindow):
    github_check_done = pyqtSignal(list)
    github_single_check_done = pyqtSignal(str, bool, str, object, str)
    github_update_done = pyqtSignal(str, bool, str)
    github_update_progress = pyqtSignal(str, int, str)
    launcher_update_check_done = pyqtSignal(object, bool)
    launcher_update_download_progress = pyqtSignal(int, str)
    launcher_update_download_done = pyqtSignal(bool, object, object, str)
    _uncaught_error_sig = pyqtSignal(str, str)

    def __init__(
        self,
        *,
        initial_settings: AppSettings | None = None,
        startup_t0: float | None = None,
    ) -> None:
        super().__init__(title="Unified Tool Launcher")
        self._startup_t0 = startup_t0 or time.perf_counter()
        self.resize(1220, 780)
        self._force_quit = False

        # Load state & core services
        self.settings: AppSettings = initial_settings if initial_settings is not None else load_settings()
        set_language(self.settings.language)
        self.tools: list[ToolItem] = load_tools()
        self.profiles: list[ProfileItem] = load_profiles()
        self.theme_engine = ThemeEngine()
        self.active_theme: ThemeConfig = self._compute_active_theme()

        self.app_icon = build_fallback_app_icon(self.active_theme.accent)
        self.setWindowIcon(self.app_icon)
        app = QApplication.instance()
        if app is not None:
            app.setWindowIcon(self.app_icon)
        self.title_bar.set_icon_pixmap(self.app_icon.pixmap(20, 20))
        self._win_icon_applied = False

        self.process_manager = ProcessManager(poll_interval_ms=self.settings.poll_interval_ms, parent=self)
        self.process_manager.set_tools(self.tools)
        self.process_manager.status_changed.connect(self._on_status_changed)
        self.process_manager.log_emitted.connect(self._on_log_emitted)
        self.process_manager.profile_finished.connect(self._on_profile_finished)

        self._uncaught_error_sig.connect(self._show_nonfatal_error)
        self.journal = get_action_journal()
        self._register_undo_handlers()

        # Debounced settings save
        self._settings_save_timer = QTimer(self)
        self._settings_save_timer.setSingleShot(True)
        self._settings_save_timer.setInterval(400)
        self._settings_save_timer.timeout.connect(lambda: save_settings(self.settings))

        # Scheduler (non-overlapping periodic jobs)
        self.scheduler = TaskScheduler(parent=self)
        self._register_scheduler_jobs()
        self.scheduler.job_finished.connect(self._on_scheduler_job_done)

        self._cards: dict[str, ToolCard | ToolListRow] = {}
        self._add_card: AddToolCard | None = None
        self._gh_card_states: dict[str, tuple[str, str]] = {}
        self._last_qss: str = ""
        self._current_category = "all"
        self._search_text = ""
        self._view_mode = "grid"
        self._only_active = False
        self._last_cpu_pct: float | None = None
        self._last_ram_pct: float | None = None

        # Lazy view registry (P3: fast startup, heavy views created on first open)
        self._views: dict[str, QWidget] = {}
        self._view_factories: dict[str, Callable[[], QWidget]] = {
            "profiles": self._create_profiles_view,
            "disks": self._create_disks_hub_view,
            "net_diag": self._create_net_diag_view,
            "system_hub": self._create_system_hub_view,
            "journal": self._create_journal_view,
            "settings": self._create_settings_view,
        }

        # Layout inside body_widget
        body_layout = QHBoxLayout(self.body_widget)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        self.sidebar = Sidebar(
            self.settings.categories,
            self.body_widget,
            disabled_sections=self.settings.disabled_sections,
            sidebar_cat_height=self.settings.sidebar_cat_height,
        )
        self.sidebar.nav_changed.connect(self._on_nav_changed)
        self.sidebar.add_category_requested.connect(self._add_category)
        self.sidebar.manage_categories_requested.connect(self._manage_categories)
        self.sidebar.edit_category_requested.connect(self._edit_category)
        self.sidebar.delete_category_requested.connect(self._delete_category)
        self.sidebar.move_category_requested.connect(self._move_category)
        self.sidebar.section_toggled.connect(self._on_sidebar_section_toggled)
        self.sidebar.all_sections_toggled.connect(self._on_sidebar_all_sections_toggled)
        self.sidebar.manage_sections_requested.connect(lambda: self.open_settings_section("sections"))
        self.sidebar.stop_all_requested.connect(self._stop_all)
        self.sidebar.cat_height_changed.connect(self._on_sidebar_cat_height_changed)
        body_layout.addWidget(self.sidebar)

        self.stack = QStackedWidget(self.body_widget)
        self.stack.setObjectName("ContentArea")
        self.stack.setMinimumSize(0, 0)
        self.stack.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        body_layout.addWidget(self.stack, 1)

        # Page 0: Tools Grid (always created immediately for instant startup)
        self.grid_page = QWidget()
        self.grid_page.setObjectName("ContentArea")
        gp_layout = QVBoxLayout(self.grid_page)
        gp_layout.setContentsMargins(24, 20, 24, 16)
        gp_layout.setSpacing(12)

        header_row = QHBoxLayout()
        h_col = QVBoxLayout()
        h_col.setSpacing(2)
        self.page_title = QLabel(tr("page.all.title"))
        self.page_title.setObjectName("PageTitle")
        self.page_subtitle = QLabel(tr("page.all.subtitle"))
        self.page_subtitle.setObjectName("PageSubtitle")
        h_col.addWidget(self.page_title)
        h_col.addWidget(self.page_subtitle)
        header_row.addLayout(h_col, 1)

        self.launcher_update_btn = QPushButton("Обновление")
        self.launcher_update_btn.setObjectName("HeaderGhostBtn")
        self.launcher_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.launcher_update_btn.setToolTip(
            "Проверить обновление самого лаунчера на GitHub (bronza10a/unified-tool-launcher)"
        )
        self.launcher_update_btn.clicked.connect(self._on_header_launcher_update_clicked)
        header_row.addWidget(self.launcher_update_btn)

        self.gh_check_all_btn = QPushButton("Проверить")
        self.gh_check_all_btn.setObjectName("HeaderGhostBtn")
        self.gh_check_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.gh_check_all_btn.setToolTip("Проверить обновления утилит из catalog.json")
        self.gh_check_all_btn.clicked.connect(lambda: self._run_github_update_check(manual=True))
        self.gh_check_all_btn.setVisible(any(t.is_online_managed for t in self.tools))
        header_row.addWidget(self.gh_check_all_btn)

        self.data_dir_btn = QPushButton("data\\")
        self.data_dir_btn.setObjectName("HeaderGhostBtn")
        self.data_dir_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.data_dir_btn.setToolTip("Проверить, создать или выбрать вручную папку данных data\\")
        self.data_dir_btn.clicked.connect(self._open_data_dir_dialog)
        header_row.addWidget(self.data_dir_btn)

        self.admin_btn = QPushButton("Админ" if is_admin() else "От админа")
        self.admin_btn.setObjectName("HeaderGhostBtn")
        self.admin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        if is_admin():
            self.admin_btn.setEnabled(False)
            self.admin_btn.setToolTip("Лаунчер уже запущен с правами администратора")
        else:
            self.admin_btn.setToolTip("Перезапустить лаунчер от имени администратора (UAC)")
            self.admin_btn.clicked.connect(self._relaunch_as_admin)
        header_row.addWidget(self.admin_btn)

        self.palette_btn = QPushButton("⌘K")
        self.palette_btn.setObjectName("HeaderGhostBtn")
        self.palette_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.palette_btn.setToolTip("Быстрый поиск команд, инструментов и файлов (Ctrl+K)")
        self.palette_btn.clicked.connect(self.open_command_palette)
        header_row.addWidget(self.palette_btn)
        gp_layout.addLayout(header_row)

        # Compact banner shown on home page if portable data\ folder is missing next to launcher
        self.data_banner = QFrame(self.grid_page)
        self.data_banner.setObjectName("PanelCard")
        db_l = QHBoxLayout(self.data_banner)
        db_l.setContentsMargins(14, 10, 14, 10)
        db_l.setSpacing(8)
        self.data_banner_lbl = QLabel()
        self.data_banner_lbl.setWordWrap(True)
        db_l.addWidget(self.data_banner_lbl, 1)

        self.btn_banner_create_data = QPushButton("Создать data\\ рядом")
        self.btn_banner_create_data.setObjectName("AccentBtn")
        self.btn_banner_create_data.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_banner_create_data.clicked.connect(self._quick_create_portable_data)
        db_l.addWidget(self.btn_banner_create_data)

        self.btn_banner_pick_data = QPushButton("Указать папку...")
        self.btn_banner_pick_data.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_banner_pick_data.clicked.connect(self._quick_pick_custom_data)
        db_l.addWidget(self.btn_banner_pick_data)

        self.btn_banner_diff = QPushButton("В чём разница?")
        self.btn_banner_diff.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_banner_diff.clicked.connect(self._open_data_dir_dialog)
        db_l.addWidget(self.btn_banner_diff)

        self.btn_banner_close = QPushButton("✕")
        self.btn_banner_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_banner_close.setToolTip("Скрыть уведомление")
        self.btn_banner_close.setFixedWidth(30)
        self.btn_banner_close.clicked.connect(self._dismiss_data_banner)
        db_l.addWidget(self.btn_banner_close)

        self._data_banner_dismissed = False
        self._refresh_data_dir_ui()
        gp_layout.addWidget(self.data_banner)

        # Compact banner shown when a newer launcher version is found on GitHub
        self.launcher_update_banner = QFrame(self.grid_page)
        self.launcher_update_banner.setObjectName("PanelCard")
        ub_l = QHBoxLayout(self.launcher_update_banner)
        ub_l.setContentsMargins(14, 10, 14, 10)
        ub_l.setSpacing(8)
        self.launcher_update_banner_lbl = QLabel()
        self.launcher_update_banner_lbl.setWordWrap(True)
        ub_l.addWidget(self.launcher_update_banner_lbl, 1)

        self.btn_banner_update_now = QPushButton("Обновить сейчас")
        self.btn_banner_update_now.setObjectName("AccentBtn")
        self.btn_banner_update_now.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_banner_update_now.clicked.connect(self._install_found_launcher_update)
        ub_l.addWidget(self.btn_banner_update_now)

        self.btn_banner_update_details = QPushButton("Подробнее")
        self.btn_banner_update_details.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_banner_update_details.clicked.connect(lambda: self.open_settings_section("updates"))
        ub_l.addWidget(self.btn_banner_update_details)

        self.btn_banner_update_close = QPushButton("✕")
        self.btn_banner_update_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_banner_update_close.setToolTip("Скрыть уведомление")
        self.btn_banner_update_close.setFixedWidth(30)
        self.btn_banner_update_close.clicked.connect(self._dismiss_launcher_update_banner)
        ub_l.addWidget(self.btn_banner_update_close)

        self._launcher_update_banner_dismissed = False
        self.launcher_update_banner.hide()
        gp_layout.addWidget(self.launcher_update_banner)

        self.cards_scroll = QScrollArea(self.grid_page)
        self.cards_scroll.setWidgetResizable(True)
        self.cards_scroll.viewport().setAutoFillBackground(False)
        self.cards_scroll.viewport().setStyleSheet("background: transparent;")
        self.cards_scroll.verticalScrollBar().valueChanged.connect(lambda: self.popover.close_popover())

        # Compact filter & view switcher toolbar
        toolbar_row = QHBoxLayout()
        toolbar_row.setContentsMargins(0, 0, 0, 0)
        toolbar_row.setSpacing(8)

        self.only_active_btn = QPushButton("● Только активные")
        self.only_active_btn.setObjectName("FilterPillBtn")
        self.only_active_btn.setCheckable(True)
        self.only_active_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.only_active_btn.toggled.connect(self._on_only_active_toggled)
        toolbar_row.addWidget(self.only_active_btn)

        self.tools_count_lbl = QLabel("")
        self.tools_count_lbl.setObjectName("PageSubtitle")
        toolbar_row.addWidget(self.tools_count_lbl)

        toolbar_row.addStretch(1)

        seg_frame = QFrame(self.grid_page)
        seg_frame.setObjectName("SegmentedControl")
        seg_l = QHBoxLayout(seg_frame)
        seg_l.setContentsMargins(3, 3, 3, 3)
        seg_l.setSpacing(2)

        self.view_grid_btn = QPushButton("Плитки")
        self.view_grid_btn.setObjectName("SegmentedBtn")
        self.view_grid_btn.setProperty("active", True)
        self.view_grid_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.view_grid_btn.clicked.connect(lambda: self._set_view_mode("grid"))
        seg_l.addWidget(self.view_grid_btn)

        self.view_list_btn = QPushButton("Список")
        self.view_list_btn.setObjectName("SegmentedBtn")
        self.view_list_btn.setProperty("active", False)
        self.view_list_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.view_list_btn.clicked.connect(lambda: self._set_view_mode("list"))
        seg_l.addWidget(self.view_list_btn)

        toolbar_row.addWidget(seg_frame)

        self.header_add_btn = QPushButton("+ Добавить")
        self.header_add_btn.setObjectName("AccentBtn")
        self.header_add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.header_add_btn.clicked.connect(self._show_add_menu)
        toolbar_row.addWidget(self.header_add_btn)

        gp_layout.addLayout(toolbar_row)

        # Scroll content holds stacked grid / list / empty pages
        self.cards_mode_stack = QStackedWidget()
        self.cards_mode_stack.setObjectName("CardsScrollContent")
        self.cards_mode_stack.setStyleSheet("background: transparent;")

        self.cards_container = QWidget()
        self.cards_container.setObjectName("CardsScrollContent")
        self.cards_flow = FlowLayout(self.cards_container, margin=12, h_spacing=18, v_spacing=18)
        self.cards_mode_stack.addWidget(self.cards_container)

        self.list_container = QWidget()
        self.list_container.setObjectName("CardsScrollContent")
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(6, 6, 6, 12)
        self.list_layout.setSpacing(8)
        self.cards_mode_stack.addWidget(self.list_container)

        self.empty_container = QWidget()
        self.empty_container.setObjectName("CardsScrollContent")
        empty_outer = QVBoxLayout(self.empty_container)
        empty_outer.setContentsMargins(12, 24, 12, 24)
        empty_card = QFrame(self.empty_container)
        empty_card.setObjectName("EmptyStateCard")
        ec_layout = QVBoxLayout(empty_card)
        ec_layout.setContentsMargins(32, 40, 32, 40)
        ec_layout.setSpacing(10)
        ec_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.empty_title_lbl = QLabel("Ничего не найдено")
        self.empty_title_lbl.setObjectName("SectionTitle")
        self.empty_title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ec_layout.addWidget(self.empty_title_lbl)

        self.empty_sub_lbl = QLabel("Добавьте инструмент или сбросьте фильтры поиска.")
        self.empty_sub_lbl.setObjectName("PageSubtitle")
        self.empty_sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_sub_lbl.setWordWrap(True)
        ec_layout.addWidget(self.empty_sub_lbl)

        ec_btns = QHBoxLayout()
        ec_btns.setSpacing(8)
        ec_btns.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_add_btn = QPushButton("+ Добавить инструмент")
        self.empty_add_btn.setObjectName("AccentBtn")
        self.empty_add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_add_btn.clicked.connect(self._show_add_menu)
        ec_btns.addWidget(self.empty_add_btn)

        self.empty_reset_btn = QPushButton("Сбросить фильтры")
        self.empty_reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.empty_reset_btn.clicked.connect(self._reset_tool_filters)
        ec_btns.addWidget(self.empty_reset_btn)
        ec_layout.addLayout(ec_btns)

        empty_outer.addWidget(empty_card)
        empty_outer.addStretch(1)
        self.cards_mode_stack.addWidget(self.empty_container)

        self.cards_scroll.setWidget(self.cards_mode_stack)
        gp_layout.addWidget(self.cards_scroll, 1)
        self.stack.addWidget(self.grid_page)

        # Lightweight title-bar telemetry timer
        self._telemetry_timer = QTimer(self)
        self._telemetry_timer.setInterval(3000)
        self._telemetry_timer.timeout.connect(self._refresh_telemetry)

        # Overlay popover for card actions
        self.popover = CardDropdownPopover(self.container)
        self.popover.start_stop_clicked.connect(self._toggle_tool)
        self.popover.restart_clicked.connect(self._restart_tool)
        self.popover.open_location_clicked.connect(self._open_location)
        self.popover.open_processes_clicked.connect(self._open_tool_processes)
        self.popover.script_selected.connect(self._change_tool_script)
        self.popover.manage_scripts_clicked.connect(self._manage_tool_scripts)
        self.popover.open_logs_clicked.connect(self._open_tool_logs)
        self.popover.launch_console_clicked.connect(self._launch_tool_console)
        self.popover.autostart_toggled.connect(self._set_tool_autostart)
        self.popover.stop_mode_changed.connect(self._set_tool_stop_mode)
        self.popover.edit_clicked.connect(self._edit_tool)
        self.popover.delete_clicked.connect(self._delete_tool)
        self.popover.update_now_clicked.connect(self._update_github_tool)
        self.popover.check_update_clicked.connect(self._check_single_github_tool)
        self.popover.switch_version_clicked.connect(self._switch_github_version)
        self.popover.rollback_clicked.connect(self._rollback_github_tool)
        self.popover.auto_update_toggled.connect(self._set_tool_auto_update)
        self.popover.closed.connect(self._on_popover_closed)

        # Shortcuts & search
        self.title_bar.search_input.textChanged.connect(self._on_search_changed)
        self._palette_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self._palette_shortcut.activated.connect(self.open_command_palette)

        # Tray & Notifications
        self.tray_manager = TrayManager(self.app_icon, self)
        self.tray_manager.set_disabled_sections(self.settings.disabled_sections)
        self.tray_manager.set_profiles(self.profiles)
        self.tray_manager.show_requested.connect(self._restore_from_tray)
        self.tray_manager.command_palette_requested.connect(self._summon_palette_from_tray)
        self.tray_manager.navigate_requested.connect(self._navigate_from_tray)
        self.tray_manager.run_profile_requested.connect(self._on_run_profile)
        self.tray_manager.stop_all_requested.connect(self._stop_all)
        self.tray_manager.stop_all_and_exit_requested.connect(self._stop_all_and_exit)
        self.tray_manager.exit_requested.connect(self._quit_app)
        self.tray_manager.check_updates_requested.connect(lambda: self.check_launcher_update(manual=True))
        self.tray_manager.show()

        self.notifications = NotificationManager(self.tray_manager.notify, lambda: self.settings)

        # Global hotkey & single-instance activation filter (Feature B / P9)
        self.hotkey_manager = GlobalHotkeyManager(self)
        self.hotkey_manager.install(app)
        self.hotkey_manager.triggered.connect(self._toggle_window_hotkey)
        self.hotkey_manager.activate_requested.connect(self.restore_and_activate)

        # Apply initial theme & populate cards
        self.apply_theme(self.active_theme)
        self._rebuild_cards()

        # Background GitHub update checker (kept per user request; non-blocking)
        self._gh_check_running = False
        self.github_check_done.connect(self._on_github_check_done)
        self.github_single_check_done.connect(self._on_github_single_check_done)
        self.github_update_done.connect(self._on_github_update_done)
        self.github_update_progress.connect(self._on_github_update_progress)
        self._gh_timer = QTimer(self)
        self._gh_timer.timeout.connect(self._run_github_update_check)

        # Launcher self-updater from GitHub Releases
        self._launcher_check_running = False
        self._launcher_download_running = False
        self._launcher_release_etag = ""
        self._launcher_latest_result: LauncherUpdateCheckResult | None = None
        self.launcher_update_check_done.connect(self._on_launcher_update_check_done)
        self.launcher_update_download_progress.connect(self._on_launcher_update_download_progress)
        self.launcher_update_download_done.connect(self._on_launcher_update_download_done)
        self._launcher_startup_timer = QTimer(self)
        self._launcher_startup_timer.setSingleShot(True)
        self._launcher_startup_timer.setInterval(3500)
        self._launcher_startup_timer.timeout.connect(lambda: self.check_launcher_update(manual=False))

        # Defer background threads & tray show slightly so first paint happens immediately (< 1.5 s)
        QTimer.singleShot(30, self._start_background_services)

    def _start_background_services(self) -> None:
        if self._force_quit:
            return
        if self.settings.hotkey_enabled:
            self.hotkey_manager.register(self.settings.global_hotkey)
        self.process_manager.start_monitoring()
        self._refresh_telemetry()
        self._telemetry_timer.start()
        self.scheduler.start()
        self._configure_github_timer()
        if self.settings.check_launcher_updates_on_start:
            self._launcher_startup_timer.start(3500)
        if self.settings.github_check_interval_min > 0 and any(t.source_type == "github_releases" for t in self.tools):
            QTimer.singleShot(8000, self._run_github_update_check)
        for tool in self.tools:
            if tool.auto_start_with_launcher:
                self.process_manager.start_tool(tool)

    # ---- Lazy view factories (P3) ----
    def _create_profiles_view(self) -> QWidget:
        from src.ui.profiles_view import ProfilesView

        v = ProfilesView(self.stack)
        v.profiles_changed.connect(self._on_profiles_changed)
        v.run_profile_requested.connect(self._on_run_profile)
        v.set_data(self.profiles, self.tools)
        return v

    def _create_settings_view(self) -> QWidget:
        from src.ui.settings_view import SettingsView

        v = SettingsView(self.theme_engine, self.settings, self.stack, scheduler=self.scheduler)
        v.theme_updated.connect(self.apply_theme)
        v.settings_changed.connect(self._on_settings_changed)
        v.language_changed.connect(self._on_language_changed)
        v.hotkey_changed.connect(self._on_hotkey_changed)
        v.data_imported.connect(self._on_data_imported)
        v.quit_for_update_requested.connect(self._quit_app)
        v.disabled_sections_changed.connect(self._apply_disabled_sections)
        v.check_launcher_update_requested.connect(lambda: self.check_launcher_update(manual=True))
        v.install_launcher_update_requested.connect(self._install_found_launcher_update)
        v.install_selected_launcher_version_requested.connect(self._prompt_install_selected_launcher_release)
        if self._launcher_check_running:
            v.set_launcher_update_state("checking", "Загрузка catalog.json...")
        elif self._launcher_latest_result is not None:
            res = self._launcher_latest_result
            if res.update_available:
                v.set_launcher_update_state(
                    "available",
                    f"Доступна новая версия {res.latest_version} (текущая v{APP_VERSION}).",
                    result=res,
                )
            elif res.error:
                v.set_launcher_update_state("error", f"Ошибка проверки: {res.error}", result=res)
            else:
                v.set_launcher_update_state(
                    "up_to_date",
                    f"Установлена актуальная версия (v{APP_VERSION}).",
                    result=res,
                )
        return v

    def open_settings_section(self, section_key: str) -> None:
        self.sidebar.set_active("settings", emit=True)
        sv = self._views.get("settings")
        if sv is not None and hasattr(sv, "set_active_section"):
            sv.set_active_section(section_key)

    def _on_sidebar_section_toggled(self, section_id: str, enabled: bool) -> None:
        if section_id not in TOGGLEABLE_SECTION_IDS:
            return
        cur = set(self.settings.disabled_sections)
        if enabled:
            cur.discard(section_id)
        else:
            cur.add(section_id)
        self._apply_disabled_sections([k for k in TOGGLEABLE_SECTION_IDS if k in cur])

    def _on_sidebar_all_sections_toggled(self, enable_all: bool) -> None:
        self._apply_disabled_sections([] if enable_all else list(TOGGLEABLE_SECTION_IDS))

    def _apply_disabled_sections(self, disabled_ids: list[str]) -> None:
        valid = set(TOGGLEABLE_SECTION_IDS)
        seen: set[str] = set()
        cleaned: list[str] = []
        for item in disabled_ids:
            sec = str(item or "").strip()
            if sec in valid and sec not in seen:
                seen.add(sec)
                cleaned.append(sec)
        self.settings.disabled_sections = cleaned
        self._settings_save_timer.start()

        self.sidebar.set_disabled_sections(cleaned, emit_fallback=True)
        self.tray_manager.set_disabled_sections(cleaned)

        sv = self._views.get("settings")
        if sv is not None and hasattr(sv, "sync_disabled_sections"):
            sv.sync_disabled_sections(cleaned)

        if "system_hub" in cleaned:
            hub = self._views.get("system_hub")
            if hub is not None and hasattr(hub, "set_window_active"):
                hub.set_window_active(False)

    def _on_sidebar_cat_height_changed(self, height_px: int) -> None:
        self.settings.sidebar_cat_height = max(72, min(800, int(height_px)))
        self._settings_save_timer.start()

    def _create_net_diag_view(self) -> QWidget:
        from src.ui.net_diag_view import NetworkDiagnosticsView

        return NetworkDiagnosticsView(self.active_theme, self.stack)

    def _create_disks_hub_view(self) -> QWidget:
        from src.ui.hub_views import DisksHubView

        return DisksHubView(self.active_theme, parent=self.stack)

    def _create_system_hub_view(self) -> QWidget:
        from src.ui.hub_views import SystemHubView

        v = SystemHubView(self.active_theme, poll_interval_ms=self.settings.poll_interval_ms, parent=self.stack)
        v.telemetry_updated.connect(self._on_sys_monitor_telemetry)
        return v

    def _on_sys_monitor_telemetry(self, cpu_pct: float, ram_pct: float) -> None:
        self._last_cpu_pct = float(cpu_pct)
        self._last_ram_pct = float(ram_pct)
        self._update_running_count()

    def _create_journal_view(self) -> QWidget:
        from src.ui.journal_view import JournalView

        v = JournalView(self.active_theme, journal=self.journal, parent=self.stack)
        v.undo_completed.connect(self._on_journal_undo_completed)
        return v

    def _ensure_view(self, key: str) -> QWidget | None:
        if key in self._views:
            return self._views[key]
        factory = self._view_factories.get(key)
        if factory is None:
            return None
        try:
            widget = factory()
            self._views[key] = widget
            self.stack.addWidget(widget)
            return widget
        except Exception as exc:
            _log.error("Failed creating view %s: %s", key, exc, exc_info=True)
            QMessageBox.warning(self, "Ошибка модуля", f"Не удалось открыть раздел «{key}»:\n{exc}")
            return None

    # ---- Undo handlers & Scheduler jobs ----
    def _register_undo_handlers(self) -> None:
        def _undo_tool_delete(payload: dict) -> tuple[bool, str]:
            raw = payload.get("tool")
            if not isinstance(raw, dict):
                return False, "Некорректные данные карточки."
            restored = ToolItem.from_dict(raw)
            if any(t.id == restored.id for t in self.tools):
                return False, "Инструмент уже существует в списке."
            self.tools.append(restored)
            self._save_tools_and_sync()
            self._rebuild_cards()
            return True, f"Восстановлена карточка «{restored.name}»."

        def _undo_quarantine_session(payload: dict) -> tuple[bool, str]:
            from src.disk_sweep.quarantine import QuarantineManager
            from src.disk_sweep.safety import SafetyGuard
            from src.disk_sweep.storage import DiskSweepStorage

            sid = str(payload.get("session_id") or "")
            storage = DiskSweepStorage()
            qm = QuarantineManager(storage.quarantine_dir, SafetyGuard(storage.base_dir))
            sess = next((s for s in qm.list_sessions() if s.session_id == sid), None)
            if sess is None:
                return False, f"Сессия карантина {sid} не найдена."
            results = qm.restore_session(sess)
            ok_cnt = sum(1 for r in results if r.success)
            return ok_cnt > 0, f"Восстановлено из карантина: {ok_cnt}."

        def _undo_dns(payload: dict) -> tuple[bool, str]:
            from src.net_doctor.advanced_tools import apply_dns_preset

            adapter = str(payload.get("adapter_name") or "")
            prev_dns = list(payload.get("prev_dns") or [])
            return apply_dns_preset(adapter, prev_dns, log_action=False)

        def _undo_startup(payload: dict) -> tuple[bool, str]:
            from src.startup_manager import StartupItem, set_startup_enabled

            raw = payload.get("item")
            restore_enabled = bool(payload.get("restore_enabled", True))
            if not isinstance(raw, dict):
                return False, "Некорректные данные автозагрузки."
            it = StartupItem(**raw)
            return set_startup_enabled(it, restore_enabled, log_action=False)

        def _undo_self_update(payload: dict) -> tuple[bool, str]:
            from src.self_updater import launch_offline_self_update

            bak_str = str(payload.get("bak_path") or payload.get("backup_path") or "")
            bak = Path(bak_str) if bak_str else None
            if bak is None or not bak.exists():
                return False, "Резервная копия .exe.bak не найдена."
            ok, msg = launch_offline_self_update(bak, is_rollback=True)
            if ok:
                QTimer.singleShot(250, self._quit_app)
            return ok, msg

        self.journal.register_undo_handler("tool_delete", _undo_tool_delete)
        self.journal.register_undo_handler("quarantine_session", _undo_quarantine_session)
        self.journal.register_undo_handler("dns_change", _undo_dns)
        self.journal.register_undo_handler("startup_toggle", _undo_startup)
        self.journal.register_undo_handler("self_update_bak", _undo_self_update)

    def _on_journal_undo_completed(self, _entry_id: str, ok: bool, _msg: str) -> None:
        if not ok:
            return
        hub = self._views.get("system_hub")
        sv = hub.get_view("startup") if hub is not None and hasattr(hub, "get_view") else None
        if sv is not None and hasattr(sv, "reload"):
            sv.reload()

    def _register_scheduler_jobs(self) -> None:
        def _job_disk_check(_cancel: threading.Event) -> tuple[bool, str]:
            import psutil

            low_list: list[str] = []
            for part in psutil.disk_partitions(all=False):
                if "cdrom" in (part.opts or "").lower():
                    continue
                try:
                    free_gb = psutil.disk_usage(part.mountpoint).free / (1024**3)
                    drv = part.device.rstrip("\\")
                    if free_gb <= self.settings.notify_low_disk_gb:
                        low_list.append(f"{drv} ({free_gb:.1f} ГБ)")
                        self.notifications.notify_low_disk(drv, free_gb)
                except OSError:
                    continue
            if low_list:
                return True, f"Мало места: {', '.join(low_list)}"
            return True, "Свободное место в норме."

        def _job_net_check(_cancel: threading.Event) -> tuple[bool, str]:
            from src.net_doctor.advanced_tools import ping_once_ms

            rtt = ping_once_ms("1.1.1.1", timeout_ms=1200)
            if rtt is None:
                self.notifications.notify_network_drop("Нет ответа от 1.1.1.1 (возможен обрыв связи).")
                return False, "Нет ответа от 1.1.1.1"
            return True, f"Сеть доступна ({rtt:.0f} мс)"

        def _job_temp_cleanup(cancel: threading.Event) -> tuple[bool, str]:
            from src.disk_sweep.cleaner import CleanerService
            from src.disk_sweep.locks import LocksInspector
            from src.disk_sweep.models import CleanupActionMode, RiskLevel
            from src.disk_sweep.quarantine import QuarantineManager
            from src.disk_sweep.rules import RulesEngine, create_default_profiles
            from src.disk_sweep.safety import SafetyGuard
            from src.disk_sweep.scanner import DiskScanner
            from src.disk_sweep.storage import DiskSweepStorage

            storage = DiskSweepStorage()
            safety = SafetyGuard(storage.base_dir, whitelist=storage.load_whitelist())
            rules = RulesEngine(storage.load_rules())
            scanner = DiskScanner(safety, rules)
            prof = create_default_profiles()[0]
            scan_res = scanner.scan(prof, cancel_event=cancel)
            safe_items = [f for f in scan_res.findings if f.risk_level == RiskLevel.SAFE]
            if not safe_items:
                return True, "Безопасных временных файлов не найдено."
            qm = QuarantineManager(storage.quarantine_dir, safety)
            cleaner = CleanerService(safety, LocksInspector(), qm)
            plan = cleaner.build_dry_run_plan(safe_items)
            if not plan.actionable_items:
                return True, "Нет файлов, доступных для карантина."
            exec_res = cleaner.execute_plan(plan, CleanupActionMode.QUARANTINE, cancel_event=cancel)
            if exec_res.quarantine_session_id and exec_res.succeeded_count > 0:
                self.journal.log(
                    "scheduled_cleanup",
                    f"Автоочистка в карантин ({exec_res.succeeded_count} ф.)",
                    f"Освобождено: {exec_res.formatted_freed}",
                    undo_kind="quarantine_session",
                    undo_payload={"session_id": exec_res.quarantine_session_id},
                )
            return True, f"Очищено: {exec_res.succeeded_count} ({exec_res.formatted_freed})"

        self.scheduler.register_handler("disk_space_check", _job_disk_check)
        self.scheduler.register_handler("network_health_check", _job_net_check)
        self.scheduler.register_handler("safe_temp_cleanup", _job_temp_cleanup)

    def _on_scheduler_job_done(self, job_id: str, ok: bool, msg: str) -> None:
        if job_id == "safe_temp_cleanup" and ok:
            self.notifications.notify_task_complete("Планировщик", msg)

    # ---- Global error & hotkey handlers ----
    def notify_uncaught_error(self, context: str, message: str) -> None:
        self._uncaught_error_sig.emit(context, message)

    def _show_nonfatal_error(self, context: str, message: str) -> None:
        self.tray_manager.notify(
            "Ошибка модуля",
            f"[{context}] {message[:180]}",
            QSystemTrayIcon.MessageIcon.Warning,
        )

    def _toggle_window_hotkey(self) -> None:
        if self.isVisible() and not self.isMinimized() and self.isActiveWindow():
            self.hide()
            self.process_manager.set_background_mode(True)
        else:
            self.restore_and_activate()

    def _summon_palette_from_tray(self) -> None:
        self.restore_and_activate()
        QTimer.singleShot(50, self.open_command_palette)

    def _navigate_from_tray(self, key: str) -> None:
        self.restore_and_activate()
        self.sidebar.set_active(key, emit=True)

    def restore_and_activate(self) -> None:
        self.show()
        self.process_manager.set_background_mode(False)
        if self.isMinimized():
            if self.settings.start_maximized:
                self.showMaximized()
            else:
                self.showNormal()
        self._sync_maximized_state()
        self.activateWindow()
        self.raise_()

    # ---- Command Palette (Feature A) ----
    def open_command_palette(self) -> None:
        from src.ui.command_palette import CommandPaletteDialog, PaletteEntry

        entries: list[PaletteEntry] = []
        # 1. Tools
        for t in self.tools:
            running = self.process_manager.get_status(t.id) in (ToolStatus.RUNNING, ToolStatus.STARTING)
            verb = "Остановить" if running else "Запустить"
            entries.append(
                PaletteEntry(
                    id=f"tool:{t.id}",
                    title=f"{verb}: {t.name}",
                    subtitle=Path(t.entry_path).name if t.entry_path else t.category,
                    category="Инструмент",
                    keywords=" ".join(t.process_names),
                    callback=lambda tid=t.id: self._toggle_tool(tid),
                )
            )
        # 2. Navigation / pages
        nav_targets: list[tuple[str, str, str]] = [
            ("all", tr("nav.all"), "all"),
            ("profiles", tr("nav.profiles"), "profiles"),
            ("disks", tr("nav.disks"), "disks"),
            ("disk_sweep", f"{tr('nav.disks')} → {tr('nav.disk_sweep')}", "disks"),
            ("disk_health", f"{tr('nav.disks')} → {tr('nav.disk_health')}", "disks"),
            ("net_diag", tr("nav.net_diag"), "net_diag"),
            ("system_hub", tr("nav.system_hub"), "system_hub"),
            ("sys_monitor", f"{tr('nav.system_hub')} → {tr('nav.monitor')}", "system_hub"),
            ("startup", f"{tr('nav.system_hub')} → {tr('nav.startup')}", "system_hub"),
            ("software", f"{tr('nav.system_hub')} → {tr('nav.software')}", "system_hub"),
            ("journal", tr("nav.journal"), "journal"),
            ("scheduler", f"{tr('nav.settings')} → {tr('nav.scheduler')}", "settings"),
            ("settings", tr("nav.settings"), "settings"),
        ]
        for key, label, gate in nav_targets:
            if gate != "all" and not self.settings.is_section_enabled(gate):
                continue
            entries.append(
                PaletteEntry(
                    id=f"nav:{key}",
                    title=f"Открыть: {label}",
                    subtitle="Раздел",
                    category="Навигация",
                    keywords=key,
                    callback=lambda k=key: self._on_nav_changed(k),
                )
            )
        # 3. Quick actions
        entries.extend(
            [
                PaletteEntry("act:add_file", "Добавить инструмент (файл)...", "", "Действие", "add tool exe", self._add_single_file),
                PaletteEntry("act:add_custom", "Своя команда / скрипт (с аргументами)...", "", "Действие", "custom command script", self._add_custom_command),
                PaletteEntry("act:add_gh", "Установить из GitHub...", "", "Действие", "github install release", self._add_from_github),
                PaletteEntry("act:launcher_upd", "Проверить обновление лаунчера", "", "Действие", "launcher self update github", lambda: self.check_launcher_update(manual=True)),
                PaletteEntry("act:gh_check", "Проверить обновления GitHub", "", "Действие", "github update check", self._run_github_update_check),
                PaletteEntry("act:stop_all", "Остановить все инструменты", "", "Действие", "stop all kill", self._stop_all),
            ]
        )
        # 4. Recent files
        for rp in self.settings.recent_files:
            entries.append(
                PaletteEntry(
                    id=f"recent:{rp}",
                    title=Path(rp).name,
                    subtitle=rp,
                    category="Недавний",
                    keywords="recent file",
                    callback=lambda path=rp: open_in_explorer(path),
                )
            )

        dlg = CommandPaletteDialog(entries, self)
        dlg.exec()

    def _remember_recent_file(self, path: str) -> None:
        if not path:
            return
        items = [x for x in self.settings.recent_files if x.lower() != path.lower()]
        items.insert(0, path)
        self.settings.recent_files = items[:25]
        self._settings_save_timer.start()

    # ---- Themes ----
    def _compute_active_theme(self) -> ThemeConfig:
        base = self.theme_engine.get_theme(self.settings.active_theme_id)
        if self.settings.custom_theme:
            return self.theme_engine.apply_overrides(base, self.settings.custom_theme)
        return base

    def apply_theme(self, theme: ThemeConfig) -> None:
        self.active_theme = theme
        qss = generate_qss(
            theme,
            glass_enabled=self.settings.glass_enabled,
            glass_opacity=self.settings.glass_opacity,
        )
        self.set_glass_mode(self.settings.glass_enabled, self.settings.glass_opacity)
        app = QApplication.instance()
        if app is not None:
            app.setProperty(
                "_utl_menu_style",
                {
                    "bg_hex": theme.bg_card,
                    "border_hex": theme.border_color,
                    "radius": max(6, min(theme.border_radius, 12)),
                    "glass_enabled": bool(self.settings.glass_enabled),
                    "is_light": _is_light(theme.bg_window),
                },
            )
            if qss != self._last_qss:
                self._last_qss = qss
                app.setStyleSheet(qss)
        for card in self._cards.values():
            card.set_theme(theme, animate=False)
        if self._add_card is not None:
            self._add_card.set_theme(theme)
        for view in self._views.values():
            if hasattr(view, "set_theme"):
                view.set_theme(theme)

    # ---- category helpers & CRUD ----
    def _get_category(self, cat_id: str) -> CategoryItem | None:
        return next((c for c in self.settings.categories if c.id == cat_id), None)

    def _category_page_header(self, cat_id: str) -> tuple[str, str]:
        if cat_id == "all":
            return (tr("page.all.title"), tr("page.all.subtitle"))
        cat = self._get_category(cat_id)
        if cat is not None:
            subtitle = cat.subtitle or f"Инструменты категории «{cat.name}»"
            return (cat.name, subtitle)
        return PAGE_TITLES.get(cat_id, (tr("page.all.title"), tr("page.all.subtitle")))

    def _category_badge_label(self, cat_id: str) -> str:
        default_names = {c.id: c.name for c in default_categories()}
        cat = self._get_category(cat_id)
        if cat is not None:
            if cat.id in default_names and cat.name == default_names[cat.id] and cat.id in CATEGORY_LABELS:
                return CATEGORY_LABELS[cat.id]
            return f"{cat.name[:17]}…" if len(cat.name) > 18 else cat.name
        return CATEGORY_LABELS.get(cat_id, "Прочее")

    def _apply_categories(self, new_categories: list[CategoryItem]) -> None:
        cleaned = list(new_categories) if new_categories else default_categories()
        self.settings.categories = cleaned
        self._settings_save_timer.start()

        valid_ids = {c.id for c in cleaned}
        fallback_id = "other" if "other" in valid_ids else cleaned[0].id
        tools_changed = False
        for t in self.tools:
            if t.category == "network" and "dpi" in valid_ids:
                continue
            if t.category not in valid_ids:
                t.category = fallback_id
                tools_changed = True
        if tools_changed:
            self._save_tools_and_sync()

        self.sidebar.set_categories(self.settings.categories)

        if self._current_category != "all" and self._current_category not in valid_ids:
            self.sidebar.set_active("all", emit=True)
        elif self.stack.currentWidget() is self.grid_page:
            title, sub = self._category_page_header(self._current_category)
            self.page_title.setText(title)
            self.page_subtitle.setText(sub)
            self._rebuild_cards()

    def _add_category(self) -> None:
        from src.ui.dialogs import CategoryEditDialog

        dlg = CategoryEditDialog(None, self)
        if dlg.exec() and dlg.result_category:
            new_cat = dlg.result_category
            self._apply_categories([*self.settings.categories, new_cat])
            self.sidebar.set_active(new_cat.id, emit=True)

    def _edit_category(self, cat_id: str) -> None:
        from src.ui.dialogs import CategoryEditDialog

        cat = self._get_category(cat_id)
        if not cat:
            return
        dlg = CategoryEditDialog(cat, self)
        if dlg.exec() and dlg.result_category:
            updated = [dlg.result_category if c.id == cat_id else c for c in self.settings.categories]
            self._apply_categories(updated)

    def _move_category(self, cat_id: str, delta: int) -> None:
        cats = list(self.settings.categories)
        idx = next((i for i, c in enumerate(cats) if c.id == cat_id), -1)
        if idx < 0:
            return
        target = idx + delta
        if 0 <= target < len(cats):
            cats[idx], cats[target] = cats[target], cats[idx]
            self._apply_categories(cats)

    def _delete_category(self, cat_id: str) -> None:
        if len(self.settings.categories) <= 1:
            QMessageBox.information(self, "Удаление категории", "Должна остаться хотя бы одна категория.")
            return
        cat = self._get_category(cat_id)
        if not cat:
            return
        remaining = [c for c in self.settings.categories if c.id != cat_id]
        affected = sum(
            1 for t in self.tools
            if t.category == cat_id or (cat_id == "dpi" and t.category == "network")
        )
        msg = f"Удалить категорию «{cat.name}» из левого меню?"
        if affected > 0:
            fallback_cat = next((c for c in remaining if c.id == "other"), remaining[0])
            msg += f"\n\nИнструменты ({affected} шт.) будут перемещены в категорию «{fallback_cat.name}»."
        ans = QMessageBox.question(
            self,
            "Удалить категорию",
            msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._apply_categories(remaining)

    def _manage_categories(self) -> None:
        from src.ui.dialogs import ManageCategoriesDialog

        counts: dict[str, int] = {}
        valid_ids = {c.id for c in self.settings.categories}
        for t in self.tools:
            key = "dpi" if (t.category == "network" and "dpi" in valid_ids) else t.category
            counts[key] = counts.get(key, 0) + 1
        dlg = ManageCategoriesDialog(self.settings.categories, counts, self)
        if dlg.exec() and dlg.result_categories:
            self._apply_categories(dlg.result_categories)

    # ---- navigation & search ----
    def _on_nav_changed(self, key: str) -> None:
        self.popover.close_popover(immediate=True)
        if key == "scheduler":
            self.open_settings_section("scheduler")
            return
        if key in ("disk_sweep", "disk_health"):
            if not self.settings.is_section_enabled("disks"):
                self.sidebar.set_active("all", emit=True)
                return
            hub = self._ensure_view("disks")
            if hub is None:
                return
            if hasattr(hub, "open_tab"):
                hub.open_tab(key)
            self.sidebar.set_active("disks", emit=False)
            self.stack.setCurrentWidget(hub)
            return
        if key in ("sys_monitor", "startup", "software"):
            if not self.settings.is_section_enabled("system_hub"):
                self.sidebar.set_active("all", emit=True)
                return
            hub = self._ensure_view("system_hub")
            if hub is None:
                return
            if hasattr(hub, "open_tab"):
                hub.open_tab(key)
            self.sidebar.set_active("system_hub", emit=False)
            self.stack.setCurrentWidget(hub)
            return
        if key in self._view_factories:
            if not self.settings.is_section_enabled(key):
                self.sidebar.set_active("all", emit=True)
                return
            view = self._ensure_view(key)
            if view is None:
                return
            if key == "profiles" and hasattr(view, "set_data"):
                view.set_data(self.profiles, self.tools)
            self.sidebar.set_active(key, emit=False)
            self.stack.setCurrentWidget(view)
        else:
            self._current_category = key
            title, sub = self._category_page_header(key)
            self.page_title.setText(title)
            self.page_subtitle.setText(sub)
            self.stack.setCurrentWidget(self.grid_page)
            self._rebuild_cards()

    def _on_search_changed(self, text: str) -> None:
        self._search_text = text.strip().lower()
        if self.stack.currentWidget() is not self.grid_page:
            self.sidebar.set_active("all", emit=True)
        else:
            self._rebuild_cards()

    def _on_only_active_toggled(self, checked: bool) -> None:
        self._only_active = bool(checked)
        self._rebuild_cards()

    def _set_view_mode(self, mode: str) -> None:
        resolved = "list" if mode == "list" else "grid"
        if resolved == self._view_mode:
            return
        self._view_mode = resolved
        for btn, is_active in (
            (self.view_grid_btn, resolved == "grid"),
            (self.view_list_btn, resolved == "list"),
        ):
            btn.setProperty("active", is_active)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._rebuild_cards()

    def _reset_tool_filters(self) -> None:
        self._search_text = ""
        self._only_active = False
        self.title_bar.search_input.blockSignals(True)
        self.title_bar.search_input.clear()
        self.title_bar.search_input.blockSignals(False)
        self.only_active_btn.blockSignals(True)
        self.only_active_btn.setChecked(False)
        self.only_active_btn.blockSignals(False)
        if self._current_category != "all":
            self.sidebar.set_active("all", emit=True)
        else:
            self._rebuild_cards()

    def _refresh_telemetry(self) -> None:
        hub = self._views.get("system_hub")
        if hub is not None and self.stack.currentWidget() is hub:
            # SystemMonitorView drives TitleBar telemetry directly while open
            return
        try:
            import psutil

            self._last_cpu_pct = float(psutil.cpu_percent(interval=None))
            self._last_ram_pct = float(psutil.virtual_memory().percent)
        except Exception:
            pass
        self._update_running_count()

    # ---- card grid / list ----
    def _filtered_tools(self) -> list[ToolItem]:
        out: list[ToolItem] = []
        for t in self.tools:
            if self._current_category == "dpi":
                if t.category not in ("dpi", "network"):
                    continue
            elif self._current_category != "all" and t.category != self._current_category:
                continue
            if self._only_active and self.process_manager.get_status(t.id) != ToolStatus.RUNNING:
                continue
            if self._search_text:
                hay = f"{t.name} {t.entry_path} {' '.join(t.process_names)}".lower()
                if self._search_text not in hay:
                    continue
            out.append(t)
        return out

    def _clear_layout_widgets(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _rebuild_cards(self) -> None:
        self.popover.close_popover(immediate=True)
        self._clear_layout_widgets(self.cards_flow)
        self._clear_layout_widgets(self.list_layout)
        self._cards.clear()
        self._add_card = None

        filtered = self._filtered_tools()
        if hasattr(self, "tools_count_lbl"):
            self.tools_count_lbl.setText(f"Показано: {len(filtered)}")

        if hasattr(self, "gh_check_all_btn"):
            self.gh_check_all_btn.setVisible(any(t.source_type == "github_releases" for t in self.tools))

        has_filters = bool(self._search_text or self._only_active or self._current_category != "all")
        if not filtered:
            if not self.tools:
                self.empty_title_lbl.setText("Список инструментов пока пуст")
                self.empty_sub_lbl.setText(
                    "Добавьте локальный скрипт (.bat, .cmd, .exe), папку или установите утилиту из каталога / GitHub."
                )
            elif self._only_active:
                self.empty_title_lbl.setText("Нет запущенных инструментов")
                self.empty_sub_lbl.setText("Отключите фильтр «Только активные» или запустите нужный инструмент.")
            else:
                self.empty_title_lbl.setText("Ничего не найдено")
                self.empty_sub_lbl.setText("По текущему запросу или фильтрам нет подходящих карточек.")
            self.empty_reset_btn.setVisible(has_filters)
            self.cards_mode_stack.setCurrentWidget(self.empty_container)
            self._update_running_count()
            return

        if self._view_mode == "list":
            for tool in filtered:
                row = ToolListRow(
                    tool,
                    self.active_theme,
                    self.list_container,
                    category_label=self._category_badge_label(tool.category),
                )
                row.set_status(
                    self.process_manager.get_status(tool.id),
                    self.process_manager.get_detail(tool.id),
                )
                row.toggle_requested.connect(self._toggle_tool)
                row.expand_requested.connect(self._on_expand_card)
                row.check_update_requested.connect(self._check_single_github_tool)
                if tool.source_type == "github_releases" and tool.id in self._gh_card_states:
                    st, det = self._gh_card_states[tool.id]
                    row.apply_github_visual_state(st, det)
                row.show()
                self._cards[tool.id] = row
                self.list_layout.addWidget(row)

            list_add_btn = QPushButton("+ Добавить инструмент")
            list_add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            list_add_btn.clicked.connect(self._show_add_menu)
            self.list_layout.addWidget(list_add_btn)
            self.list_layout.addStretch(1)
            self.cards_mode_stack.setCurrentWidget(self.list_container)
        else:
            for tool in filtered:
                card = ToolCard(
                    tool,
                    self.active_theme,
                    self.cards_container,
                    category_label=self._category_badge_label(tool.category),
                )
                card.set_status(
                    self.process_manager.get_status(tool.id),
                    self.process_manager.get_detail(tool.id),
                )
                card.toggle_requested.connect(self._toggle_tool)
                card.expand_requested.connect(self._on_expand_card)
                card.check_update_requested.connect(self._check_single_github_tool)
                if tool.source_type == "github_releases" and tool.id in self._gh_card_states:
                    st, det = self._gh_card_states[tool.id]
                    card.apply_github_visual_state(st, det)
                card.show()
                self._cards[tool.id] = card
                self.cards_flow.addWidget(card)

            add_card = AddToolCard(self.active_theme, self.cards_container)
            add_card.add_clicked.connect(self._show_add_menu)
            add_card.show()
            self._add_card = add_card
            self.cards_flow.addWidget(add_card)

            self.cards_flow.invalidate()
            self.cards_flow.activate()
            self.cards_container.adjustSize()
            self.cards_container.updateGeometry()
            self.cards_mode_stack.setCurrentWidget(self.cards_container)

        self._update_running_count()

    def _update_running_count(self) -> None:
        count = sum(
            1 for t in self.tools
            if self.process_manager.get_status(t.id) == ToolStatus.RUNNING
        )
        self.sidebar.set_running_count(count)
        if hasattr(self.title_bar, "set_telemetry"):
            self.title_bar.set_telemetry(count, self._last_cpu_pct, self._last_ram_pct)

    def _get_tool(self, tool_id: str) -> ToolItem | None:
        return next((t for t in self.tools if t.id == tool_id), None)

    def _save_tools_and_sync(self) -> None:
        save_tools(self.tools)
        self.process_manager.set_tools(self.tools)
        pv = self._views.get("profiles")
        if pv is not None and hasattr(pv, "set_data"):
            pv.set_data(self.profiles, self.tools)

    # ---- adding tools ----
    def _show_add_menu(self) -> None:
        sender = self.sender()
        menu = StyledMenu(self)
        act_file = menu.addAction(tr("add.file"))
        act_custom = menu.addAction(tr("add.custom"))
        act_apps = menu.addAction(tr("add.apps"))
        act_folder = menu.addAction(tr("add.folder"))
        act_github = menu.addAction("Установить из каталога / GitHub / архива...")
        act_file.triggered.connect(self._add_single_file)
        act_custom.triggered.connect(self._add_custom_command)
        act_apps.triggered.connect(self._add_from_installed)
        act_folder.triggered.connect(self._add_folder)
        act_github.triggered.connect(self._add_from_github)
        if isinstance(sender, QWidget):
            menu.exec(sender.mapToGlobal(sender.rect().center()))
        else:
            menu.exec(self.cursor().pos())

    def _add_custom_command(self) -> None:
        from src.ui.dialogs import EditToolDialog

        cat = self._current_category if self._current_category != "all" else "other"
        draft = ToolItem(name="Моя команда", category=cat, entry_path="cmd.exe", arguments="/c echo Hello")
        dlg = EditToolDialog(draft, is_new=True, parent=self, categories=self.settings.categories)
        if dlg.exec() and dlg.result_tool:
            self.tools.append(dlg.result_tool)
            self._remember_recent_file(dlg.result_tool.entry_path)
            self.journal.log("tool_add", f"Добавлена команда: {dlg.result_tool.name}", dlg.result_tool.entry_path)
            self._save_tools_and_sync()
            self._rebuild_cards()

    def _add_from_installed(self) -> None:
        from src.ui.dialogs import EditToolDialog, PickInstalledAppDialog, make_tool_from_single_file

        dlg = PickInstalledAppDialog(self)
        if not dlg.exec() or not dlg.selected_paths:
            return
        if len(dlg.selected_paths) == 1:
            draft = make_tool_from_single_file(dlg.selected_paths[0])
            if self._current_category != "all" and (
                draft.category == "other" or self._current_category not in ("dpi", "apps", "games", "other")
            ):
                draft.category = self._current_category
            edit_dlg = EditToolDialog(draft, is_new=True, parent=self, categories=self.settings.categories)
            if edit_dlg.exec() and edit_dlg.result_tool:
                self.tools.append(edit_dlg.result_tool)
                self._remember_recent_file(edit_dlg.result_tool.entry_path)
                self._save_tools_and_sync()
                self._rebuild_cards()
        else:
            for p in dlg.selected_paths:
                draft = make_tool_from_single_file(p)
                if self._current_category != "all" and (
                    draft.category == "other" or self._current_category not in ("dpi", "apps", "games", "other")
                ):
                    draft.category = self._current_category
                self.tools.append(draft)
                self._remember_recent_file(draft.entry_path)
            self._save_tools_and_sync()
            self._rebuild_cards()

    def _add_single_file(self) -> None:
        from src.ui.dialogs import EditToolDialog, make_tool_from_single_file

        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите файл инструмента",
            "",
            "Программы, ярлыки и скрипты (*.exe *.lnk *.url *.bat *.cmd);;Все файлы (*.*)",
            options=QFileDialog.Option.DontResolveSymlinks,
        )
        if not path:
            return
        self._remember_recent_file(path)
        draft = make_tool_from_single_file(path)
        if self._current_category != "all" and (
            draft.category == "other" or self._current_category not in ("dpi", "apps", "games", "other")
        ):
            draft.category = self._current_category
        dlg = EditToolDialog(draft, is_new=True, parent=self, categories=self.settings.categories)
        if dlg.exec() and dlg.result_tool:
            self.tools.append(dlg.result_tool)
            self._save_tools_and_sync()
            self._rebuild_cards()

    def _add_folder(self) -> None:
        from src.ui.dialogs import AddFolderToolDialog, scan_folder_helper

        folder = QFileDialog.getExistingDirectory(self, "Выберите папку с инструментом")
        if not folder:
            return
        scan = scan_folder_helper(folder)
        if not scan.all_candidates:
            QMessageBox.information(
                self,
                "Сканер папок",
                "В выбранной папке не найдено файлов .exe, .lnk, .url, .bat или .cmd (установщики и деинсталляторы исключаются).",
            )
            return
        dlg = AddFolderToolDialog(scan, self, categories=self.settings.categories)
        if dlg.exec() and dlg.result_tool:
            self.tools.append(dlg.result_tool)
            self._remember_recent_file(dlg.result_tool.entry_path)
            self._save_tools_and_sync()
            self._rebuild_cards()

    def _make_catalog_client(self) -> CatalogClient:
        return CatalogClient(
            catalog_url=self.settings.catalog_url,
            ttl_minutes=self.settings.catalog_cache_ttl_min,
        )

    def _add_from_github(self) -> None:
        from src.ui.dialogs import AddFolderToolDialog, scan_folder_helper
        from src.ui.github_dialogs import GitHubInstallDialog

        gh_dlg = GitHubInstallDialog(catalog_client=self._make_catalog_client(), parent=self)
        if not gh_dlg.exec() or not gh_dlg.install_dir:
            return
        scan = scan_folder_helper(gh_dlg.install_dir)
        if not scan.all_candidates:
            QMessageBox.information(
                self,
                "Установка утилиты",
                f"Архив распакован в:\n{gh_dlg.install_dir}\n\nНо исполняемые файлы (.exe/.bat/.cmd) не найдены.",
            )
            return
        dlg = AddFolderToolDialog(scan, self, categories=self.settings.categories)
        if dlg.exec() and dlg.result_tool:
            tool = dlg.result_tool
            meta = gh_dlg.github_meta
            tool.id = str(meta.get("id") or tool.id)
            tool.source_type = str(meta.get("source_type") or "catalog")
            tool.catalog_tool_id = str(meta.get("catalog_tool_id") or "")
            tool.repo_url = str(meta.get("repo_url") or "")
            tool.channel = str(meta.get("channel") or "stable")
            tool.installed_version = str(meta.get("installed_version") or "")
            tool.latest_available_version = ""
            tool.asset_name = str(meta.get("asset_name") or "")
            tool.auto_update = bool(meta.get("auto_update", False))
            tool.preserve_paths = list(meta.get("preserve_paths") or [])
            tool.etag = str(meta.get("etag") or "")
            tool.install_root = str(meta.get("install_root") or "")
            self.tools.append(tool)
            self.journal.log(
                "github_install",
                f"Установлен инструмент: {tool.name}",
                f"{tool.catalog_tool_id or tool.repo_url or tool.asset_name} ({tool.installed_version or 'local'})",
            )
            self._save_tools_and_sync()
            self._rebuild_cards()

    # ---- tool actions & popover ----
    def _on_expand_card(self, tool_id: str) -> None:
        from src.github_updater import get_rollback_backup_info

        if self.popover.isVisible() and self.popover.current_tool_id() == tool_id:
            self.popover.close_popover()
            return
        tool = self._get_tool(tool_id)
        card = self._cards.get(tool_id)
        if not tool or not card:
            return
        for tid, c in self._cards.items():
            c.set_expanded(tid == tool_id)
        rb_info = get_rollback_backup_info(tool)
        self.popover.show_for_card(
            tool,
            self.process_manager.get_status(tool_id),
            card.footer,
            process_count=self.process_manager.get_process_count(tool_id),
            has_rollback=rb_info is not None,
            backup_version=(rb_info.get("version") or "") if rb_info else "",
        )

    def _on_popover_closed(self, tool_id: str) -> None:
        card = self._cards.get(tool_id)
        if card:
            card.set_expanded(False)

    def _toggle_tool(self, tool_id: str) -> None:
        tool = self._get_tool(tool_id)
        if not tool:
            return
        status = self.process_manager.get_status(tool_id)
        if status in (ToolStatus.RUNNING, ToolStatus.STARTING):
            self.process_manager.stop_tool(tool)
        else:
            self.process_manager.start_tool(tool)

    def _restart_tool(self, tool_id: str) -> None:
        tool = self._get_tool(tool_id)
        if tool:
            self.process_manager.restart_tool(tool)

    def _open_location(self, tool_id: str) -> None:
        tool = self._get_tool(tool_id)
        if tool and not open_in_explorer(tool.entry_path):
            QMessageBox.warning(self, "Расположение файла", f"Не удалось открыть:\n{tool.entry_path}")

    def _change_tool_script(self, tool_id: str, new_path: str) -> None:
        tool = self._get_tool(tool_id)
        if not tool:
            return
        tool.entry_path = new_path
        if new_path not in tool.available_scripts:
            tool.available_scripts.append(new_path)
        self._save_tools_and_sync()
        card = self._cards.get(tool_id)
        if card:
            card.update_tool(tool, category_label=self._category_badge_label(tool.category))

    def _manage_tool_scripts(self, tool_id: str) -> None:
        from src.ui.dialogs import ManageScriptsDialog

        tool = self._get_tool(tool_id)
        if not tool:
            return
        dlg = ManageScriptsDialog(tool, self)
        if dlg.exec() and dlg.result_scripts is not None:
            tool.available_scripts = dlg.result_scripts
            self._save_tools_and_sync()
            card = self._cards.get(tool_id)
            if card:
                card.update_tool(tool, category_label=self._category_badge_label(tool.category))

    def _open_tool_processes(self, tool_id: str) -> None:
        from src.ui.dialogs import ToolProcessesDialog

        tool = self._get_tool(tool_id)
        if not tool:
            return
        dlg = ToolProcessesDialog(tool, self.process_manager, self)
        dlg.exec()

    def _open_tool_logs(self, tool_id: str) -> None:
        from src.ui.dialogs import ToolLogDialog

        tool = self._get_tool(tool_id)
        if not tool:
            return
        lines = self.process_manager.get_tool_logs(tool_id)
        dlg = ToolLogDialog(tool, lines, self._launch_tool_console, self)
        dlg.exec()

    def _launch_tool_console(self, tool_id: str) -> None:
        tool = self._get_tool(tool_id)
        if tool:
            self.process_manager.start_tool(tool, force_console=True)

    def _set_tool_autostart(self, tool_id: str, enabled: bool) -> None:
        tool = self._get_tool(tool_id)
        if not tool:
            return
        tool.auto_start_with_launcher = enabled
        save_tools(self.tools)

    def _set_tool_stop_mode(self, tool_id: str, mode: str) -> None:
        tool = self._get_tool(tool_id)
        if not tool:
            return
        tool.stop_mode = mode
        save_tools(self.tools)

    # ---- GitHub updates (kept per user request; strictly non-blocking background) ----
    def _configure_github_timer(self) -> None:
        minutes = int(self.settings.github_check_interval_min or 0)
        if minutes <= 0:
            self._gh_timer.stop()
        else:
            self._gh_timer.start(max(60_000, minutes * 60_000))

    def _run_github_update_check(self, manual: bool = False) -> None:
        if self._gh_check_running:
            return
        gh_tools = [t for t in self.tools if t.is_online_managed]
        if not gh_tools:
            return
        self._gh_check_running = True
        catalog_client = self._make_catalog_client()
        if hasattr(self, "gh_check_all_btn"):
            self.gh_check_all_btn.setEnabled(False)
            self.gh_check_all_btn.setText("⟳ Проверка…")
        for t in gh_tools:
            self._gh_card_states[t.id] = ("checking", "")
            card = self._cards.get(t.id)
            if card:
                card.apply_github_visual_state("checking")

        def _worker() -> None:
            from src.github_client import GitHubClient
            from src.github_updater import check_tool_update

            results: list[tuple[str, bool, str, object, str]] = []
            cat_res = catalog_client.fetch_catalog(force_refresh=manual)
            client = GitHubClient()
            try:
                for t in gh_tools:
                    try:
                        if manual:
                            t.etag = ""
                        has_upd, rel, ver = check_tool_update(t, client, catalog_manifest=cat_res.manifest)
                        warn = cat_res.warning if (cat_res.is_stale and t.source_type == "catalog") else ""
                        results.append((t.id, has_upd, ver, rel, warn))
                    except Exception as exc:
                        results.append((t.id, False, "", None, str(exc)))
            finally:
                self.github_check_done.emit(results)

        threading.Thread(target=_worker, daemon=True).start()

    def _check_single_github_tool(self, tool_id: str) -> None:
        tool = self._get_tool(tool_id)
        if not tool or not tool.is_online_managed:
            return
        if tool.source_type != "catalog" and not tool.repo_url:
            self._gh_card_states[tool_id] = ("error", "Не указан URL репозитория")
            card = self._cards.get(tool_id)
            if card:
                card.apply_github_visual_state("error", "Не указан URL репозитория")
            return
        self._gh_card_states[tool_id] = ("checking", "")
        card = self._cards.get(tool_id)
        if card:
            card.set_checking_update(True)
        catalog_client = self._make_catalog_client()

        def _worker() -> None:
            from src.github_client import GitHubClient
            from src.github_updater import check_tool_update

            cat_res = catalog_client.fetch_catalog(force_refresh=True)
            client = GitHubClient()
            try:
                tool.etag = ""
                has_upd, rel, ver = check_tool_update(tool, client, catalog_manifest=cat_res.manifest)
                err = cat_res.warning if (cat_res.is_stale and tool.source_type == "catalog") else ""
                if not err and cat_res.manifest is None and tool.source_type == "catalog":
                    err = cat_res.error
                self.github_single_check_done.emit(tool.id, has_upd, ver, rel, err)
            except Exception as exc:
                self.github_single_check_done.emit(tool.id, False, "", None, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_github_single_check_done(self, tool_id: str, has_upd: bool, ver: str, rel: object, err: str) -> None:
        card = self._cards.get(tool_id)
        tool = self._get_tool(tool_id)
        save_tools(self.tools)
        if not tool:
            return
        is_cache_warn = bool(err) and "из кэша" in err.lower()
        if err and not is_cache_warn:
            self._gh_card_states[tool_id] = ("error", err)
            if card:
                card.update_tool(tool, category_label=self._category_badge_label(tool.category))
                card.apply_github_visual_state("error", err)
            return
        if has_upd and rel is not None:
            self._gh_card_states[tool_id] = ("update_available", ver)
            if card:
                card.update_tool(tool, category_label=self._category_badge_label(tool.category))
                card.apply_github_visual_state("update_available", ver)
            extra = f"\n\n⚠ {err}" if is_cache_warn else ""
            ans = QMessageBox.question(
                self,
                f"Доступно обновление: {tool.name}",
                f"Установлена: {tool.installed_version or '—'}\nДоступна: {ver}{extra}\n\nОбновить сейчас?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if ans == QMessageBox.StandardButton.Yes:
                from src.github_client import pick_best_windows_asset

                asset = pick_best_windows_asset(rel)
                if asset is not None:
                    self._start_github_update_worker(tool, rel, asset)
        else:
            detail = f"{tool.installed_version or ''} ({err})" if is_cache_warn else (tool.installed_version or "")
            self._gh_card_states[tool_id] = ("up_to_date", detail)
            if card:
                card.update_tool(tool, category_label=self._category_badge_label(tool.category))
                card.apply_github_visual_state("up_to_date", detail)

    def _on_github_check_done(self, results: list) -> None:
        self._gh_check_running = False
        save_tools(self.tools)
        updates_count = 0
        errors_count = 0
        for row in results:
            if len(row) >= 5:
                tid, has_upd, ver, rel, err = row
            else:
                tid, has_upd, ver, rel = row
                err = ""
            tool = self._get_tool(tid)
            if not tool:
                continue
            card = self._cards.get(tid)
            if err and "из кэша" not in err.lower():
                errors_count += 1
                self._gh_card_states[tid] = ("error", err)
                if card:
                    card.update_tool(tool, category_label=self._category_badge_label(tool.category))
                    card.apply_github_visual_state("error", err)
            elif has_upd:
                updates_count += 1
                self._gh_card_states[tid] = ("update_available", ver)
                if card:
                    card.update_tool(tool, category_label=self._category_badge_label(tool.category))
                    card.apply_github_visual_state("update_available", ver)
                if tool.auto_update and rel is not None:
                    from src.github_client import pick_best_windows_asset

                    asset = pick_best_windows_asset(rel)
                    if asset is not None:
                        self._start_github_update_worker(tool, rel, asset)
                elif ver:
                    self.tray_manager.notify("Unified Tool Launcher", f"Доступно обновление для «{tool.name}»: {ver}")
            else:
                self._gh_card_states[tid] = ("up_to_date", tool.installed_version or "")
                if card:
                    card.update_tool(tool, category_label=self._category_badge_label(tool.category))
                    card.apply_github_visual_state("up_to_date", tool.installed_version or "")

        if hasattr(self, "gh_check_all_btn"):
            if updates_count > 0:
                self.gh_check_all_btn.setText(f"⬆ Обновлений: {updates_count}")
            elif errors_count > 0:
                self.gh_check_all_btn.setText(f"⚠ Ошибок: {errors_count}")
            else:
                self.gh_check_all_btn.setText("✓ Всё актуально")
            self.gh_check_all_btn.setEnabled(True)
            QTimer.singleShot(
                4500,
                lambda: self.gh_check_all_btn.setText("↻ Проверить обновления")
                if not self._gh_check_running and hasattr(self, "gh_check_all_btn")
                else None,
            )

    def _on_github_update_progress(self, tool_id: str, percent: int, stage: str) -> None:
        text = stage.strip() if stage and "%" not in stage and "…" in stage else f"{max(0, min(100, int(percent)))}%"
        self._gh_card_states[tool_id] = ("updating", text)
        card = self._cards.get(tool_id)
        if card:
            card.set_updating_progress(True, text)

    def _start_github_update_worker(self, tool: ToolItem, rel, asset) -> None:
        self._gh_card_states[tool.id] = ("updating", "0%")
        card = self._cards.get(tool.id)
        if card:
            card.set_updating_progress(True, "0%")
        require_sha = tool.source_type == "catalog"

        def _worker() -> None:
            from src.github_client import GitHubClient
            from src.github_updater import update_github_tool

            def _prog(done: int, total: int, msg: str) -> None:
                pct = int((done * 100) / total) if total > 0 else 0
                self.github_update_progress.emit(tool.id, pct, msg)

            client = GitHubClient()
            ok, msg = update_github_tool(
                tool,
                rel,
                asset,
                client,
                process_manager=self.process_manager,
                progress_cb=_prog,
                require_sha256=require_sha,
            )
            self.github_update_done.emit(tool.id, ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_github_update_done(self, tool_id: str, ok: bool, msg: str) -> None:
        tool = self._get_tool(tool_id)
        self._save_tools_and_sync()
        if tool:
            card = self._cards.get(tool_id)
            if ok:
                self._gh_card_states[tool_id] = ("up_to_date", tool.installed_version or "")
                if card:
                    card.update_tool(tool, category_label=self._category_badge_label(tool.category))
                    card.apply_github_visual_state("up_to_date", tool.installed_version or "")
                self.notifications.notify_task_complete(tool.name, msg)
                self.journal.log("github_update", f"Обновлён: {tool.name}", msg)
            else:
                self._gh_card_states[tool_id] = ("error", msg)
                if card:
                    card.update_tool(tool, category_label=self._category_badge_label(tool.category))
                    card.apply_github_visual_state("error", msg)
                QMessageBox.warning(self, f"Обновление: {tool.name}", msg)

    def _update_github_tool(self, tool_id: str) -> None:
        tool = self._get_tool(tool_id)
        if not tool or not tool.is_online_managed:
            return
        catalog_client = self._make_catalog_client()

        def _worker() -> None:
            from src.github_client import GitHubClient, parse_github_repo_url, pick_best_windows_asset
            from src.github_updater import update_github_tool

            client = GitHubClient()
            try:
                cat_res = catalog_client.fetch_catalog(force_refresh=False)
                if cat_res.manifest is not None:
                    entry = cat_res.manifest.find_tool(tool.catalog_tool_id or tool.id, tool.repo_url)
                    if entry is not None and entry.releases:
                        eligible = [
                            r for r in entry.releases if tool.channel == "prerelease" or r.channel != "prerelease"
                        ] or list(entry.releases)
                        latest_rel = eligible[0].to_github_release()
                        asset = pick_best_windows_asset(latest_rel)
                        if asset is None:
                            self.github_update_done.emit(tool.id, False, "В манифесте нет файла для скачивания.")
                            return
                        ok, msg = update_github_tool(
                            tool,
                            latest_rel,
                            asset,
                            client,
                            process_manager=self.process_manager,
                            require_sha256=True,
                        )
                        self.github_update_done.emit(tool.id, ok, msg)
                        return
                if tool.source_type == "catalog":
                    self.github_update_done.emit(tool.id, False, cat_res.error or "Утилита не найдена в catalog.json.")
                    return

                owner, repo = parse_github_repo_url(tool.repo_url)
                rels, etag, _ = client.fetch_releases_atom(owner, repo)
                if etag:
                    tool.etag = etag
                eligible = [r for r in (rels or []) if tool.channel == "prerelease" or not r.prerelease] or (rels or [])
                if not eligible:
                    self.github_update_done.emit(tool.id, False, "Подходящих релизов не найдено.")
                    return
                latest = eligible[0]
                client.enrich_release_assets(owner, repo, latest)
                asset = pick_best_windows_asset(latest)
                if asset is None:
                    self.github_update_done.emit(tool.id, False, "В релизе нет доступных файлов для скачивания.")
                    return
                ok, msg = update_github_tool(tool, latest, asset, client, process_manager=self.process_manager)
                self.github_update_done.emit(tool.id, ok, msg)
            except Exception as exc:
                self.github_update_done.emit(tool.id, False, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _switch_github_version(self, tool_id: str) -> None:
        from src.ui.github_dialogs import GitHubVersionSwitchDialog

        tool = self._get_tool(tool_id)
        if not tool or not tool.is_online_managed:
            return
        dlg = GitHubVersionSwitchDialog(
            tool,
            catalog_client=self._make_catalog_client(),
            process_manager=self.process_manager,
            parent=self,
        )
        if dlg.exec():
            self._save_tools_and_sync()
            self._rebuild_cards()

    def _rollback_github_tool(self, tool_id: str) -> None:
        from src.github_updater import rollback_github_tool

        tool = self._get_tool(tool_id)
        if not tool or not tool.is_online_managed:
            return
        ans = QMessageBox.question(
            self,
            "Откат версии",
            f"Откатить «{tool.name}» к предыдущей сохранённой версии?\nСвязанные процессы будут остановлены.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        ok, _ver, msg = rollback_github_tool(tool, process_manager=self.process_manager)
        if ok:
            self._save_tools_and_sync()
            self._rebuild_cards()
            self.journal.log("github_rollback", f"Откат версии: {tool.name}", msg)
            QMessageBox.information(self, "Откат версии", msg)
        else:
            QMessageBox.warning(self, "Откат версии", msg)

    def _set_tool_auto_update(self, tool_id: str, enabled: bool) -> None:
        tool = self._get_tool(tool_id)
        if not tool:
            return
        tool.auto_update = enabled
        save_tools(self.tools)

    def _edit_tool(self, tool_id: str) -> None:
        from src.ui.dialogs import EditToolDialog

        tool = self._get_tool(tool_id)
        if not tool:
            return
        dlg = EditToolDialog(tool, is_new=False, parent=self, categories=self.settings.categories)
        if dlg.exec() and dlg.result_tool:
            idx = self.tools.index(tool)
            self.tools[idx] = dlg.result_tool
            self._save_tools_and_sync()
            self._rebuild_cards()

    def _delete_tool(self, tool_id: str) -> None:
        tool = self._get_tool(tool_id)
        if not tool:
            return
        ans = QMessageBox.question(
            self,
            "Удалить из списка",
            f"Удалить карточку «{tool.name}» из лаунчера?\nФайлы на диске НЕ будут удалены.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            snapshot = tool.to_dict()
            self.tools = [t for t in self.tools if t.id != tool_id]
            self.journal.log(
                "tool_delete",
                f"Удалена карточка: {tool.name}",
                tool.entry_path,
                undo_kind="tool_delete",
                undo_payload={"tool": snapshot},
            )
            self._save_tools_and_sync()
            self._rebuild_cards()

    # ---- signals from ProcessManager / Views ----
    def _on_status_changed(self, tool_id: str, status_val: str, detail: str) -> None:
        status = ToolStatus(status_val)
        card = self._cards.get(tool_id)
        if card:
            card.set_status(status, detail)
        if self.popover.isVisible() and self.popover.current_tool_id() == tool_id:
            self.popover.update_status(
                tool_id,
                status,
                process_count=self.process_manager.get_process_count(tool_id),
            )
        self._update_running_count()

    def _on_log_emitted(self, tool_id: str, level: str, line: str) -> None:
        _ = (tool_id, level, line)

    def _on_profiles_changed(self, profiles: list[ProfileItem]) -> None:
        self.profiles = profiles
        save_profiles(self.profiles)
        self.tray_manager.set_profiles(self.profiles)

    def _on_run_profile(self, profile_id: str) -> None:
        prof = next((p for p in self.profiles if p.id == profile_id), None)
        if not prof:
            return
        self.process_manager.run_profile(prof, {t.id: t for t in self.tools})

    def _on_profile_finished(self, _profile_id: str, _ok: bool, message: str) -> None:
        self.notifications.notify_task_complete("Unified Tool Launcher", message)

    def _on_settings_changed(self, settings: AppSettings) -> None:
        prev_glass = (self.settings.glass_enabled, self.settings.glass_opacity)
        self.settings = settings
        self._settings_save_timer.start()
        self.process_manager.set_poll_interval(settings.poll_interval_ms)
        hub = self._views.get("system_hub")
        if hub is not None and hasattr(hub, "set_poll_interval"):
            hub.set_poll_interval(settings.poll_interval_ms)
        self._configure_github_timer()
        if (settings.glass_enabled, settings.glass_opacity) != prev_glass:
            self.apply_theme(self.active_theme)

    def _dismiss_data_banner(self) -> None:
        self._data_banner_dismissed = True
        self.data_banner.hide()

    def _refresh_data_dir_ui(self) -> None:
        info = get_data_dir_info()
        mode = str(info["mode"])
        if info["portable_exists"] and mode == "portable":
            self.data_dir_btn.setText("📁 data\\")
            self.data_dir_btn.setToolTip(f"Портативный режим: {info['current_dir']}")
            self.data_banner.hide()
        elif mode == "custom":
            self.data_dir_btn.setText("📁 Своя data")
            self.data_dir_btn.setToolTip(f"Пользовательская папка данных: {info['current_dir']}")
            self.data_banner.hide()
        elif mode == "env":
            self.data_dir_btn.setText("📁 data\\")
            self.data_dir_btn.setToolTip(f"Папка данных (UTL_DATA_DIR): {info['current_dir']}")
            self.data_banner.hide()
        else:
            self.data_dir_btn.setText("⚠ Нет data\\")
            self.data_dir_btn.setToolTip(
                f"Рядом с лаунчером нет папки data\\. Сейчас используется: {info['current_dir']}"
            )
            self.data_banner_lbl.setText(
                f"⚠ Рядом с лаунчером не найдена папка data\\ — сейчас данные хранятся в {info['current_dir']}."
            )
            self.btn_banner_create_data.setEnabled(bool(info["portable_writable"]))
            if not self._data_banner_dismissed:
                self.data_banner.show()

    def _open_data_dir_dialog(self) -> None:
        from src.ui.data_dir_dialog import DataDirDialog

        dlg = DataDirDialog(self)
        dlg.exec()
        self._refresh_data_dir_ui()
        if dlg.data_dir_changed:
            self._on_data_imported()

    def _quick_create_portable_data(self) -> None:
        info = get_data_dir_info()
        ok, msg, _portable = create_portable_data_dir(migrate_from=info["current_dir"])
        if ok:
            self._refresh_data_dir_ui()
            self._on_data_imported()
            QMessageBox.information(self, "Папка data\\", msg)
        else:
            QMessageBox.warning(self, "Папка data\\", msg)

    def _quick_pick_custom_data(self) -> None:
        info = get_data_dir_info()
        cur_dir: Path = info["current_dir"]
        folder = QFileDialog.getExistingDirectory(self, "Выберите папку для хранения данных лаунчера", str(cur_dir))
        if not folder:
            return
        dest = Path(folder)
        ok, msg = set_custom_data_dir(dest)
        if not ok:
            QMessageBox.warning(self, "Папка данных", msg)
            return
        copied = copy_user_data(cur_dir, dest)
        self._refresh_data_dir_ui()
        self._on_data_imported()
        extra = f"\nПеренесено файлов конфигурации: {copied}." if copied > 0 else ""
        QMessageBox.information(self, "Папка данных", f"{msg}{extra}")

    def _relaunch_as_admin(self) -> None:
        if is_admin():
            QMessageBox.information(self, "Права администратора", "Лаунчер уже запущен от имени администратора.")
            return
        ok, msg = relaunch_as_admin()
        if ok:
            self._quit_app()
        else:
            QMessageBox.warning(self, "Перезапуск от имени администратора", msg)

    def _dismiss_launcher_update_banner(self) -> None:
        self._launcher_update_banner_dismissed = True
        self.launcher_update_banner.hide()

    def _on_header_launcher_update_clicked(self) -> None:
        res = self._launcher_latest_result
        if (
            res is not None
            and res.update_available
            and not self._launcher_check_running
            and not self._launcher_download_running
        ):
            self._prompt_install_launcher_update(res)
            return
        self.check_launcher_update(manual=True)

    def _install_found_launcher_update(self) -> None:
        res = self._launcher_latest_result
        if res is not None and res.update_available:
            self._prompt_install_launcher_update(res)
        else:
            self.check_launcher_update(manual=True)

    def check_launcher_update(self, manual: bool = False) -> None:
        if self._force_quit or self._launcher_check_running or self._launcher_download_running:
            return
        self._launcher_check_running = True
        self.launcher_update_btn.setEnabled(False)
        self.launcher_update_btn.setText("⟳ Проверка…")
        sv = self._views.get("settings")
        if sv is not None and hasattr(sv, "set_launcher_update_state"):
            sv.set_launcher_update_state("checking", "Загрузка catalog.json...")

        catalog_client = self._make_catalog_client()

        def _worker() -> None:
            res = check_launcher_catalog_update(
                catalog_client,
                current_version=APP_VERSION,
                force_refresh=manual,
            )
            self.launcher_update_check_done.emit(res, manual)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_launcher_update_check_done(self, res: object, manual: bool) -> None:
        self._launcher_check_running = False
        if self._force_quit:
            return
        assert isinstance(res, LauncherUpdateCheckResult)
        if res.etag:
            self._launcher_release_etag = res.etag
        self._launcher_latest_result = res

        sv = self._views.get("settings")
        self.launcher_update_btn.setEnabled(True)

        if res.error:
            _log.warning("Launcher update check failed: %s", res.error)
            self.launcher_update_btn.setObjectName("")
            self.launcher_update_btn.style().unpolish(self.launcher_update_btn)
            self.launcher_update_btn.style().polish(self.launcher_update_btn)
            self.launcher_update_btn.setText("⚠ Офлайн")
            self.launcher_update_btn.setToolTip(res.error)
            if sv is not None and hasattr(sv, "set_launcher_update_state"):
                sv.set_launcher_update_state("error", f"Не удалось обновить каталог: {res.error}", result=res)
            QTimer.singleShot(
                5000,
                lambda: self.launcher_update_btn.setText(tr("header.check_launcher_update"))
                if not self._launcher_check_running and not self._launcher_download_running
                else None,
            )
            return

        if res.is_stale_cache and res.cache_warning:
            self.launcher_update_btn.setToolTip(res.cache_warning)
        else:
            self.launcher_update_btn.setToolTip(
                "Проверить обновление лаунчера из catalog.json (без токенов и лимитов API)"
            )

        if res.update_available:
            self.launcher_update_btn.setObjectName("AccentBtn")
            self.launcher_update_btn.style().unpolish(self.launcher_update_btn)
            self.launcher_update_btn.style().polish(self.launcher_update_btn)
            self.launcher_update_btn.setText(f"⬆ {res.latest_version}")
            banner_txt = (
                f"⬆ Доступна новая версия Unified Tool Launcher {res.latest_version} (текущая v{APP_VERSION})."
            )
            if res.is_stale_cache:
                banner_txt += " (из кэша)"
            self.launcher_update_banner_lbl.setText(banner_txt)
            if not self._launcher_update_banner_dismissed:
                self.launcher_update_banner.show()
            if sv is not None and hasattr(sv, "set_launcher_update_state"):
                sv.set_launcher_update_state(
                    "available",
                    f"Доступна новая версия {res.latest_version} (текущая v{APP_VERSION}).",
                    result=res,
                )
            if manual:
                self._prompt_install_launcher_update(res)
            else:
                self.tray_manager.notify(
                    "Unified Tool Launcher",
                    f"Доступна новая версия: {res.latest_version} (сейчас v{APP_VERSION}).",
                )
            return

        # Up to date (never show blocking modal on stale cache)
        self.launcher_update_banner.hide()
        self.launcher_update_btn.setObjectName("")
        self.launcher_update_btn.style().unpolish(self.launcher_update_btn)
        self.launcher_update_btn.style().polish(self.launcher_update_btn)
        self.launcher_update_btn.setText(f"✓ v{APP_VERSION} (кэш)" if res.is_stale_cache else f"✓ v{APP_VERSION}")
        QTimer.singleShot(
            4500,
            lambda: self.launcher_update_btn.setText(tr("header.check_launcher_update"))
            if not self._launcher_check_running
            and not self._launcher_download_running
            and not (self._launcher_latest_result and self._launcher_latest_result.update_available)
            else None,
        )
        if sv is not None and hasattr(sv, "set_launcher_update_state"):
            status_msg = (
                f"Показана кэшированная версия каталога (установлена v{APP_VERSION})."
                if res.is_stale_cache
                else f"Установлена актуальная версия (v{APP_VERSION})."
            )
            sv.set_launcher_update_state("up_to_date", status_msg, result=res)
        if manual and not res.is_stale_cache:
            QMessageBox.information(
                self,
                "Обновление лаунчера",
                f"У вас установлена актуальная версия Unified Tool Launcher (v{APP_VERSION}).",
            )

    def _prompt_install_selected_launcher_release(self, launcher_rel: object) -> None:
        assert isinstance(launcher_rel, CatalogLauncherRelease)
        ver = launcher_rel.version
        sha_short = f"{launcher_rel.sha256[:16]}…" if launcher_rel.sha256 else "не указан"
        notes = f"\n\nОписание:\n{launcher_rel.notes}" if launcher_rel.notes else ""
        if not is_frozen():
            QMessageBox.information(
                self,
                "Установка версии лаунчера",
                f"Выбрана версия: {ver} ({launcher_rel.channel})\nSHA-256: {sha_short}{notes}\n\n"
                "Автоматическая замена .exe доступна только в собранном UnifiedToolLauncher.exe.",
            )
            return
        ans = QMessageBox.question(
            self,
            "Установка выбранной версии",
            f"Скачать и установить Unified Tool Launcher {ver} ({launcher_rel.channel})?\n"
            f"Текущая версия: v{APP_VERSION}\nSHA-256: {sha_short}{notes}\n\n"
            "Текущий .exe сохранится локально для быстрого офлайн-отката.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if self._launcher_download_running:
            return
        self._launcher_download_running = True
        self.launcher_update_btn.setEnabled(False)
        self.launcher_update_btn.setText("⬇ 0%")
        sv = self._views.get("settings")
        if sv is not None and hasattr(sv, "set_launcher_update_state"):
            sv.set_launcher_update_state("downloading", f"Загрузка {ver}...", progress=0)
        catalog_client = self._make_catalog_client()

        def _worker() -> None:
            def _prog(done: int, total: int, _msg: str) -> None:
                pct = int((done * 100) / total) if total > 0 else 0
                self.launcher_update_download_progress.emit(pct, f"Загрузка {ver}: {pct}%")

            ok, exe_path, info, err = download_launcher_catalog_release(
                launcher_rel,
                catalog_client,
                progress_cb=_prog,
            )
            self.launcher_update_download_done.emit(ok, exe_path, info, err)

        threading.Thread(target=_worker, daemon=True).start()

    def _prompt_install_launcher_update(self, res: LauncherUpdateCheckResult) -> None:
        rel = res.release
        html_url = str(getattr(rel, "html_url", "") or f"{LAUNCHER_GITHUB_REPO_URL}/releases")
        asset = res.setup_asset if res.setup_asset is not None else res.exe_asset
        size_line = ""
        if asset is not None and getattr(asset, "size", 0) > 0:
            size_line = f"\nРазмер файла: {asset.size / (1024 * 1024):.1f} МБ"
        kind_line = (
            "\nСпособ обновления: установщик Setup.exe (тихое обновление с сохранением data\\)"
            if res.setup_asset is not None
            else "\nСпособ обновления: прямая замена UnifiedToolLauncher.exe"
        )
        body = str(getattr(rel, "body", "") or "").strip()
        notes_part = ""
        if body:
            snippet = "\n".join(body.splitlines()[:8]).strip()
            if len(snippet) > 450:
                snippet = snippet[:447] + "…"
            notes_part = f"\n\nИзменения:\n{snippet}"

        can_auto_install = is_frozen() and asset is not None
        box = QMessageBox(self)
        box.setWindowTitle("Доступно обновление лаунчера")
        box.setIcon(QMessageBox.Icon.Information)
        text = (
            f"Доступна новая версия Unified Tool Launcher: {res.latest_version}\n"
            f"Текущая версия: v{APP_VERSION}{size_line}{kind_line}{notes_part}"
        )
        if not is_frozen():
            text += "\n\nАвтоматическое обновление доступно только в собранной версии (сейчас запуск из исходников)."
        elif asset is None:
            text += "\n\nВ релизе не найден файл UnifiedToolLauncher_Setup.exe или UnifiedToolLauncher.exe."
        box.setText(text)

        btn_install = box.addButton("Скачать и обновить", QMessageBox.ButtonRole.AcceptRole) if can_auto_install else None
        btn_open = box.addButton("Открыть на GitHub", QMessageBox.ButtonRole.ActionRole)
        box.addButton("Позже", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if btn_install is not None and clicked is btn_install:
            self._start_launcher_update_download(res)
        elif clicked is btn_open:
            webbrowser.open(html_url)

    def _start_launcher_update_download(self, res: LauncherUpdateCheckResult) -> None:
        if self._launcher_download_running or res.release is None or (res.exe_asset is None and res.setup_asset is None):
            return
        self._launcher_download_running = True
        self.launcher_update_btn.setEnabled(False)
        self.launcher_update_btn.setText("⬇ 0%")
        sv = self._views.get("settings")
        if sv is not None and hasattr(sv, "set_launcher_update_state"):
            sv.set_launcher_update_state(
                "downloading",
                f"Загрузка {res.latest_version}...",
                result=res,
                progress=0,
            )

        catalog_client = self._make_catalog_client()
        cat_rel = CatalogLauncherRelease(
            version=res.latest_version,
            url=str(getattr(res.exe_asset, "download_url", "") or "") if res.exe_asset is not None else "",
            sha256=res.expected_sha256,
            size=int(getattr(res.exe_asset, "size", 0) or 0) if res.exe_asset is not None else 0,
            installer_url=str(getattr(res.setup_asset, "download_url", "") or "") if res.setup_asset is not None else "",
            installer_sha256=res.expected_setup_sha256,
            installer_size=int(getattr(res.setup_asset, "size", 0) or 0) if res.setup_asset is not None else 0,
        )

        def _worker() -> None:
            def _prog(done: int, total: int, _msg: str) -> None:
                pct = int((done * 100) / total) if total > 0 else 0
                self.launcher_update_download_progress.emit(pct, f"Загрузка {res.latest_version}: {pct}%")

            ok, exe_path, info, err = download_launcher_catalog_release(
                cat_rel,
                catalog_client,
                progress_cb=_prog,
            )
            self.launcher_update_download_done.emit(ok, exe_path, info, err)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_launcher_update_download_progress(self, pct: int, msg: str) -> None:
        if self._force_quit:
            return
        pct_clamped = max(0, min(100, int(pct)))
        self.launcher_update_btn.setText(f"⬇ {pct_clamped}%")
        sv = self._views.get("settings")
        if sv is not None and hasattr(sv, "set_launcher_update_state"):
            sv.set_launcher_update_state("downloading", msg, result=self._launcher_latest_result, progress=pct_clamped)

    def _on_launcher_update_download_done(self, ok: bool, exe_path: object, info: object, err: str) -> None:
        self._launcher_download_running = False
        if self._force_quit:
            return
        self.launcher_update_btn.setEnabled(True)
        res = self._launcher_latest_result
        sv = self._views.get("settings")
        if not ok or exe_path is None:
            label = f"⬆ {res.latest_version}" if (res and res.update_available) else tr("header.check_launcher_update")
            self.launcher_update_btn.setText(label)
            if sv is not None and hasattr(sv, "set_launcher_update_state"):
                sv.set_launcher_update_state("error", f"Ошибка загрузки обновления: {err}", result=res)
            QMessageBox.warning(self, "Обновление лаунчера", f"Не удалось скачать обновление:\n{err}")
            return

        sha = getattr(info, "sha256", "") if info is not None else ""
        ver_str = res.latest_version if res else ""
        self.launcher_update_btn.setText(f"⬆ {ver_str}" if ver_str else tr("header.check_launcher_update"))
        if sv is not None and hasattr(sv, "set_launcher_update_state"):
            sv.set_launcher_update_state(
                "available",
                f"Файл {Path(exe_path).name} загружен и проверен (SHA-256).",
                result=res,
            )
        use_installer = is_installer_path(exe_path)
        if use_installer:
            prompt_text = (
                f"Установщик обновления {ver_str} загружен и проверен.\n"
                f"SHA-256: {sha}\n\n"
                "Запустить тихое обновление через установщик?\n"
                "Пользовательские настройки, темы и скрипты сохранятся и будут предварительно скопированы в data\\backups\\."
            )
        else:
            prompt_text = (
                f"Обновление {ver_str} загружено и проверено.\n"
                f"SHA-256: {sha}\n\n"
                "Заменить текущий .exe и перезапустить лаунчер?\nПредыдущая версия сохранится как .exe.bak."
            )
        ans = QMessageBox.question(
            self,
            "Установка обновления",
            prompt_text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        if use_installer:
            launched, msg = launch_installer_self_update(exe_path)
        else:
            launched, msg = launch_offline_self_update(exe_path, is_rollback=False)
        if launched:
            QMessageBox.information(self, "Обновление лаунчера", msg)
            self._quit_app()
        else:
            QMessageBox.warning(self, "Обновление лаунчера", msg)

    def _on_data_imported(self) -> None:
        self.settings = load_settings()
        self.tools = load_tools()
        self.profiles = load_profiles()
        self.theme_engine.reload()
        base = self.theme_engine.get_theme(self.settings.active_theme_id)
        self.active_theme = (
            self.theme_engine.apply_overrides(base, self.settings.custom_theme)
            if self.settings.custom_theme
            else base
        )
        set_language(self.settings.language)
        self.sidebar.set_categories(self.settings.categories)
        self.sidebar.set_cat_height(self.settings.sidebar_cat_height)
        self.sidebar.set_disabled_sections(self.settings.disabled_sections, emit_fallback=True)
        self.sidebar.retranslate()
        self.tray_manager.set_disabled_sections(self.settings.disabled_sections)
        self.tray_manager.set_profiles(self.profiles)
        sv = self._views.get("settings")
        if sv is not None and hasattr(sv, "sync_disabled_sections"):
            sv.sync_disabled_sections(self.settings.disabled_sections)
        self.scheduler.start()
        pv = self._views.get("profiles")
        if pv is not None and hasattr(pv, "set_data"):
            pv.set_data(self.profiles, self.tools)
        self.apply_theme(self.active_theme)
        self._rebuild_cards()
        self._configure_github_timer()

    def _on_language_changed(self, lang: str) -> None:
        set_language(lang)
        self.sidebar.retranslate()
        self.palette_btn.setText(tr("header.command_palette"))
        if not self._launcher_check_running and not self._launcher_download_running and not (
            self._launcher_latest_result and self._launcher_latest_result.update_available
        ):
            self.launcher_update_btn.setText(tr("header.check_launcher_update"))
        sv = self._views.get("settings")
        if sv is not None and hasattr(sv, "retranslate"):
            sv.retranslate()
        if self.stack.currentWidget() is self.grid_page:
            title, sub = self._category_page_header(self._current_category)
            self.page_title.setText(title)
            self.page_subtitle.setText(sub)

    def _on_hotkey_changed(self, enabled: bool, spec: str) -> None:
        if enabled:
            ok, msg = self.hotkey_manager.register(spec)
            if not ok:
                QMessageBox.warning(self, "Горячая клавиша", msg)
        else:
            self.hotkey_manager.unregister()

    # ---- tray & close behavior ----
    def _restore_from_tray(self) -> None:
        self.restore_and_activate()

    def _stop_all(self) -> None:
        self.process_manager.stop_all_tools(self.tools)

    def _cleanup_all_services(self) -> None:
        self._gh_timer.stop()
        self._launcher_startup_timer.stop()
        if hasattr(self, "_telemetry_timer"):
            self._telemetry_timer.stop()
        self.scheduler.stop()
        self.hotkey_manager.unregister()
        if self._settings_save_timer.isActive():
            self._settings_save_timer.stop()
            save_settings(self.settings)
        for view in self._views.values():
            if hasattr(view, "cleanup"):
                try:
                    view.cleanup()
                except Exception:
                    pass
        self.process_manager.stop_monitoring()
        self.tray_manager.hide()
        QThreadPool.globalInstance().waitForDone(1000)

    def _stop_all_and_exit(self) -> None:
        self._force_quit = True
        self._cleanup_all_services()
        app = QApplication.instance()

        def _done() -> None:
            if app is not None:
                QMetaObject.invokeMethod(app, "quit", Qt.ConnectionType.QueuedConnection)

        self.process_manager.stop_all_tools(self.tools, on_done=_done)

    def _quit_app(self) -> None:
        self._force_quit = True
        self._cleanup_all_services()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            minimized = bool(self.isMinimized())
            self.process_manager.set_background_mode(minimized or not self.isVisible())
            hub = self._views.get("system_hub")
            if hub is not None and hasattr(hub, "set_window_active"):
                hub.set_window_active(not minimized and self.isVisible())

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._force_quit:
            self._cleanup_all_services()
            super().closeEvent(event)
            return

        if self.settings.minimize_to_tray_on_close and self.tray_manager.tray.isVisible():
            event.ignore()
            self.popover.close_popover(immediate=True)
            self.hide()
            self.process_manager.set_background_mode(True)
            self.tray_manager.notify("Unified Tool Launcher", "Лаунчер свёрнут в системный трей.")
            return

        has_running = any(
            self.process_manager.get_status(t.id) in (ToolStatus.RUNNING, ToolStatus.STARTING)
            for t in self.tools
        )
        if event.spontaneous() and not has_running:
            self._quit_app()
            event.accept()
            return

        event.ignore()
        from src.ui.dialogs import CloseChoiceDialog

        tray_ok = self.tray_manager.tray.isVisible()
        dlg = CloseChoiceDialog(tray_available=tray_ok, parent=self)
        dlg.exec()
        if dlg.choice == "quit_only":
            self._quit_app()
        elif dlg.choice == "stop_all_and_quit":
            self._stop_all_and_exit()
        elif dlg.choice == "tray":
            self.popover.close_popover(immediate=True)
            self.hide()
            self.process_manager.set_background_mode(True)
            self.tray_manager.notify("Unified Tool Launcher", "Лаунчер свёрнут в системный трей.")

    def _apply_native_taskbar_icon(self) -> None:
        hwnd = int(self.winId())
        allow_activate_message(hwnd)
        self._win_icon_applied = set_window_taskbar_icon(
            hwnd, get_resource_path("assets/app.ico")
        )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.process_manager.set_background_mode(False)
        if not self._win_icon_applied:
            self._apply_native_taskbar_icon()
            QTimer.singleShot(0, self._apply_native_taskbar_icon)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "popover") and self.popover.isVisible():
            self.popover.close_popover()
