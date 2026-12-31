"""Animated overlay dropdown popover under a ToolCard with all card actions."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import (
    QEasingCurve,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    QRect,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QKeyEvent, QPainter, QPaintEvent
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.models import STOP_MODE_CHOICES, ToolItem, ToolStatus

POPOVER_WIDTH = 270
_SHADOW_PAD = 18


class _PopoverPanelWrap(QWidget):
    """Wrapper widget that paints a soft drop shadow around the popover panel without QGraphicsDropShadowEffect."""

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        base_rect = self.rect().adjusted(_SHADOW_PAD, _SHADOW_PAD, -_SHADOW_PAD, -_SHADOW_PAD)
        layers = 12
        for i in range(1, layers + 1):
            alpha = int(round(28 * (1.0 - (i - 1) / layers) ** 1.7))
            if alpha <= 0:
                continue
            painter.setBrush(QColor(0, 0, 0, alpha))
            dy = min(6, max(1, i // 2))
            r = base_rect.adjusted(-i, -i + dy, i, i + dy)
            radius = 14.0 + i * 0.65
            painter.drawRoundedRect(r, radius, radius)
        painter.end()
        super().paintEvent(event)


class CardDropdownPopover(QWidget):
    """Overlay layer inside MainWindow hosting a smoothly animated dropdown panel under a card."""

    start_stop_clicked = pyqtSignal(str)
    restart_clicked = pyqtSignal(str)
    open_location_clicked = pyqtSignal(str)
    open_processes_clicked = pyqtSignal(str)
    script_selected = pyqtSignal(str, str)        # tool_id, new_entry_path
    manage_scripts_clicked = pyqtSignal(str)
    open_logs_clicked = pyqtSignal(str)
    launch_console_clicked = pyqtSignal(str)
    autostart_toggled = pyqtSignal(str, bool)
    stop_mode_changed = pyqtSignal(str, str)
    edit_clicked = pyqtSignal(str)
    delete_clicked = pyqtSignal(str)
    update_now_clicked = pyqtSignal(str)
    check_update_clicked = pyqtSignal(str)
    switch_version_clicked = pyqtSignal(str)
    rollback_clicked = pyqtSignal(str)
    auto_update_toggled = pyqtSignal(str, bool)
    closed = pyqtSignal(str)

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("PopoverOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.hide()

        self._tool: ToolItem | None = None
        self._status: ToolStatus = ToolStatus.STOPPED
        self._anim_group: QParallelAnimationGroup | None = None
        self._is_closing = False
        self._end_pos = QPoint(0, 0)
        self._slide_offset = 10
        self._open_up = False

        # Outer wrapper paints drop shadow and holds opacity effect (disabled when idle)
        self.panel_wrap = _PopoverPanelWrap(self)
        self.panel_wrap.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        wrap_layout = QVBoxLayout(self.panel_wrap)
        wrap_layout.setContentsMargins(_SHADOW_PAD, _SHADOW_PAD, _SHADOW_PAD, _SHADOW_PAD)
        wrap_layout.setSpacing(0)

        self._opacity = QGraphicsOpacityEffect(self.panel_wrap)
        self._opacity.setOpacity(0.0)
        self._opacity.setEnabled(False)
        self.panel_wrap.setGraphicsEffect(self._opacity)

        self.panel = QFrame(self.panel_wrap)
        self.panel.setObjectName("CardPopover")
        self.panel.setFixedWidth(POPOVER_WIDTH)
        wrap_layout.addWidget(self.panel)

        self._panel_layout = QVBoxLayout(self.panel)
        self._panel_layout.setContentsMargins(10, 10, 10, 10)
        self._panel_layout.setSpacing(4)

        # Compact header showing tool name and active entry/script
        header_box = QHBoxLayout()
        header_box.setContentsMargins(4, 2, 4, 4)
        header_box.setSpacing(8)
        self._header_dot = QLabel("●")
        self._header_dot.setStyleSheet("font-size: 10px; color: #596173;")
        header_box.addWidget(self._header_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        header_text_col = QVBoxLayout()
        header_text_col.setContentsMargins(0, 0, 0, 0)
        header_text_col.setSpacing(1)
        self.header_title = QLabel("")
        self.header_title.setObjectName("PopoverTitle")
        self.header_subtitle = QLabel("")
        self.header_subtitle.setObjectName("PopoverSubtitle")
        header_text_col.addWidget(self.header_title)
        header_text_col.addWidget(self.header_subtitle)
        header_box.addLayout(header_text_col, 1)
        self._panel_layout.addLayout(header_box)

        header_div = QFrame(self.panel)
        header_div.setObjectName("SidebarDivider")
        header_div.setFixedHeight(1)
        self._panel_layout.addWidget(header_div)

        # Primary Start/Stop + Restart row
        primary_row = QHBoxLayout()
        primary_row.setSpacing(4)
        self.btn_toggle = QPushButton("Запустить")
        self.btn_toggle.setObjectName("PopoverPrimaryBtn")
        self.btn_toggle.clicked.connect(self._on_toggle)
        primary_row.addWidget(self.btn_toggle, 1)

        self.btn_restart = QPushButton("↻ Перезапуск")
        self.btn_restart.setObjectName("PopoverActionBtn")
        self.btn_restart.setToolTip("Перезапустить инструмент")
        self.btn_restart.clicked.connect(self._on_restart)
        primary_row.addWidget(self.btn_restart)
        self._panel_layout.addLayout(primary_row)

        self.btn_location = QPushButton("Расположение файла")
        self.btn_location.setObjectName("PopoverActionBtn")
        self.btn_location.clicked.connect(self._on_location)
        self._panel_layout.addWidget(self.btn_location)

        self.btn_processes = QPushButton("Процессы")
        self.btn_processes.setObjectName("PopoverActionBtn")
        self.btn_processes.clicked.connect(self._on_processes)
        self._panel_layout.addWidget(self.btn_processes)

        # Script switcher
        self.script_box = QWidget(self.panel)
        sb_layout = QVBoxLayout(self.script_box)
        sb_layout.setContentsMargins(4, 4, 4, 2)
        sb_layout.setSpacing(3)
        sb_label = QLabel("Скрипт / конфиг:")
        sb_label.setObjectName("ToolMeta")
        sb_layout.addWidget(sb_label)
        self.script_combo = QComboBox(self.script_box)
        self.script_combo.currentIndexChanged.connect(self._on_script_changed)
        sb_layout.addWidget(self.script_combo)
        self._panel_layout.addWidget(self.script_box)

        self.btn_manage_scripts = QPushButton("Скрипты (добавить / убрать)...")
        self.btn_manage_scripts.setObjectName("PopoverActionBtn")
        self.btn_manage_scripts.clicked.connect(self._on_manage_scripts)
        self._panel_layout.addWidget(self.btn_manage_scripts)

        # Logs / Console row
        logs_row = QHBoxLayout()
        logs_row.setSpacing(4)
        self.btn_logs = QPushButton("Логи")
        self.btn_logs.setObjectName("PopoverActionBtn")
        self.btn_logs.clicked.connect(self._on_logs)
        self.btn_console = QPushButton("Консоль")
        self.btn_console.setObjectName("PopoverActionBtn")
        self.btn_console.clicked.connect(self._on_console)
        logs_row.addWidget(self.btn_logs)
        logs_row.addWidget(self.btn_console)
        self._panel_layout.addLayout(logs_row)

        divider1 = QFrame(self.panel)
        divider1.setObjectName("SidebarDivider")
        divider1.setFixedHeight(1)
        self._panel_layout.addWidget(divider1)

        # Autostart checkbox
        self.chk_autostart = QCheckBox("Автозапуск с лаунчером")
        self.chk_autostart.setStyleSheet("padding: 4px 6px; font-size: 12px;")
        self.chk_autostart.toggled.connect(self._on_autostart_toggled)
        self._panel_layout.addWidget(self.chk_autostart)

        # Stop mode
        stop_row = QVBoxLayout()
        stop_row.setContentsMargins(4, 2, 4, 4)
        stop_row.setSpacing(3)
        stop_label = QLabel("Режим остановки:")
        stop_label.setObjectName("ToolMeta")
        stop_row.addWidget(stop_label)
        self.stop_combo = QComboBox(self.panel)
        for mode_id, mode_label in STOP_MODE_CHOICES:
            self.stop_combo.addItem(mode_label, mode_id)
        self.stop_combo.currentIndexChanged.connect(self._on_stop_mode_changed)
        stop_row.addWidget(self.stop_combo)
        self._panel_layout.addLayout(stop_row)

        # GitHub Releases updater section (shown only for github_releases tools)
        self.gh_box = QWidget(self.panel)
        gh_layout = QVBoxLayout(self.gh_box)
        gh_layout.setContentsMargins(0, 2, 0, 2)
        gh_layout.setSpacing(4)

        gh_div = QFrame(self.gh_box)
        gh_div.setObjectName("SidebarDivider")
        gh_div.setFixedHeight(1)
        gh_layout.addWidget(gh_div)

        self.gh_version_label = QLabel("")
        self.gh_version_label.setObjectName("ToolMeta")
        self.gh_version_label.setStyleSheet("padding: 2px 6px;")
        self.gh_version_label.setWordWrap(True)
        gh_layout.addWidget(self.gh_version_label)

        self.btn_gh_update = QPushButton("Обновить сейчас")
        self.btn_gh_update.setObjectName("PopoverPrimaryBtn")
        self.btn_gh_update.clicked.connect(self._on_gh_update)
        gh_layout.addWidget(self.btn_gh_update)

        self.btn_gh_check = QPushButton("↻ Проверить обновления")
        self.btn_gh_check.setObjectName("PopoverActionBtn")
        self.btn_gh_check.clicked.connect(self._on_gh_check)
        gh_layout.addWidget(self.btn_gh_check)

        gh_btns = QHBoxLayout()
        gh_btns.setSpacing(4)
        self.btn_gh_switch = QPushButton("Версии...")
        self.btn_gh_switch.setObjectName("PopoverActionBtn")
        self.btn_gh_switch.clicked.connect(self._on_gh_switch)
        self.btn_gh_rollback = QPushButton("Откат")
        self.btn_gh_rollback.setObjectName("PopoverActionBtn")
        self.btn_gh_rollback.clicked.connect(self._on_gh_rollback)
        gh_btns.addWidget(self.btn_gh_switch)
        gh_btns.addWidget(self.btn_gh_rollback)
        gh_layout.addLayout(gh_btns)

        self.chk_gh_auto = QCheckBox("Автообновление")
        self.chk_gh_auto.setStyleSheet("padding: 2px 6px; font-size: 12px;")
        self.chk_gh_auto.toggled.connect(self._on_gh_auto_toggled)
        gh_layout.addWidget(self.chk_gh_auto)

        self.gh_box.hide()
        self._panel_layout.addWidget(self.gh_box)

        divider2 = QFrame(self.panel)
        divider2.setObjectName("SidebarDivider")
        divider2.setFixedHeight(1)
        self._panel_layout.addWidget(divider2)

        self.btn_edit = QPushButton("Настроить карточку...")
        self.btn_edit.setObjectName("PopoverActionBtn")
        self.btn_edit.clicked.connect(self._on_edit)
        self._panel_layout.addWidget(self.btn_edit)

        self.btn_delete = QPushButton("Удалить из списка")
        self.btn_delete.setObjectName("PopoverDangerBtn")
        self.btn_delete.clicked.connect(self._on_delete)
        self._panel_layout.addWidget(self.btn_delete)

        for _btn in self.panel.findChildren(QPushButton):
            _btn.setCursor(Qt.CursorShape.PointingHandCursor)

    def current_tool_id(self) -> str | None:
        return self._tool.id if self._tool is not None else None

    def _update_processes_btn(self, process_count: int) -> None:
        if process_count > 0:
            self.btn_processes.setText(f"Процессы ({process_count})")
        else:
            self.btn_processes.setText("Процессы")

    def _sync_header_dot(self, status: ToolStatus) -> None:
        if status == ToolStatus.RUNNING:
            color = "#34D399"
        elif status == ToolStatus.ERROR:
            color = "#F87171"
        elif status in (ToolStatus.STARTING, ToolStatus.STOPPING):
            color = "#FBBF24"
        else:
            color = "#596173"
        self._header_dot.setStyleSheet(f"font-size: 10px; color: {color};")

    def update_status(self, tool_id: str, status: ToolStatus, process_count: int | None = None) -> None:
        if self._tool is None or self._tool.id != tool_id:
            return
        self._status = status
        running = status in (ToolStatus.RUNNING, ToolStatus.STARTING)
        self.btn_toggle.setText("Остановить" if running else "Запустить")
        self.btn_toggle.setObjectName("PopoverDangerBtn" if running else "PopoverPrimaryBtn")
        self.btn_toggle.style().unpolish(self.btn_toggle)
        self.btn_toggle.style().polish(self.btn_toggle)
        self._sync_header_dot(status)
        if process_count is not None:
            self._update_processes_btn(process_count)

    def _stop_anim(self) -> None:
        if self._anim_group is not None:
            self._anim_group.stop()
            try:
                self._anim_group.finished.disconnect()
            except TypeError:
                pass
            self._anim_group = None

    def show_for_card(
        self,
        tool: ToolItem,
        status: ToolStatus,
        anchor_widget: QWidget,
        process_count: int = 0,
        has_rollback: bool = False,
        backup_version: str = "",
    ) -> None:
        self._stop_anim()
        self._is_closing = False
        self._tool = tool
        self._status = status

        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())

        running = status in (ToolStatus.RUNNING, ToolStatus.STARTING)
        self.header_title.setText(tool.name)
        self.header_subtitle.setText(Path(tool.entry_path).name if tool.entry_path else "Файл не указан")
        self._sync_header_dot(status)
        self.btn_toggle.setText("Остановить" if running else "Запустить")
        self.btn_toggle.setObjectName("PopoverDangerBtn" if running else "PopoverPrimaryBtn")
        self.btn_toggle.style().unpolish(self.btn_toggle)
        self.btn_toggle.style().polish(self.btn_toggle)

        self._update_processes_btn(process_count)

        # Populate scripts
        self.script_combo.blockSignals(True)
        self.script_combo.clear()
        scripts = list(tool.available_scripts)
        if tool.entry_path and tool.entry_path not in scripts:
            scripts.insert(0, tool.entry_path)
        for sp in scripts:
            self.script_combo.addItem(Path(sp).name, sp)
        idx = self.script_combo.findData(tool.entry_path)
        if idx >= 0:
            self.script_combo.setCurrentIndex(idx)
        self.script_combo.blockSignals(False)
        self.script_box.setVisible(len(scripts) > 1)

        self.chk_autostart.blockSignals(True)
        self.chk_autostart.setChecked(tool.auto_start_with_launcher)
        self.chk_autostart.blockSignals(False)

        self.stop_combo.blockSignals(True)
        sidx = self.stop_combo.findData(tool.stop_mode)
        self.stop_combo.setCurrentIndex(sidx if sidx >= 0 else 0)
        self.stop_combo.blockSignals(False)

        is_gh = tool.is_online_managed
        self.gh_box.setVisible(is_gh)
        if is_gh:
            cur_norm = str(tool.installed_version or "").strip().lstrip("vV").strip()
            lat_norm = str(tool.latest_available_version or "").strip().lstrip("vV").strip()
            has_upd = bool(lat_norm) and lat_norm != cur_norm
            ver_txt = f"Версия: {tool.installed_version or '—'}"
            if has_upd:
                ver_txt += f"  →  {tool.latest_available_version}"
            if tool.last_checked_at:
                chk_raw = str(tool.last_checked_at).replace("T", " ")[:16]
                ver_txt += f"\nПроверено: {chk_raw}"
            else:
                ver_txt += "\nЕщё не проверялось"
            self.gh_version_label.setText(ver_txt)
            self.btn_gh_update.setVisible(has_upd)
            self.btn_gh_update.setText(f"⬆ Обновить до {tool.latest_available_version}")
            self.btn_gh_rollback.setEnabled(has_rollback)
            if has_rollback and backup_version:
                self.btn_gh_rollback.setText(f"Откат ({backup_version})")
                self.btn_gh_rollback.setToolTip(f"Быстрый офлайн-откат к сохранённой версии {backup_version}")
            else:
                self.btn_gh_rollback.setText("Откат")
                self.btn_gh_rollback.setToolTip("Быстрый офлайн-откат к предыдущей версии")
            self.chk_gh_auto.blockSignals(True)
            self.chk_gh_auto.setChecked(tool.auto_update)
            self.chk_gh_auto.blockSignals(False)

        self.panel.adjustSize()
        self.panel_wrap.adjustSize()
        target_h = self.panel.sizeHint().height()
        target_w = POPOVER_WIDTH

        bottom_left = self.mapFromGlobal(anchor_widget.mapToGlobal(QPoint(0, anchor_widget.height())))
        bottom_right = self.mapFromGlobal(
            anchor_widget.mapToGlobal(QPoint(anchor_widget.width(), anchor_widget.height()))
        )
        top_left = self.mapFromGlobal(anchor_widget.mapToGlobal(QPoint(0, 0)))

        # In List View the anchor is the narrow v/^ button: right-align the popover under it.
        if anchor_widget.width() < target_w // 2:
            x = bottom_right.x() - target_w
        else:
            x = bottom_left.x()
        if x + target_w > self.width() - 12:
            x = max(12, self.width() - target_w - 12)
        if x < 12:
            x = 12

        self._open_up = (bottom_left.y() + 6 + target_h) > (self.height() - 12) and (top_left.y() - 6 - target_h) >= 12
        if self._open_up:
            end_y = top_left.y() - 6 - target_h
            start_dy = self._slide_offset
        else:
            end_y = bottom_left.y() + 6
            start_dy = -self._slide_offset

        end_y = max(12, min(end_y, self.height() - target_h - 12))

        wrap_x = x - _SHADOW_PAD
        wrap_y = end_y - _SHADOW_PAD
        wrap_w = target_w + _SHADOW_PAD * 2
        wrap_h = target_h + _SHADOW_PAD * 2

        self._end_pos = QPoint(wrap_x, wrap_y)
        start_pos = QPoint(wrap_x, wrap_y + start_dy)

        self.panel_wrap.setGeometry(QRect(start_pos.x(), start_pos.y(), wrap_w, wrap_h))
        self._opacity.setOpacity(0.0)
        self._opacity.setEnabled(True)
        self.raise_()
        self.show()
        self.setFocus(Qt.FocusReason.PopupFocusReason)

        group = QParallelAnimationGroup(self)

        pos_anim = QPropertyAnimation(self.panel_wrap, b"pos", group)
        pos_anim.setDuration(260)
        pos_anim.setStartValue(start_pos)
        pos_anim.setEndValue(self._end_pos)
        pos_anim.setEasingCurve(QEasingCurve.Type.OutQuint)
        group.addAnimation(pos_anim)

        fade_anim = QPropertyAnimation(self._opacity, b"opacity", group)
        fade_anim.setDuration(240)
        fade_anim.setStartValue(0.0)
        fade_anim.setEndValue(1.0)
        fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        group.addAnimation(fade_anim)

        def _on_open_done() -> None:
            self._opacity.setOpacity(1.0)
            self._opacity.setEnabled(False)
            self._anim_group = None

        group.finished.connect(_on_open_done)
        self._anim_group = group
        group.start()

    def close_popover(self, immediate: bool = False) -> None:
        if not self.isVisible():
            return
        if immediate:
            self._stop_anim()
            self._is_closing = False
            self._opacity.setEnabled(False)
            tid = self._tool.id if self._tool else ""
            self.hide()
            self._tool = None
            if tid:
                self.closed.emit(tid)
            return

        if self._is_closing:
            return

        self._stop_anim()
        self._is_closing = True
        tid = self._tool.id if self._tool else ""

        if not self._opacity.isEnabled():
            self._opacity.setOpacity(1.0)
            self._opacity.setEnabled(True)

        end_dy = self._slide_offset if self._open_up else -self._slide_offset
        cur_pos = self.panel_wrap.pos()
        target_pos = QPoint(self._end_pos.x(), self._end_pos.y() + end_dy)

        group = QParallelAnimationGroup(self)

        pos_anim = QPropertyAnimation(self.panel_wrap, b"pos", group)
        pos_anim.setDuration(190)
        pos_anim.setStartValue(cur_pos)
        pos_anim.setEndValue(target_pos)
        pos_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        group.addAnimation(pos_anim)

        fade_anim = QPropertyAnimation(self._opacity, b"opacity", group)
        fade_anim.setDuration(190)
        fade_anim.setStartValue(self._opacity.opacity())
        fade_anim.setEndValue(0.0)
        fade_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        group.addAnimation(fade_anim)

        def _on_done() -> None:
            self._is_closing = False
            self._opacity.setEnabled(False)
            self._anim_group = None
            self.hide()
            self._tool = None
            if tid:
                self.closed.emit(tid)

        group.finished.connect(_on_done)
        self._anim_group = group
        group.start()

    def mousePressEvent(self, event) -> None:
        hit_rect = QRect(
            self.panel_wrap.pos() + QPoint(_SHADOW_PAD, _SHADOW_PAD),
            self.panel.size(),
        )
        if not hit_rect.contains(event.position().toPoint()):
            self.close_popover()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close_popover()
            event.accept()
            return
        super().keyPressEvent(event)

    # ---- action slots ----
    def _on_toggle(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.start_stop_clicked.emit(tid)

    def _on_restart(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.restart_clicked.emit(tid)

    def _on_location(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.open_location_clicked.emit(tid)

    def _on_processes(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.open_processes_clicked.emit(tid)

    def _on_script_changed(self, idx: int) -> None:
        if self._tool and idx >= 0:
            path = self.script_combo.itemData(idx)
            if path and path != self._tool.entry_path:
                self.script_selected.emit(self._tool.id, str(path))

    def _on_manage_scripts(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.manage_scripts_clicked.emit(tid)

    def _on_logs(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.open_logs_clicked.emit(tid)

    def _on_console(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.launch_console_clicked.emit(tid)

    def _on_autostart_toggled(self, checked: bool) -> None:
        if self._tool:
            self.autostart_toggled.emit(self._tool.id, checked)

    def _on_stop_mode_changed(self, idx: int) -> None:
        if self._tool and idx >= 0:
            mode = str(self.stop_combo.itemData(idx) or "taskkill_tree")
            self.stop_mode_changed.emit(self._tool.id, mode)

    def _on_edit(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.edit_clicked.emit(tid)

    def _on_delete(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.delete_clicked.emit(tid)

    def _on_gh_update(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.update_now_clicked.emit(tid)

    def _on_gh_check(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.check_update_clicked.emit(tid)

    def _on_gh_switch(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.switch_version_clicked.emit(tid)

    def _on_gh_rollback(self) -> None:
        if self._tool:
            tid = self._tool.id
            self.close_popover(immediate=True)
            self.rollback_clicked.emit(tid)

    def _on_gh_auto_toggled(self, checked: bool) -> None:
        if self._tool:
            self.auto_update_toggled.emit(self._tool.id, checked)
