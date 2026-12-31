"""Left navigation sidebar with editable category filters and scrollable management sections."""

from __future__ import annotations

from PyQt6.QtCore import QPoint, QRectF, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.i18n import tr
from src.models import (
    MANAGEMENT_SECTIONS,
    TOGGLEABLE_SECTION_IDS,
    CategoryItem,
    default_categories,
)

SECTION_ITEMS: list[tuple[str, str]] = [
    *MANAGEMENT_SECTIONS,
    ("settings", "nav.settings"),
]

PRIMARY_SECTION_IDS: tuple[str, ...] = (
    "profiles",
    "sys_monitor",
    "startup",
    "software",
    "net_diag",
    "logs",
)
EXTRA_SECTION_IDS: tuple[str, ...] = (
    "disk_health",
    "disk_sweep",
    "scheduler",
    "journal",
)


def _make_nav_icon(key: str, color_hex: str = "#8A94A6") -> QIcon:
    """Draw a crisp 14x14 monochrome vector icon for sidebar items."""
    size = 16
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color_hex))
    pen.setWidthF(1.35)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if key == "all":
        for x, y in ((2.5, 2.5), (9.0, 2.5), (2.5, 9.0), (9.0, 9.0)):
            p.drawRoundedRect(QRectF(x, y, 4.5, 4.5), 1.0, 1.0)
    elif key == "dpi":
        p.drawLine(8, 2, 3, 4)
        p.drawLine(3, 4, 3, 8)
        p.drawLine(3, 8, 8, 14)
        p.drawLine(8, 14, 13, 8)
        p.drawLine(13, 8, 13, 4)
        p.drawLine(13, 4, 8, 2)
    elif key == "apps":
        p.drawRoundedRect(QRectF(2.5, 3.0, 11.0, 10.0), 1.8, 1.8)
        p.drawLine(3, 6, 13, 6)
    elif key == "games":
        p.drawRoundedRect(QRectF(2.0, 4.5, 12.0, 7.5), 3.2, 3.2)
        p.drawLine(5, 7, 5, 10)
        p.drawLine(4, 8, 7, 8)
        p.drawPoint(10, 7)
        p.drawPoint(12, 9)
    elif key == "profiles":
        p.drawLine(3, 4, 13, 4)
        p.drawLine(3, 8, 13, 8)
        p.drawLine(3, 12, 13, 12)
        p.drawEllipse(QRectF(4.5, 3.0, 2.5, 2.5))
        p.drawEllipse(QRectF(9.5, 6.8, 2.5, 2.5))
    elif key == "sys_monitor":
        p.drawLine(2, 8, 5, 8)
        p.drawLine(5, 8, 7, 3)
        p.drawLine(7, 3, 9, 13)
        p.drawLine(9, 13, 11, 8)
        p.drawLine(11, 8, 14, 8)
    elif key == "startup":
        p.drawLine(8, 2, 8, 8)
        p.drawArc(QRectF(3.0, 3.8, 10.0, 10.0), 130 * 16, 280 * 16)
    elif key == "software":
        p.drawLine(8, 2, 8, 10)
        p.drawLine(5, 7, 8, 10)
        p.drawLine(11, 7, 8, 10)
        p.drawLine(3, 13, 13, 13)
    elif key == "net_diag":
        p.drawEllipse(QRectF(2.5, 2.5, 11.0, 11.0))
        p.drawLine(3, 8, 13, 8)
        p.drawEllipse(QRectF(5.6, 2.5, 4.8, 11.0))
    elif key == "logs":
        p.drawLine(3, 5, 6, 8)
        p.drawLine(6, 8, 3, 11)
        p.drawLine(8, 11, 13, 11)
    elif key in ("disk_health", "disk_sweep"):
        p.drawRoundedRect(QRectF(2.5, 3.5, 11.0, 9.0), 1.8, 1.8)
        p.drawLine(3, 9, 13, 9)
        p.drawPoint(5, 11)
    elif key == "scheduler":
        p.drawEllipse(QRectF(2.5, 2.5, 11.0, 11.0))
        p.drawLine(8, 5, 8, 8)
        p.drawLine(8, 8, 11, 10)
    elif key == "journal":
        p.drawRoundedRect(QRectF(3.5, 2.5, 9.0, 11.0), 1.4, 1.4)
        p.drawLine(6, 6, 10, 6)
        p.drawLine(6, 8, 10, 8)
        p.drawLine(6, 11, 9, 11)
    elif key == "settings":
        p.drawEllipse(QRectF(5.5, 5.5, 5.0, 5.0))
        p.drawEllipse(QRectF(2.6, 2.6, 10.8, 10.8))
    else:
        p.drawRoundedRect(QRectF(2.5, 4.2, 11.0, 8.6), 1.5, 1.5)
        p.drawLine(3, 4, 5, 4)
        p.drawLine(5, 4, 7, 3)
        p.drawLine(7, 3, 3, 4)

    p.end()
    return QIcon(pix)


class Sidebar(QFrame):
    nav_changed = pyqtSignal(str)                  # category id or section id
    add_category_requested = pyqtSignal()
    manage_categories_requested = pyqtSignal()
    edit_category_requested = pyqtSignal(str)      # category_id
    delete_category_requested = pyqtSignal(str)    # category_id
    move_category_requested = pyqtSignal(str, int) # category_id, delta (-1 or +1)
    section_toggled = pyqtSignal(str, bool)        # section_id, enabled
    all_sections_toggled = pyqtSignal(bool)        # True=enable all, False=disable all
    manage_sections_requested = pyqtSignal()       # open Settings -> sections tab
    stop_all_requested = pyqtSignal()              # stop all running tools

    def __init__(
        self,
        categories: list[CategoryItem] | None = None,
        parent: QWidget | None = None,
        *,
        disabled_sections: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(228)
        self._categories: list[CategoryItem] = []
        self._category_buttons: dict[str, QPushButton] = {}
        self._section_buttons: dict[str, QPushButton] = {}
        self._buttons: dict[str, QPushButton] = {}
        self._disabled_sections: set[str] = set()
        self._current_key = "all"
        self._last_running = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 16, 12, 14)
        layout.setSpacing(6)

        cat_header = QHBoxLayout()
        cat_header.setContentsMargins(0, 0, 0, 0)
        cat_header.setSpacing(2)

        self.cat_label = QLabel(tr("sidebar.categories"))
        self.cat_label.setStyleSheet(
            "font-size: 10px; font-weight: 700; letter-spacing: 1px; padding-left: 10px; opacity: 0.65;"
        )
        cat_header.addWidget(self.cat_label)
        cat_header.addStretch(1)

        self.add_cat_btn = QPushButton("+")
        self.add_cat_btn.setObjectName("SidebarHeaderBtn")
        self.add_cat_btn.setToolTip("Добавить категорию")
        self.add_cat_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_cat_btn.clicked.connect(self.add_category_requested.emit)
        cat_header.addWidget(self.add_cat_btn)

        self.manage_cat_btn = QPushButton("✎")
        self.manage_cat_btn.setObjectName("SidebarHeaderBtn")
        self.manage_cat_btn.setToolTip("Управление категориями")
        self.manage_cat_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.manage_cat_btn.clicked.connect(self.manage_categories_requested.emit)
        cat_header.addWidget(self.manage_cat_btn)

        layout.addLayout(cat_header)
        layout.addSpacing(2)

        # Scrollable category list
        self._cat_scroll = QScrollArea(self)
        self._cat_scroll.setWidgetResizable(True)
        self._cat_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._cat_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._cat_scroll.viewport().setAutoFillBackground(False)
        self._cat_scroll.viewport().setStyleSheet("background: transparent;")
        self._cat_scroll.setMaximumHeight(220)

        self._cat_container = QWidget(self._cat_scroll)
        self._cat_container.setStyleSheet("background: transparent;")
        self._cat_layout = QVBoxLayout(self._cat_container)
        self._cat_layout.setContentsMargins(0, 0, 0, 0)
        self._cat_layout.setSpacing(4)
        self._cat_scroll.setWidget(self._cat_container)
        layout.addWidget(self._cat_scroll, 1)

        divider = QFrame()
        divider.setObjectName("SidebarDivider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)
        layout.addSpacing(4)

        sys_header = QHBoxLayout()
        sys_header.setContentsMargins(0, 0, 0, 0)
        sys_header.setSpacing(2)

        self.sys_label = QLabel(tr("sidebar.management"))
        self.sys_label.setStyleSheet(
            "font-size: 10px; font-weight: 700; letter-spacing: 1px; padding-left: 10px; opacity: 0.65;"
        )
        self.sys_label.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.sys_label.customContextMenuRequested.connect(
            lambda pos: self._show_section_context_menu(None, self.sys_label, pos)
        )
        sys_header.addWidget(self.sys_label)
        sys_header.addStretch(1)

        self.manage_sec_btn = QPushButton("⚙")
        self.manage_sec_btn.setObjectName("SidebarHeaderBtn")
        self.manage_sec_btn.setToolTip(tr("sidebar.manage_sections_tip"))
        self.manage_sec_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.manage_sec_btn.clicked.connect(
            lambda _c=False: self._show_section_context_menu(
                None,
                self.manage_sec_btn,
                self.manage_sec_btn.rect().bottomLeft(),
            )
        )
        sys_header.addWidget(self.manage_sec_btn)
        layout.addLayout(sys_header)

        # Scrollable management section list so small screens never clip items
        self._sec_scroll = QScrollArea(self)
        self._sec_scroll.setWidgetResizable(True)
        self._sec_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._sec_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._sec_scroll.viewport().setAutoFillBackground(False)
        self._sec_scroll.viewport().setStyleSheet("background: transparent;")
        self._sec_scroll.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._sec_scroll.customContextMenuRequested.connect(
            lambda pos: self._show_section_context_menu(None, self._sec_scroll, pos)
        )
        sec_container = QWidget(self._sec_scroll)
        sec_container.setStyleSheet("background: transparent;")
        sec_container.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        sec_container.customContextMenuRequested.connect(
            lambda pos, w=sec_container: self._show_section_context_menu(None, w, pos)
        )
        sec_layout = QVBoxLayout(sec_container)
        sec_layout.setContentsMargins(0, 0, 0, 0)
        sec_layout.setSpacing(4)

        self._extra_expanded = False
        self._extra_container = QWidget(sec_container)
        self._extra_container.setStyleSheet("background: transparent;")
        extra_layout = QVBoxLayout(self._extra_container)
        extra_layout.setContentsMargins(8, 0, 0, 0)
        extra_layout.setSpacing(4)

        label_map = dict(MANAGEMENT_SECTIONS)
        primary_ordered = [k for k in PRIMARY_SECTION_IDS if k in label_map]
        extra_ordered = [k for k in EXTRA_SECTION_IDS if k in label_map]
        # Any future section not explicitly placed goes into primary list
        for k, _lk in MANAGEMENT_SECTIONS:
            if k not in primary_ordered and k not in extra_ordered:
                primary_ordered.append(k)

        for key in primary_ordered:
            btn = self._make_btn(key, tr(label_map[key]))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            target = key if key in TOGGLEABLE_SECTION_IDS else None
            btn.customContextMenuRequested.connect(
                lambda pos, k=target, b=btn: self._show_section_context_menu(k, b, pos)
            )
            self._section_buttons[key] = btn
            self._buttons[key] = btn
            sec_layout.addWidget(btn)

        self.extra_toggle_btn = QPushButton("")
        self.extra_toggle_btn.setObjectName("SidebarMoreBtn")
        self.extra_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.extra_toggle_btn.clicked.connect(self._toggle_extra_sections)
        sec_layout.addWidget(self.extra_toggle_btn)

        for key in extra_ordered:
            btn = self._make_btn(key, tr(label_map[key]))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            target = key if key in TOGGLEABLE_SECTION_IDS else None
            btn.customContextMenuRequested.connect(
                lambda pos, k=target, b=btn: self._show_section_context_menu(k, b, pos)
            )
            self._section_buttons[key] = btn
            self._buttons[key] = btn
            extra_layout.addWidget(btn)

        self._extra_container.setVisible(False)
        sec_layout.addWidget(self._extra_container)
        sec_layout.addStretch(1)
        self._sec_scroll.setWidget(sec_container)
        layout.addWidget(self._sec_scroll, 2)

        pinned_divider = QFrame()
        pinned_divider.setObjectName("SidebarDivider")
        pinned_divider.setFixedHeight(1)
        layout.addWidget(pinned_divider)

        # Pinned Settings button at bottom
        settings_btn = self._make_btn("settings", tr("nav.settings"))
        settings_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        settings_btn.customContextMenuRequested.connect(
            lambda pos, b=settings_btn: self._show_section_context_menu(None, b, pos)
        )
        self._section_buttons["settings"] = settings_btn
        self._buttons["settings"] = settings_btn
        layout.addWidget(settings_btn)

        # Compact status summary card with quick Stop All button
        status_card = QFrame(self)
        status_card.setObjectName("SidebarStatusCard")
        sc_layout = QHBoxLayout(status_card)
        sc_layout.setContentsMargins(10, 7, 8, 7)
        sc_layout.setSpacing(6)

        self._status_dot = QLabel("●")
        self._status_dot.setStyleSheet("font-size: 10px; color: #596173;")
        sc_layout.addWidget(self._status_dot)

        self.status_summary = QLabel(tr("sidebar.active", count=0))
        self.status_summary.setObjectName("PageSubtitle")
        sc_layout.addWidget(self.status_summary, 1)

        self.stop_all_btn = QPushButton("Стоп всё")
        self.stop_all_btn.setObjectName("SidebarStopAllBtn")
        self.stop_all_btn.setToolTip("Остановить все запущенные инструменты")
        self.stop_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_all_btn.setVisible(False)
        self.stop_all_btn.clicked.connect(self.stop_all_requested.emit)
        sc_layout.addWidget(self.stop_all_btn)

        layout.addWidget(status_card)

        self.set_categories(categories if categories else default_categories())
        self.set_disabled_sections(disabled_sections or [])
        self.set_active("all", emit=False)

    def _toggle_extra_sections(self) -> None:
        self._extra_expanded = not self._extra_expanded
        self._extra_container.setVisible(self._extra_expanded)
        self._update_extra_toggle_label()

    def _update_extra_toggle_label(self) -> None:
        enabled_extra = sum(
            1 for k in EXTRA_SECTION_IDS
            if k in self._section_buttons and k not in self._disabled_sections
        )
        self.extra_toggle_btn.setVisible(enabled_extra > 0)
        if enabled_extra <= 0:
            self._extra_container.setVisible(False)
            return
        if self._extra_expanded:
            self.extra_toggle_btn.setText("▴ Свернуть")
        else:
            self.extra_toggle_btn.setText(f"▾ Ещё ({enabled_extra})")

    def retranslate(self) -> None:
        self.cat_label.setText(tr("sidebar.categories"))
        self.sys_label.setText(tr("sidebar.management"))
        self.manage_sec_btn.setToolTip(tr("sidebar.manage_sections_tip"))
        for key, label_key in SECTION_ITEMS:
            if key in self._section_buttons:
                self._section_buttons[key].setText(tr(label_key))
        all_btn = self._category_buttons.get("all")
        if all_btn is not None:
            all_btn.setText(tr("nav.all"))
        self.status_summary.setText(tr("sidebar.active", count=self._last_running))
        self._update_extra_toggle_label()

    def set_disabled_sections(self, disabled: list[str] | set[str], *, emit_fallback: bool = False) -> None:
        self._disabled_sections = {str(k) for k in disabled if str(k) in TOGGLEABLE_SECTION_IDS}
        for key, _label_key in MANAGEMENT_SECTIONS:
            btn = self._section_buttons.get(key)
            if btn is not None:
                btn.setVisible(key not in self._disabled_sections)
        settings_btn = self._section_buttons.get("settings")
        if settings_btn is not None:
            settings_btn.setVisible(True)
        self._update_extra_toggle_label()
        if self._current_key in self._disabled_sections:
            self.set_active("all", emit=emit_fallback)

    def _show_section_context_menu(self, target_key: str | None, anchor: QWidget, pos: QPoint) -> None:
        menu = QMenu(self)
        menu.setWindowFlags(
            menu.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint
        )
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        label_map = dict(MANAGEMENT_SECTIONS)
        if (
            target_key
            and target_key in TOGGLEABLE_SECTION_IDS
            and target_key not in self._disabled_sections
        ):
            act_hide = menu.addAction(tr("sidebar.section_disable", name=tr(label_map[target_key])))
            act_hide.triggered.connect(lambda _c=False, k=target_key: self.section_toggled.emit(k, False))
            menu.addSeparator()

        for sec_key, label_key in MANAGEMENT_SECTIONS:
            act = menu.addAction(tr(label_key))
            act.setCheckable(True)
            act.setChecked(sec_key not in self._disabled_sections)
            act.triggered.connect(lambda checked, k=sec_key: self.section_toggled.emit(k, bool(checked)))

        menu.addSeparator()
        act_all_on = menu.addAction(tr("sidebar.sections_enable_all"))
        act_all_on.setEnabled(bool(self._disabled_sections))
        act_all_on.triggered.connect(lambda _c=False: self.all_sections_toggled.emit(True))

        act_all_off = menu.addAction(tr("sidebar.sections_disable_all"))
        act_all_off.setEnabled(len(self._disabled_sections) < len(TOGGLEABLE_SECTION_IDS))
        act_all_off.triggered.connect(lambda _c=False: self.all_sections_toggled.emit(False))

        menu.addSeparator()
        act_cfg = menu.addAction(tr("sidebar.sections_open_settings"))
        act_cfg.triggered.connect(self.manage_sections_requested.emit)
        menu.exec(anchor.mapToGlobal(pos))

    def _make_btn(self, key: str, label: str) -> QPushButton:
        btn = QPushButton(label)
        btn.setObjectName("SidebarNavBtn")
        btn.setProperty("active", False)
        btn.setIcon(_make_nav_icon(key, "#8A94A6"))
        btn.setIconSize(QSize(14, 14))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _checked=False, k=key: self.set_active(k, emit=True))
        return btn

    def set_categories(self, categories: list[CategoryItem]) -> None:
        self._categories = list(categories)

        while self._cat_layout.count():
            item = self._cat_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        for k in list(self._category_buttons.keys()):
            self._buttons.pop(k, None)
        self._category_buttons.clear()

        entries: list[tuple[str, str, str]] = [("all", tr("nav.all"), "Показать все инструменты")]
        for cat in self._categories:
            entries.append((cat.id, cat.name, cat.subtitle))

        for key, label, tooltip in entries:
            btn = self._make_btn(key, label)
            if tooltip:
                btn.setToolTip(tooltip)
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, k=key, b=btn: self._show_category_context_menu(k, b, pos)
            )
            self._category_buttons[key] = btn
            self._buttons[key] = btn
            self._cat_layout.addWidget(btn)

        self._cat_layout.addStretch(1)

        if self._current_key in self._buttons:
            self.set_active(self._current_key, emit=False)
        else:
            self.set_active("all", emit=False)

    def _show_category_context_menu(self, cat_id: str, btn: QPushButton, pos: QPoint) -> None:
        menu = QMenu(self)
        menu.setWindowFlags(
            menu.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint
        )
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        if cat_id == "all":
            act_add = menu.addAction("Добавить категорию...")
            act_manage = menu.addAction("Управление категориями...")
            act_add.triggered.connect(self.add_category_requested.emit)
            act_manage.triggered.connect(self.manage_categories_requested.emit)
        else:
            idx = next((i for i, c in enumerate(self._categories) if c.id == cat_id), -1)
            act_edit = menu.addAction("Изменить...")
            act_up = menu.addAction("Переместить вверх")
            act_down = menu.addAction("Переместить вниз")
            menu.addSeparator()
            act_del = menu.addAction("Удалить категорию")

            act_up.setEnabled(idx > 0)
            act_down.setEnabled(0 <= idx < len(self._categories) - 1)
            act_del.setEnabled(len(self._categories) > 1)

            act_edit.triggered.connect(lambda _c=False, k=cat_id: self.edit_category_requested.emit(k))
            act_up.triggered.connect(lambda _c=False, k=cat_id: self.move_category_requested.emit(k, -1))
            act_down.triggered.connect(lambda _c=False, k=cat_id: self.move_category_requested.emit(k, 1))
            act_del.triggered.connect(lambda _c=False, k=cat_id: self.delete_category_requested.emit(k))

        menu.exec(btn.mapToGlobal(pos))

    def set_active(self, key: str, emit: bool = False) -> None:
        if key in EXTRA_SECTION_IDS and not self._extra_expanded and key not in self._disabled_sections:
            self._extra_expanded = True
            self._extra_container.setVisible(True)
            self._update_extra_toggle_label()
        self._current_key = key
        for k, btn in self._buttons.items():
            active = k == key
            btn.setProperty("active", active)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if emit:
            self.nav_changed.emit(key)

    def current_key(self) -> str:
        return self._current_key

    def set_running_count(self, count: int) -> None:
        self._last_running = int(count)
        self.status_summary.setText(tr("sidebar.active", count=self._last_running))
        is_running = self._last_running > 0
        self.stop_all_btn.setVisible(is_running)
        self._status_dot.setStyleSheet(
            "font-size: 10px; color: #34D399;" if is_running else "font-size: 10px; color: #596173;"
        )
