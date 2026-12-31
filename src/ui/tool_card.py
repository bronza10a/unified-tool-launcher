"""ToolCard with smooth animated status glow, 1-click toggle body, status footer with v/^ button, and AddToolCard."""

from __future__ import annotations

import os
from pathlib import Path

from PyQt6.QtCore import QEasingCurve, QEvent, QFileInfo, QVariantAnimation, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QMouseEvent, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QFileIconProvider,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.models import ThemeConfig, ToolItem, ToolStatus
from src.scanner import parse_url_shortcut

CARD_WIDTH = 256
CARD_HEIGHT = 148

CATEGORY_LABELS = {
    "dpi": "DPI",
    "network": "Сеть",
    "apps": "App",
    "games": "Игра",
    "other": "Прочее",
}

STATUS_LABELS = {
    ToolStatus.STOPPED: "Остановлено",
    ToolStatus.STARTING: "Запуск...",
    ToolStatus.RUNNING: "Работает",
    ToolStatus.STOPPING: "Остановка...",
    ToolStatus.ERROR: "Ошибка",
}

_ICON_PROVIDER: QFileIconProvider | None = None


def _get_icon_provider() -> QFileIconProvider:
    global _ICON_PROVIDER
    if _ICON_PROVIDER is None:
        _ICON_PROVIDER = QFileIconProvider()
    return _ICON_PROVIDER


def _lerp_color(c1: QColor, c2: QColor, t: float) -> QColor:
    return QColor(
        int(round(c1.red() + (c2.red() - c1.red()) * t)),
        int(round(c1.green() + (c2.green() - c1.green()) * t)),
        int(round(c1.blue() + (c2.blue() - c1.blue()) * t)),
        int(round(c1.alpha() + (c2.alpha() - c1.alpha()) * t)),
    )


def _make_monogram_pixmap(text: str, accent_hex: str, size: int = 44) -> QPixmap:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    base = QColor(accent_hex)
    if not base.isValid():
        base = QColor("#6C8CFF")
    painter.setBrush(base)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(0, 0, size, size, 12, 12)

    painter.setPen(QColor("#FFFFFF"))
    font = QFont("Segoe UI", 16, QFont.Weight.Bold)
    painter.setFont(font)
    letter = (text.strip()[:2] or "?").upper()
    painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, letter)
    painter.end()
    return pix


def load_tool_icon(tool: ToolItem, fallback_color: str, size: int = 44) -> QPixmap:
    if tool.icon_path and os.path.exists(tool.icon_path):
        icon_ext = Path(tool.icon_path).suffix.lower()
        if icon_ext == ".exe":
            icon = _get_icon_provider().icon(QFileInfo(tool.icon_path))
            pix = icon.pixmap(size, size)
            if not pix.isNull():
                return pix
        pix = QPixmap(tool.icon_path)
        if not pix.isNull():
            return pix.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        if icon_ext == ".ico":
            pix = QIcon(tool.icon_path).pixmap(size, size)
            if not pix.isNull():
                return pix

    if tool.entry_path and os.path.exists(tool.entry_path):
        ext = Path(tool.entry_path).suffix.lower()
        if ext == ".url":
            icon_file = parse_url_shortcut(tool.entry_path).get("iconfile", "")
            if icon_file and os.path.exists(icon_file):
                pix = QPixmap(icon_file)
                if not pix.isNull():
                    return pix.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                pix = QIcon(icon_file).pixmap(size, size)
                if not pix.isNull():
                    return pix
        if ext in (".exe", ".lnk", ".url"):
            icon = _get_icon_provider().icon(QFileInfo(tool.entry_path))
            pix = icon.pixmap(size, size)
            if not pix.isNull():
                return pix

    return _make_monogram_pixmap(tool.name, fallback_color, size)


class StatusDot(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(12, 12)
        self._color = QColor("#6B7280")
        self._glow = False

    def set_appearance(self, hex_color: str, glow: bool) -> None:
        self._color = QColor(hex_color)
        self._glow = glow
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._glow:
            halo = QColor(self._color)
            halo.setAlpha(85)
            p.setBrush(halo)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(0, 0, 12, 12)
        p.setBrush(self._color)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(2, 2, 8, 8)
        p.end()


class ToolCard(QFrame):
    toggle_requested = pyqtSignal(str)     # 1-click on card body
    expand_requested = pyqtSignal(str)     # click v/^ or right-click
    check_update_requested = pyqtSignal(str)  # click ↻ on GitHub card

    def __init__(
        self,
        tool: ToolItem,
        theme: ThemeConfig,
        parent: QWidget | None = None,
        category_label: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.tool = tool
        self._theme = theme
        self._category_label = category_label
        self._status = ToolStatus.STOPPED
        self._detail = ""
        self._expanded = False
        self._hovered = False
        self._gh_state = "idle"
        self._gh_detail = ""

        self.setObjectName("ToolCard")
        self.setFixedSize(CARD_WIDTH, CARD_HEIGHT)
        self.setProperty("status", self._status.value)
        self.setProperty("hovered", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        # Unique shadow effect per card for soft animated status glow
        self._shadow = QGraphicsDropShadowEffect(self)
        self._shadow.setOffset(0, 2)
        self._cur_glow_color = QColor(theme.status_stopped)
        self._cur_glow_color.setAlpha(int(max(0, min(255, theme.glow_intensity * 70))))
        self._cur_blur = float(max(0, theme.glow_blur_radius // 2))
        self._shadow.setColor(self._cur_glow_color)
        self._shadow.setBlurRadius(self._cur_blur)
        self.setGraphicsEffect(self._shadow)

        # Smooth glow transition animation
        self._glow_start_color = QColor(self._cur_glow_color)
        self._glow_end_color = QColor(self._cur_glow_color)
        self._glow_start_blur = self._cur_blur
        self._glow_end_blur = self._cur_blur
        self._glow_anim = QVariantAnimation(self)
        self._glow_anim.setDuration(280)
        self._glow_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._glow_anim.valueChanged.connect(self._on_glow_step)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Top clickable area (landscape layout)
        self.body = QWidget(self)
        self.body.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(16, 14, 14, 10)
        body_layout.setSpacing(6)

        main_row = QHBoxLayout()
        main_row.setContentsMargins(0, 0, 0, 0)
        main_row.setSpacing(12)

        self.icon_box = QFrame(self.body)
        self.icon_box.setObjectName("ToolIconBox")
        self.icon_box.setFixedSize(42, 42)
        ib_layout = QVBoxLayout(self.icon_box)
        ib_layout.setContentsMargins(0, 0, 0, 0)
        ib_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_label = QLabel(self.icon_box)
        self.icon_label.setFixedSize(30, 30)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ib_layout.addWidget(self.icon_label)
        main_row.addWidget(self.icon_box, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 1, 0, 0)
        text_col.setSpacing(3)

        self.name_label = QLabel(tool.name)
        self.name_label.setObjectName("ToolName")
        self.name_label.setWordWrap(False)
        text_col.addWidget(self.name_label)

        self.meta_label = QLabel(self._subtitle_text())
        self.meta_label.setObjectName("ToolMeta")
        text_col.addWidget(self.meta_label)

        badges_row = QHBoxLayout()
        badges_row.setContentsMargins(0, 4, 0, 0)
        badges_row.setSpacing(5)
        badge_text = (
            category_label
            if category_label is not None
            else CATEGORY_LABELS.get(tool.category, tool.category or "Прочее")
        )
        self.cat_badge = QLabel(badge_text)
        self.cat_badge.setObjectName("ToolCatChip")
        badges_row.addWidget(self.cat_badge, 0, Qt.AlignmentFlag.AlignLeft)

        self.admin_label = QLabel("UAC")
        self.admin_label.setObjectName("AdminBadge")
        self.admin_label.setVisible(tool.run_as_admin)
        badges_row.addWidget(self.admin_label, 0, Qt.AlignmentFlag.AlignLeft)

        self.update_badge = QLabel("Каталог")
        self.update_badge.setObjectName("UpdateBadge")
        self.update_badge.setProperty("gh_state", "idle")
        self.update_badge.setVisible(tool.is_online_managed)
        badges_row.addWidget(self.update_badge, 0, Qt.AlignmentFlag.AlignLeft)
        badges_row.addStretch(1)

        text_col.addLayout(badges_row)
        main_row.addLayout(text_col, 1)

        body_layout.addLayout(main_row)
        body_layout.addStretch(1)
        root.addWidget(self.body, 1)

        # Bottom integrated status strip with v/^ toggle button
        self.footer = QFrame(self)
        self.footer.setObjectName("ToolCardFooter")
        self.footer.setFixedHeight(36)
        footer_layout = QHBoxLayout(self.footer)
        footer_layout.setContentsMargins(16, 0, 8, 0)
        footer_layout.setSpacing(8)

        self.dot = StatusDot(self.footer)
        footer_layout.addWidget(self.dot)

        self.status_label = QLabel("Остановлено")
        self.status_label.setObjectName("ToolStatusText")
        footer_layout.addWidget(self.status_label, 1)

        self.check_update_btn = QPushButton("↻ Обн.")
        self.check_update_btn.setObjectName("CardUpdateBtn")
        self.check_update_btn.setProperty("gh_state", "idle")
        self.check_update_btn.setToolTip("Проверить обновление")
        self.check_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_update_btn.setVisible(tool.is_online_managed)
        self.check_update_btn.clicked.connect(lambda: self.check_update_requested.emit(self.tool.id))
        footer_layout.addWidget(self.check_update_btn)

        self.expand_btn = QPushButton("v")
        self.expand_btn.setObjectName("CardExpandBtn")
        self.expand_btn.setToolTip("Показать действия")
        self.expand_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expand_btn.clicked.connect(lambda: self.expand_requested.emit(self.tool.id))
        footer_layout.addWidget(self.expand_btn)

        root.addWidget(self.footer)

        self._refresh_icon()
        self.apply_github_visual_state(None)
        self._apply_status_visuals(animate=False)

    def _subtitle_text(self) -> str:
        if self.tool.entry_path:
            name = Path(self.tool.entry_path).name
            if len(self.tool.available_scripts) > 1:
                return f"{name} (+{len(self.tool.available_scripts) - 1})"
            return name
        return "Файл не указан"

    def _refresh_icon(self) -> None:
        pix = load_tool_icon(self.tool, self._theme.accent, size=30)
        self.icon_label.setPixmap(pix)

    def update_tool(self, tool: ToolItem, category_label: str | None = None) -> None:
        self.tool = tool
        if category_label is not None:
            self._category_label = category_label
        badge_text = (
            category_label
            if category_label is not None
            else CATEGORY_LABELS.get(tool.category, tool.category or "Прочее")
        )
        self.name_label.setText(tool.name)
        self.cat_badge.setText(badge_text)
        self.admin_label.setVisible(tool.run_as_admin)
        self.meta_label.setText(self._subtitle_text())
        self.apply_github_visual_state(None)
        self._refresh_icon()

    def _has_available_update(self) -> bool:
        if not self.tool.is_online_managed or not self.tool.latest_available_version:
            return False
        cur = str(self.tool.installed_version or "").strip().lstrip("vV").strip()
        lat = str(self.tool.latest_available_version or "").strip().lstrip("vV").strip()
        return bool(lat) and lat != cur

    def apply_github_visual_state(self, state: str | None = None, detail: str = "") -> None:
        is_gh = self.tool.is_online_managed
        self.update_badge.setVisible(is_gh)
        self.check_update_btn.setVisible(is_gh)
        if not is_gh:
            return

        if state is None:
            if self._has_available_update():
                resolved = "update_available"
            elif self._gh_state in ("up_to_date", "error"):
                resolved = self._gh_state
            else:
                resolved = "idle"
        else:
            resolved = state

        self._gh_state = resolved
        if detail:
            self._gh_detail = detail

        ver = self.tool.installed_version or "—"
        latest = self.tool.latest_available_version or ""
        last_chk = ""
        if self.tool.last_checked_at:
            raw = str(self.tool.last_checked_at).replace("T", " ")[:16]
            last_chk = f"\nПроверено: {raw}"

        if resolved == "checking":
            badge_txt = "⟳ Проверка…"
            badge_tip = f"Проверка обновлений на GitHub…\n{self.tool.repo_url}"
            btn_txt = "⟳ …"
            btn_tip = "Идёт проверка обновлений на GitHub…"
            btn_enabled = False
        elif resolved == "updating":
            stage = detail or self._gh_detail or "Обновление…"
            badge_txt = f"⬇ {stage}"
            badge_tip = f"Установка обновления с GitHub: {stage}"
            btn_txt = "⬇ …"
            btn_tip = "Идёт загрузка и установка обновления…"
            btn_enabled = False
        elif resolved == "update_available":
            short_lat = latest[:12] + ("…" if len(latest) > 12 else "")
            badge_txt = f"⬆ {short_lat}" if short_lat else "⬆ Обновление"
            badge_tip = f"Доступно обновление: {latest} (установлено: {ver})\nКлик — проверить/обновить{last_chk}"
            btn_txt = "⬆ Обн."
            btn_tip = f"Доступна версия {latest}. Нажмите для обновления."
            btn_enabled = True
        elif resolved == "up_to_date":
            badge_txt = "✓ Актуально"
            badge_tip = f"Установлена актуальная версия ({ver})\nКлик — проверить снова{last_chk}"
            btn_txt = "↻ ✓"
            btn_tip = f"Версия {ver} актуальна. Нажмите для повторной проверки."
            btn_enabled = True
        elif resolved == "error":
            badge_txt = "⚠ Ошибка Git"
            err_info = detail or self._gh_detail or "не удалось связаться с GitHub"
            badge_tip = f"Ошибка проверки GitHub:\n{err_info}{last_chk}"
            btn_txt = "↻ !"
            btn_tip = f"Ошибка: {err_info}\nНажмите, чтобы повторить."
            btn_enabled = True
        else:  # idle
            short_ver = ver[:10] + ("…" if len(ver) > 10 else "")
            prefix = "CAT" if self.tool.source_type == "catalog" else "GH"
            badge_txt = f"{prefix} · {short_ver}" if ver != "—" else ("Каталог" if prefix == "CAT" else "GitHub")
            src_label = self.tool.catalog_tool_id or self.tool.repo_url or "не указан"
            badge_tip = f"Источник: {src_label}\nВерсия: {ver}\nКлик — проверить обновления{last_chk}"
            btn_txt = "↻ Git"
            btn_tip = "Проверить обновления"
            btn_enabled = True

        self.update_badge.setText(badge_txt)
        self.update_badge.setToolTip(badge_tip)
        self.update_badge.setProperty("gh_state", resolved)
        self.update_badge.style().unpolish(self.update_badge)
        self.update_badge.style().polish(self.update_badge)

        self.check_update_btn.setText(btn_txt)
        self.check_update_btn.setToolTip(btn_tip)
        self.check_update_btn.setEnabled(btn_enabled)
        self.check_update_btn.setProperty("gh_state", resolved)
        self.check_update_btn.style().unpolish(self.check_update_btn)
        self.check_update_btn.style().polish(self.check_update_btn)

    def set_checking_update(self, checking: bool) -> None:
        if checking:
            self.apply_github_visual_state("checking")
        else:
            if self._gh_state == "checking":
                self._gh_state = "idle"
            self.apply_github_visual_state(None)

    def set_updating_progress(self, updating: bool, text: str = "") -> None:
        if updating:
            self.apply_github_visual_state("updating", detail=text or "Обновление…")
        else:
            if self._gh_state == "updating":
                self._gh_state = "idle"
            self.apply_github_visual_state(None)

    def set_status(self, status: ToolStatus, detail: str = "") -> None:
        changed = (status != self._status)
        self._status = status
        self._detail = detail
        self._apply_status_visuals(animate=changed)

    def set_theme(self, theme: ThemeConfig, animate: bool = False) -> None:
        prev_accent = self._theme.accent
        self._theme = theme
        if theme.accent != prev_accent:
            self._refresh_icon()
        self._apply_status_visuals(animate=animate)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self.expand_btn.setText("^" if expanded else "v")

    def _status_color(self) -> str:
        if self._status == ToolStatus.RUNNING:
            return self._theme.status_running
        if self._status == ToolStatus.ERROR:
            return self._theme.status_error
        if self._status in (ToolStatus.STARTING, ToolStatus.STOPPING):
            return self._theme.status_pending
        return self._theme.status_stopped

    def _target_glow(self) -> tuple[QColor, float]:
        base_blur = float(max(0, self._theme.glow_blur_radius))
        if self._theme.glow_intensity <= 0.001 or base_blur <= 0.5:
            return QColor(0, 0, 0, 0), 0.0

        color_hex = self._status_color()
        glow_active = self._status in (ToolStatus.RUNNING, ToolStatus.ERROR, ToolStatus.STARTING, ToolStatus.STOPPING)
        glow_color = QColor(color_hex)

        if glow_active:
            alpha = self._theme.glow_intensity * (215 if self._hovered else 170)
            blur = base_blur * (1.25 if self._hovered else 1.0)
        elif self._hovered:
            glow_color = QColor(self._theme.accent)
            alpha = self._theme.glow_intensity * 135
            blur = base_blur * 0.9
        else:
            glow_color = QColor(0, 0, 0, 0)
            alpha = 0.0
            blur = 0.0

        glow_color.setAlpha(int(max(0, min(255, alpha))))
        return glow_color, blur

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._status == ToolStatus.STOPPED:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bar_color = QColor(self._status_color())
        bar_color.setAlpha(225)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bar_color)
        margin_y = 14
        bar_h = max(24, self.height() - margin_y * 2)
        painter.drawRoundedRect(1, margin_y, 3, bar_h, 1.5, 1.5)
        painter.end()

    def _animate_glow_to(self, target_color: QColor, target_blur: float, animate: bool) -> None:
        self._glow_anim.stop()
        if not animate:
            self._cur_glow_color = QColor(target_color)
            self._cur_blur = target_blur
            self._shadow.setColor(self._cur_glow_color)
            self._shadow.setBlurRadius(self._cur_blur)
            return
        self._glow_start_color = QColor(self._cur_glow_color)
        self._glow_end_color = QColor(target_color)
        self._glow_start_blur = self._cur_blur
        self._glow_end_blur = target_blur
        self._glow_anim.setStartValue(0.0)
        self._glow_anim.setEndValue(1.0)
        self._glow_anim.start()

    def _on_glow_step(self, value) -> None:
        t = float(value)
        self._cur_glow_color = _lerp_color(self._glow_start_color, self._glow_end_color, t)
        self._cur_blur = self._glow_start_blur + (self._glow_end_blur - self._glow_start_blur) * t
        self._shadow.setColor(self._cur_glow_color)
        self._shadow.setBlurRadius(self._cur_blur)

    def _apply_status_visuals(self, animate: bool = False) -> None:
        self.setProperty("status", self._status.value)
        self.style().unpolish(self)
        self.style().polish(self)

        label = STATUS_LABELS.get(self._status, "Остановлено")
        if self._status == ToolStatus.ERROR and self._detail:
            label = self._detail
        elif self._status == ToolStatus.RUNNING and self._detail:
            label = f"Работает · {self._detail}"
        self.status_label.setText(label)

        color_hex = self._status_color()
        glow_active = self._status in (ToolStatus.RUNNING, ToolStatus.ERROR, ToolStatus.STARTING, ToolStatus.STOPPING)
        self.dot.set_appearance(color_hex, glow_active)

        target_color, target_blur = self._target_glow()
        self._animate_glow_to(target_color, target_blur, animate=animate)

    def enterEvent(self, event: QEvent) -> None:
        self._hovered = True
        self.setProperty("hovered", True)
        self.style().unpolish(self)
        self.style().polish(self)
        target_color, target_blur = self._target_glow()
        self._animate_glow_to(target_color, target_blur, animate=True)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hovered = False
        self.setProperty("hovered", False)
        self.style().unpolish(self)
        self.style().polish(self)
        target_color, target_blur = self._target_glow()
        self._animate_glow_to(target_color, target_blur, animate=True)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.expand_requested.emit(self.tool.id)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if self.update_badge.isVisible() and self.tool.is_online_managed:
                badge_pt = self.update_badge.mapFrom(self, event.position().toPoint())
                if self.update_badge.rect().adjusted(-4, -4, 4, 4).contains(badge_pt):
                    if self.check_update_btn.isEnabled():
                        self.check_update_requested.emit(self.tool.id)
                    event.accept()
                    return
            if event.position().y() < self.footer.y():
                self.toggle_requested.emit(self.tool.id)
                event.accept()
                return
        super().mousePressEvent(event)


class AddToolCard(QFrame):
    add_clicked = pyqtSignal()

    def __init__(self, theme: ThemeConfig | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._accent = QColor(theme.accent if theme else "#6C8CFF")
        self._base_blur = float(max(0, theme.glow_blur_radius if theme else 20))
        self._glow_intensity = float(theme.glow_intensity if theme else 0.45)
        self.setObjectName("AddToolCard")
        self.setFixedSize(CARD_WIDTH, CARD_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._shadow = QGraphicsDropShadowEffect(self)
        self._shadow.setOffset(0, 2)
        c0 = QColor(self._accent)
        c0.setAlpha(0)
        self._cur_color = c0
        self._cur_blur = 0.0
        self._shadow.setColor(self._cur_color)
        self._shadow.setBlurRadius(self._cur_blur)
        self.setGraphicsEffect(self._shadow)

        self._start_color = QColor(self._cur_color)
        self._end_color = QColor(self._cur_color)
        self._start_blur = 0.0
        self._end_blur = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(260)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_step)

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(6)

        plus = QLabel("+")
        plus.setAlignment(Qt.AlignmentFlag.AlignCenter)
        plus.setStyleSheet("font-size: 38px; font-weight: 300;")
        plus.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(plus)

        hint = QLabel("Добавить инструмент")
        hint.setObjectName("ToolMeta")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(hint)

    def set_theme(self, theme: ThemeConfig) -> None:
        self._accent = QColor(theme.accent)
        self._base_blur = float(max(0, theme.glow_blur_radius))
        self._glow_intensity = float(theme.glow_intensity)

    def _animate(self, hover: bool) -> None:
        self._anim.stop()
        self._start_color = QColor(self._cur_color)
        self._start_blur = self._cur_blur
        target = QColor(self._accent)
        if hover and self._glow_intensity > 0.001 and self._base_blur > 0.5:
            target.setAlpha(int(max(0, min(255, self._glow_intensity * 225))))
            end_blur = self._base_blur * 1.15
        else:
            target.setAlpha(0)
            end_blur = 0.0
        self._end_color = target
        self._end_blur = end_blur
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()

    def _on_step(self, value) -> None:
        t = float(value)
        self._cur_color = _lerp_color(self._start_color, self._end_color, t)
        self._cur_blur = self._start_blur + (self._end_blur - self._start_blur) * t
        self._shadow.setColor(self._cur_color)
        self._shadow.setBlurRadius(self._cur_blur)

    def enterEvent(self, event: QEvent) -> None:
        self._animate(True)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._animate(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.add_clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class ToolListRow(QFrame):
    """Horizontal list-view row matching ToolCard's API and signals."""

    toggle_requested = pyqtSignal(str)
    expand_requested = pyqtSignal(str)
    check_update_requested = pyqtSignal(str)

    def __init__(
        self,
        tool: ToolItem,
        theme: ThemeConfig,
        parent: QWidget | None = None,
        category_label: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.tool = tool
        self._theme = theme
        self._category_label = category_label
        self._status = ToolStatus.STOPPED
        self._detail = ""
        self._expanded = False
        self._hovered = False
        self._gh_state = "idle"
        self._gh_detail = ""
        self.footer: QWidget = self  # reassigned to self.expand_btn below

        self.setObjectName("ToolListRow")
        self.setFixedHeight(58)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setProperty("status", self._status.value)
        self.setProperty("hovered", False)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 8, 10, 8)
        layout.setSpacing(12)

        self.dot = StatusDot(self)
        layout.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self.icon_label = QLabel(self)
        self.icon_label.setFixedSize(34, 34)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(6)

        self.name_label = QLabel(tool.name)
        self.name_label.setObjectName("ToolName")
        title_row.addWidget(self.name_label)

        self.admin_label = QLabel("UAC")
        self.admin_label.setObjectName("AdminBadge")
        self.admin_label.setVisible(tool.run_as_admin)
        title_row.addWidget(self.admin_label)

        self.update_badge = QLabel("Каталог")
        self.update_badge.setObjectName("UpdateBadge")
        self.update_badge.setProperty("gh_state", "idle")
        self.update_badge.setVisible(tool.is_online_managed)
        title_row.addWidget(self.update_badge)
        title_row.addStretch(1)

        text_col.addLayout(title_row)

        self.meta_label = QLabel(self._subtitle_text())
        self.meta_label.setObjectName("ToolMeta")
        text_col.addWidget(self.meta_label)
        layout.addLayout(text_col, 1)

        badge_text = (
            category_label
            if category_label is not None
            else CATEGORY_LABELS.get(tool.category, tool.category or "Прочее")
        )
        self.cat_badge = QLabel(badge_text)
        self.cat_badge.setObjectName("ToolCatChip")
        layout.addWidget(self.cat_badge, 0, Qt.AlignmentFlag.AlignVCenter)

        self.status_label = QLabel("Остановлено")
        self.status_label.setObjectName("ToolStatusText")
        self.status_label.setMinimumWidth(90)
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.status_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self.check_update_btn = QPushButton("↻ Git")
        self.check_update_btn.setObjectName("CardUpdateBtn")
        self.check_update_btn.setProperty("gh_state", "idle")
        self.check_update_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.check_update_btn.setVisible(tool.is_online_managed)
        self.check_update_btn.clicked.connect(lambda: self.check_update_requested.emit(self.tool.id))
        layout.addWidget(self.check_update_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.quick_toggle_btn = QPushButton("Запуск")
        self.quick_toggle_btn.setFixedWidth(84)
        self.quick_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.quick_toggle_btn.clicked.connect(lambda: self.toggle_requested.emit(self.tool.id))
        layout.addWidget(self.quick_toggle_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.expand_btn = QPushButton("v")
        self.expand_btn.setObjectName("CardExpandBtn")
        self.expand_btn.setToolTip("Показать действия")
        self.expand_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.expand_btn.clicked.connect(lambda: self.expand_requested.emit(self.tool.id))
        layout.addWidget(self.expand_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.footer = self.expand_btn  # Anchor popover directly to v/^ button in List View

        self._refresh_icon()
        self.apply_github_visual_state(None)
        self._apply_status_visuals()

    def _subtitle_text(self) -> str:
        if self.tool.entry_path:
            name = Path(self.tool.entry_path).name
            if len(self.tool.available_scripts) > 1:
                return f"{name} (+{len(self.tool.available_scripts) - 1})"
            return name
        return "Файл не указан"

    def _refresh_icon(self) -> None:
        self.icon_label.setPixmap(load_tool_icon(self.tool, self._theme.accent, size=34))

    def _status_color(self) -> str:
        if self._status == ToolStatus.RUNNING:
            return self._theme.status_running
        if self._status == ToolStatus.ERROR:
            return self._theme.status_error
        if self._status in (ToolStatus.STARTING, ToolStatus.STOPPING):
            return self._theme.status_pending
        return self._theme.status_stopped

    def _has_available_update(self) -> bool:
        if not self.tool.is_online_managed or not self.tool.latest_available_version:
            return False
        cur = str(self.tool.installed_version or "").strip().lstrip("vV").strip()
        lat = str(self.tool.latest_available_version or "").strip().lstrip("vV").strip()
        return bool(lat) and lat != cur

    def update_tool(self, tool: ToolItem, category_label: str | None = None) -> None:
        self.tool = tool
        if category_label is not None:
            self._category_label = category_label
        badge_text = (
            category_label
            if category_label is not None
            else CATEGORY_LABELS.get(tool.category, tool.category or "Прочее")
        )
        self.name_label.setText(tool.name)
        self.cat_badge.setText(badge_text)
        self.admin_label.setVisible(tool.run_as_admin)
        self.meta_label.setText(self._subtitle_text())
        self.apply_github_visual_state(None)
        self._refresh_icon()

    def apply_github_visual_state(self, state: str | None = None, detail: str = "") -> None:
        is_gh = self.tool.is_online_managed
        self.update_badge.setVisible(is_gh)
        self.check_update_btn.setVisible(is_gh)
        if not is_gh:
            return
        if state is None:
            if self._has_available_update():
                resolved = "update_available"
            elif self._gh_state in ("up_to_date", "error"):
                resolved = self._gh_state
            else:
                resolved = "idle"
        else:
            resolved = state
        self._gh_state = resolved
        if detail:
            self._gh_detail = detail

        ver = self.tool.installed_version or "—"
        latest = self.tool.latest_available_version or ""
        if resolved == "checking":
            badge_txt, btn_txt, enabled = "⟳ Проверка…", "⟳ …", False
        elif resolved == "updating":
            stage = detail or self._gh_detail or "Обновление…"
            badge_txt, btn_txt, enabled = f"⬇ {stage}", "⬇ …", False
        elif resolved == "update_available":
            short_lat = latest[:12] + ("…" if len(latest) > 12 else "")
            badge_txt, btn_txt, enabled = (f"⬆ {short_lat}" if short_lat else "⬆ Обновление"), "⬆ Обн.", True
        elif resolved == "up_to_date":
            badge_txt, btn_txt, enabled = "✓ Актуально", "↻ ✓", True
        elif resolved == "error":
            badge_txt, btn_txt, enabled = "⚠ Ошибка Git", "↻ !", True
        else:
            short_ver = ver[:10] + ("…" if len(ver) > 10 else "")
            prefix = "CAT" if self.tool.source_type == "catalog" else "GH"
            badge_txt = f"{prefix} · {short_ver}" if ver != "—" else ("Каталог" if prefix == "CAT" else "GitHub")
            btn_txt, enabled = "↻ Git", True

        self.update_badge.setText(badge_txt)
        self.update_badge.setProperty("gh_state", resolved)
        self.update_badge.style().unpolish(self.update_badge)
        self.update_badge.style().polish(self.update_badge)
        self.check_update_btn.setText(btn_txt)
        self.check_update_btn.setEnabled(enabled)
        self.check_update_btn.setProperty("gh_state", resolved)
        self.check_update_btn.style().unpolish(self.check_update_btn)
        self.check_update_btn.style().polish(self.check_update_btn)

    def set_checking_update(self, checking: bool) -> None:
        if checking:
            self.apply_github_visual_state("checking")
        else:
            if self._gh_state == "checking":
                self._gh_state = "idle"
            self.apply_github_visual_state(None)

    def set_updating_progress(self, updating: bool, text: str = "") -> None:
        if updating:
            self.apply_github_visual_state("updating", detail=text or "Обновление…")
        else:
            if self._gh_state == "updating":
                self._gh_state = "idle"
            self.apply_github_visual_state(None)

    def set_status(self, status: ToolStatus, detail: str = "") -> None:
        self._status = status
        self._detail = detail
        self._apply_status_visuals()

    def set_theme(self, theme: ThemeConfig, animate: bool = False) -> None:
        prev_accent = self._theme.accent
        self._theme = theme
        if theme.accent != prev_accent:
            self._refresh_icon()
        self._apply_status_visuals()

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = expanded
        self.expand_btn.setText("^" if expanded else "v")

    def _apply_status_visuals(self) -> None:
        self.setProperty("status", self._status.value)
        self.style().unpolish(self)
        self.style().polish(self)

        label = STATUS_LABELS.get(self._status, "Остановлено")
        if self._status == ToolStatus.ERROR and self._detail:
            label = self._detail
        elif self._status == ToolStatus.RUNNING and self._detail:
            label = f"Работает · {self._detail}"
        self.status_label.setText(label)

        is_running = self._status == ToolStatus.RUNNING
        is_busy = self._status in (ToolStatus.STARTING, ToolStatus.STOPPING)
        self.quick_toggle_btn.setText("..." if is_busy else ("Стоп" if is_running else "Запуск"))
        self.quick_toggle_btn.setEnabled(not is_busy)

        color_hex = self._status_color()
        glow_active = self._status in (ToolStatus.RUNNING, ToolStatus.ERROR, ToolStatus.STARTING, ToolStatus.STOPPING)
        self.dot.set_appearance(color_hex, glow_active)

    def enterEvent(self, event: QEvent) -> None:
        self._hovered = True
        self.setProperty("hovered", True)
        self.style().unpolish(self)
        self.style().polish(self)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._hovered = False
        self.setProperty("hovered", False)
        self.style().unpolish(self)
        self.style().polish(self)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.expand_requested.emit(self.tool.id)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if not isinstance(child, QPushButton):
                self.toggle_requested.emit(self.tool.id)
                event.accept()
                return
        super().mousePressEvent(event)
