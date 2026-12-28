"""Left navigation sidebar with editable category filters and scrollable management sections."""

from __future__ import annotations

from PyQt6.QtCore import QPoint, Qt, pyqtSignal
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

    def __init__(
        self,
        categories: list[CategoryItem] | None = None,
        parent: QWidget | None = None,
        *,
        disabled_sections: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("Sidebar")
        self.setFixedWidth(240)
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
        for key, label_key in SECTION_ITEMS:
            btn = self._make_btn(key, tr(label_key))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            target = key if key in TOGGLEABLE_SECTION_IDS else None
            btn.customContextMenuRequested.connect(
                lambda pos, k=target, b=btn: self._show_section_context_menu(k, b, pos)
            )
            self._section_buttons[key] = btn
            self._buttons[key] = btn
            sec_layout.addWidget(btn)
        sec_layout.addStretch(1)
        self._sec_scroll.setWidget(sec_container)
        layout.addWidget(self._sec_scroll, 2)

        layout.addSpacing(4)
        self.status_summary = QLabel(tr("sidebar.active", count=0))
        self.status_summary.setObjectName("PageSubtitle")
        self.status_summary.setStyleSheet("padding-left: 10px;")
        layout.addWidget(self.status_summary)

        self.set_categories(categories if categories else default_categories())
        self.set_disabled_sections(disabled_sections or [])
        self.set_active("all", emit=False)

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

    def set_disabled_sections(self, disabled: list[str] | set[str], *, emit_fallback: bool = False) -> None:
        self._disabled_sections = {str(k) for k in disabled if str(k) in TOGGLEABLE_SECTION_IDS}
        for key, _label_key in MANAGEMENT_SECTIONS:
            btn = self._section_buttons.get(key)
            if btn is not None:
                btn.setVisible(key not in self._disabled_sections)
        settings_btn = self._section_buttons.get("settings")
        if settings_btn is not None:
            settings_btn.setVisible(True)
        if self._current_key in self._disabled_sections:
            self.set_active("all", emit=emit_fallback)

    def _show_section_context_menu(self, target_key: str | None, anchor: QWidget, pos: QPoint) -> None:
        menu = QMenu(self)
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
