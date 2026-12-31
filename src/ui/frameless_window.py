"""Custom frameless window with rounded corners, custom title bar, drag, and 8-way resize."""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QPoint, QRect, Qt
from PyQt6.QtGui import QColor, QLinearGradient, QMouseEvent, QPainter, QPaintEvent, QPixmap
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.win_utils import is_admin

RESIZE_MARGIN = 7
SHADOW_MARGIN = 10


class CustomTitleBar(QFrame):
    def __init__(self, parent_window: FramelessBaseWindow, title: str = "Unified Tool Launcher") -> None:
        super().__init__(parent_window)
        self.setObjectName("TitleBar")
        self.setFixedHeight(48)
        self._window = parent_window
        self._drag_offset: QPoint | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 8, 0)
        layout.setSpacing(10)

        self.icon_label = QLabel()
        self.icon_label.setFixedSize(20, 20)
        self.icon_label.setScaledContents(True)
        layout.addWidget(self.icon_label)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("AppTitle")
        layout.addWidget(self.title_label)

        if is_admin():
            badge = QLabel("ADMIN")
            badge.setObjectName("AdminBadge")
            badge.setToolTip("Лаунчер запущен с правами администратора (UAC)")
            badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)

        layout.addStretch(1)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Поиск инструментов...  (Ctrl+K)")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setFixedWidth(260)
        self.search_input.setFixedHeight(30)
        layout.addWidget(self.search_input)

        layout.addSpacing(8)

        self.telemetry_active_lbl = QLabel("● 0")
        self.telemetry_active_lbl.setObjectName("TelemetryPill")
        self.telemetry_active_lbl.setProperty("active", False)
        self.telemetry_active_lbl.setToolTip("Активных инструментов")
        layout.addWidget(self.telemetry_active_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self.telemetry_cpu_lbl = QLabel("CPU —%")
        self.telemetry_cpu_lbl.setObjectName("TelemetryPill")
        self.telemetry_cpu_lbl.setToolTip("Загрузка процессора")
        layout.addWidget(self.telemetry_cpu_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        self.telemetry_ram_lbl = QLabel("RAM —%")
        self.telemetry_ram_lbl.setObjectName("TelemetryPill")
        self.telemetry_ram_lbl.setToolTip("Использование оперативной памяти")
        layout.addWidget(self.telemetry_ram_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        layout.addSpacing(6)

        self.min_btn = QPushButton("—")
        self.min_btn.setObjectName("WinControlBtn")
        self.min_btn.setToolTip("Свернуть")
        self.min_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.min_btn.clicked.connect(parent_window.showMinimized)

        self.max_btn = QPushButton("□")
        self.max_btn.setObjectName("WinControlBtn")
        self.max_btn.setToolTip("Развернуть / Восстановить")
        self.max_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.max_btn.clicked.connect(parent_window.toggle_maximize)

        self.close_btn = QPushButton("✕")
        self.close_btn.setObjectName("WinCloseBtn")
        self.close_btn.setToolTip("Закрыть")
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(parent_window.close)

        layout.addWidget(self.min_btn)
        layout.addWidget(self.max_btn)
        layout.addWidget(self.close_btn)

    def set_icon_pixmap(self, pixmap: QPixmap) -> None:
        self.icon_label.setPixmap(pixmap)

    def set_telemetry(
        self,
        active_count: int,
        cpu_percent: float | None = None,
        ram_percent: float | None = None,
    ) -> None:
        active = int(active_count)
        self.telemetry_active_lbl.setText(f"● {active}")
        is_active = active > 0
        if self.telemetry_active_lbl.property("active") != is_active:
            self.telemetry_active_lbl.setProperty("active", is_active)
            self.telemetry_active_lbl.style().unpolish(self.telemetry_active_lbl)
            self.telemetry_active_lbl.style().polish(self.telemetry_active_lbl)
        if cpu_percent is not None:
            self.telemetry_cpu_lbl.setText(f"CPU {cpu_percent:.1f}%")
        if ram_percent is not None:
            self.telemetry_ram_lbl.setText(f"RAM {ram_percent:.1f}%")

    def enterEvent(self, event: QEvent) -> None:
        if not self._window._resize_edge:
            self._window.unsetCursor()
        super().enterEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if not isinstance(child, (QPushButton, QLineEdit)):
                self._drag_offset = event.globalPosition().toPoint() - self._window.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            if self._window.isMaximized():
                ratio = event.position().x() / max(1, self.width())
                local_y = int(event.position().y())
                self._window.toggle_maximize()
                new_x = int(self._window.width() * ratio)
                new_y = max(SHADOW_MARGIN, min(local_y + SHADOW_MARGIN, SHADOW_MARGIN + self.height() - 4))
                self._drag_offset = QPoint(new_x, new_y)
            self._window.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            if not isinstance(child, (QPushButton, QLineEdit)):
                self._window.toggle_maximize()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)


class FramelessBaseWindow(QWidget):
    def __init__(self, title: str = "Unified Tool Launcher", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMinimizeButtonHint
            | Qt.WindowType.WindowMaximizeButtonHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        self.setMinimumSize(900, 600)

        self._resize_edge: str = ""
        self._resize_start_pos: QPoint = QPoint()
        self._resize_start_geo: QRect = QRect()
        self._glass_enabled: bool = False
        self._glass_opacity: float = 0.78

        self._outer_layout = QVBoxLayout(self)
        self._outer_layout.setContentsMargins(SHADOW_MARGIN, SHADOW_MARGIN, SHADOW_MARGIN, SHADOW_MARGIN)

        self.container = QFrame(self)
        self.container.setObjectName("WindowContainer")
        self.container.setMouseTracking(True)
        self.container.setMinimumSize(0, 0)
        self.container.setProperty("win_maximized", False)
        self._outer_layout.addWidget(self.container)

        self._container_layout = QVBoxLayout(self.container)
        self._container_layout.setContentsMargins(0, 0, 0, 0)
        self._container_layout.setSpacing(0)

        self.title_bar = CustomTitleBar(self, title=title)
        self.title_bar.setProperty("win_maximized", False)
        self._container_layout.addWidget(self.title_bar)

        self.body_widget = QWidget(self.container)
        self.body_widget.setStyleSheet("background: transparent;")
        self.body_widget.setMouseTracking(True)
        self.body_widget.setMinimumSize(0, 0)
        self._container_layout.addWidget(self.body_widget, 1)

    def set_glass_mode(self, enabled: bool, opacity: float = 0.78) -> None:
        self._glass_enabled = bool(enabled)
        self._glass_opacity = max(0.35, min(0.98, float(opacity)))
        self.update()

    def _sync_maximized_state(self) -> None:
        maximized = self.isMaximized()
        self._resize_edge = ""
        if self.testAttribute(Qt.WidgetAttribute.WA_SetCursor):
            self.unsetCursor()
        if maximized:
            self._outer_layout.setContentsMargins(0, 0, 0, 0)
            self.title_bar.max_btn.setText("❐")
        else:
            self._outer_layout.setContentsMargins(SHADOW_MARGIN, SHADOW_MARGIN, SHADOW_MARGIN, SHADOW_MARGIN)
            self.title_bar.max_btn.setText("□")

        for widget in (self.container, self.title_bar):
            if widget.property("win_maximized") != maximized:
                widget.setProperty("win_maximized", maximized)
                widget.style().unpolish(widget)
                widget.style().polish(widget)

        self._outer_layout.activate()
        self.container.update()
        self.update()

    def toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
        self._sync_maximized_state()

    def paintEvent(self, event: QPaintEvent) -> None:
        if not self.isMaximized():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            base_rect = self.container.geometry()
            layers = 8
            for i in range(1, layers + 1):
                alpha = int(round(30 * (1.0 - (i - 1) / layers) ** 1.6))
                if alpha <= 0:
                    continue
                painter.setBrush(QColor(0, 0, 0, alpha))
                dy = min(2, i)
                r = base_rect.adjusted(-i, -i + dy, i, i + dy)
                radius = 16.0 + i * 0.6
                painter.drawRoundedRect(r, radius, radius)
            if self._glass_enabled:
                sheen = QLinearGradient(base_rect.left(), base_rect.top(), base_rect.left(), base_rect.top() + 180)
                sheen_alpha = int(round((1.0 - self._glass_opacity) * 75 + 14))
                sheen.setColorAt(0.0, QColor(255, 255, 255, min(60, sheen_alpha)))
                sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
                painter.setBrush(sheen)
                painter.drawRoundedRect(base_rect.adjusted(1, 1, -1, -1), 15.0, 15.0)
            painter.end()
        super().paintEvent(event)

    def _hit_test_edge(self, pos: QPoint) -> str:
        if self.isMaximized():
            return ""
        m = self._outer_layout.contentsMargins()
        r = self.rect().adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        left = abs(pos.x() - r.left()) <= RESIZE_MARGIN
        right = abs(pos.x() - r.right()) <= RESIZE_MARGIN
        top = abs(pos.y() - r.top()) <= RESIZE_MARGIN
        bottom = abs(pos.y() - r.bottom()) <= RESIZE_MARGIN

        edge = ""
        if top:
            edge += "t"
        elif bottom:
            edge += "b"
        if left:
            edge += "l"
        elif right:
            edge += "r"
        return edge

    def _cursor_for_edge(self, edge: str) -> Qt.CursorShape:
        if edge in ("tl", "br"):
            return Qt.CursorShape.SizeFDiagCursor
        if edge in ("tr", "bl"):
            return Qt.CursorShape.SizeBDiagCursor
        if edge in ("l", "r"):
            return Qt.CursorShape.SizeHorCursor
        if edge in ("t", "b"):
            return Qt.CursorShape.SizeVerCursor
        return Qt.CursorShape.ArrowCursor

    def _edge_to_qt_edges(self, edge: str) -> Qt.Edge:
        edges = Qt.Edge(0)
        if "t" in edge:
            edges |= Qt.Edge.TopEdge
        elif "b" in edge:
            edges |= Qt.Edge.BottomEdge
        if "l" in edge:
            edges |= Qt.Edge.LeftEdge
        elif "r" in edge:
            edges |= Qt.Edge.RightEdge
        return edges

    def _update_hover_cursor(self, pos: QPoint) -> None:
        if self._resize_edge:
            return
        edge = self._hit_test_edge(pos)
        if edge:
            desired = self._cursor_for_edge(edge)
            if not self.testAttribute(Qt.WidgetAttribute.WA_SetCursor) or self.cursor().shape() != desired:
                self.setCursor(desired)
        elif self.testAttribute(Qt.WidgetAttribute.WA_SetCursor):
            self.unsetCursor()

    def event(self, event: QEvent) -> bool:
        etype = event.type()
        if etype == QEvent.Type.HoverMove:
            self._update_hover_cursor(event.position().toPoint())
        elif etype == QEvent.Type.HoverLeave:
            if not self._resize_edge and self.testAttribute(Qt.WidgetAttribute.WA_SetCursor):
                self.unsetCursor()
        return super().event(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            edge = self._hit_test_edge(event.position().toPoint())
            if edge:
                wh = self.windowHandle()
                if wh is not None and wh.startSystemResize(self._edge_to_qt_edges(edge)):
                    self._resize_edge = ""
                    event.accept()
                    return
                self._resize_edge = edge
                self._resize_start_pos = event.globalPosition().toPoint()
                self._resize_start_geo = self.geometry()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._resize_edge and event.buttons() & Qt.MouseButton.LeftButton:
            delta = event.globalPosition().toPoint() - self._resize_start_pos
            geo = QRect(self._resize_start_geo)
            min_w = self.minimumWidth()
            min_h = self.minimumHeight()

            if "r" in self._resize_edge:
                geo.setWidth(max(min_w, geo.width() + delta.x()))
            if "b" in self._resize_edge:
                geo.setHeight(max(min_h, geo.height() + delta.y()))
            if "l" in self._resize_edge:
                new_left = geo.left() + delta.x()
                if geo.right() - new_left + 1 >= min_w:
                    geo.setLeft(new_left)
            if "t" in self._resize_edge:
                new_top = geo.top() + delta.y()
                if geo.bottom() - new_top + 1 >= min_h:
                    geo.setTop(new_top)

            self.setGeometry(geo)
            event.accept()
            return

        self._update_hover_cursor(event.position().toPoint())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._resize_edge = ""
        if self.testAttribute(Qt.WidgetAttribute.WA_SetCursor):
            self.unsetCursor()
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        if not self._resize_edge and self.testAttribute(Qt.WidgetAttribute.WA_SetCursor):
            self.unsetCursor()
        super().leaveEvent(event)

    def hideEvent(self, event: QEvent) -> None:
        self._resize_edge = ""
        if self.testAttribute(Qt.WidgetAttribute.WA_SetCursor):
            self.unsetCursor()
        super().hideEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        etype = event.type()
        if etype == QEvent.Type.WindowStateChange:
            self._resize_edge = ""
            if self.testAttribute(Qt.WidgetAttribute.WA_SetCursor):
                self.unsetCursor()
            self._sync_maximized_state()
        elif etype == QEvent.Type.ActivationChange and not self.isActiveWindow():
            self._resize_edge = ""
            if self.testAttribute(Qt.WidgetAttribute.WA_SetCursor):
                self.unsetCursor()
        super().changeEvent(event)
