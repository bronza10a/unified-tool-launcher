"""Native PyQt6 Network Diagnostics view integrating Wi-Fi & LAN Doctor v3.0."""

from __future__ import annotations

import json
import math
import subprocess
import threading
import time
import webbrowser
from typing import Any

from PyQt6.QtCore import QPointF, QRectF, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from src.models import ThemeConfig
from src.net_doctor import advisor, history_store, reporter, scanner, speedtest_engine, system_actions
from src.ui.net_advanced_widget import NetAdvancedToolsWidget
from src.ui.widgets import StyledMenu


def _rgba(hex_color: str, alpha: int) -> QColor:
    c = QColor(hex_color)
    if not c.isValid():
        c = QColor("#6C8CFF")
    c.setAlpha(max(0, min(255, alpha)))
    return c


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.hide()
            w.setParent(None)
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


def _make_table(headers: list[str], stretch_col: int = -1) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setWordWrap(False)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.verticalHeader().setVisible(False)
    hdr = table.horizontalHeader()
    for i in range(len(headers)):
        mode = QHeaderView.ResizeMode.Stretch if i == stretch_col else QHeaderView.ResizeMode.Interactive
        hdr.setSectionResizeMode(i, mode)
    if 0 <= stretch_col < len(headers):
        hdr_item = table.horizontalHeaderItem(stretch_col)
        if hdr_item is not None:
            hdr_item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return table


def _fit_table_columns(table: QTableWidget, min_widths: tuple[int, ...]) -> None:
    fm = QFontMetrics(table.font())
    h_fm = QFontMetrics(table.horizontalHeader().font())
    for col, min_w in enumerate(min_widths):
        if col >= table.columnCount():
            break
        if table.horizontalHeader().sectionResizeMode(col) == QHeaderView.ResizeMode.Stretch:
            continue
        hdr_item = table.horizontalHeaderItem(col)
        hdr_text = hdr_item.text() if hdr_item is not None else ""
        needed = max(min_w, h_fm.horizontalAdvance(hdr_text) + 28)
        for row in range(table.rowCount()):
            item = table.item(row, col)
            if item is not None:
                needed = max(needed, fm.horizontalAdvance(item.text()) + 28)
        table.setColumnWidth(col, min(needed, 340))


def _set_cell(table: QTableWidget, row: int, col: int, text: str, align_right: bool = False, color: str | None = None) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setToolTip(text)
    if align_right:
        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    if color:
        item.setForeground(QColor(color))
    table.setItem(row, col, item)
    return item


class ScoreGaugeWidget(QWidget):
    """Circular 0..100 network score gauge painted with ThemeConfig colors."""

    def __init__(self, theme: ThemeConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = theme
        self._score: int | None = None
        self.setFixedSize(118, 118)

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        self.update()

    def set_score(self, score: int | None) -> None:
        self._score = None if score is None else max(0, min(100, int(score)))
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(12, 12, self.width() - 24, self.height() - 24)
        track_pen = QPen(QColor(self._theme.border_color), 10, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(track_pen)
        p.drawArc(rect, 0, 360 * 16)

        if self._score is not None:
            if self._score >= 80:
                arc_color = QColor(self._theme.status_running)
            elif self._score >= 60:
                arc_color = QColor(self._theme.status_pending)
            else:
                arc_color = QColor(self._theme.status_error)
            arc_pen = QPen(arc_color, 10, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            p.setPen(arc_pen)
            span_angle = int(round(-360 * 16 * (self._score / 100.0)))
            p.drawArc(rect, 90 * 16, span_angle)

        p.setPen(QColor(self._theme.text_primary))
        p.setFont(QFont("Segoe UI", 22, QFont.Weight.Bold))
        val_txt = "--" if self._score is None else str(self._score)
        p.drawText(QRectF(0, 28, self.width(), 40), Qt.AlignmentFlag.AlignCenter, val_txt)

        p.setPen(QColor(self._theme.text_secondary))
        p.setFont(QFont("Segoe UI", 10))
        p.drawText(QRectF(0, 66, self.width(), 22), Qt.AlignmentFlag.AlignCenter, "/ 100")
        p.end()


class SpectrumWidget(QWidget):
    """Interactive 2.4 / 5 GHz Wi-Fi spectrum bell curve chart with tooltips."""

    _CH_24 = list(range(1, 14))
    _CH_5 = [36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116, 120, 124, 128, 132, 136, 140, 144, 149, 153, 157, 161, 165]

    def __init__(self, theme: ThemeConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = theme
        self._band = "5"
        self._neighbors: list[dict[str, Any]] = []
        self._my_bssid = ""
        self._hits: list[tuple[QPainterPath, str]] = []
        self.setMinimumHeight(210)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        self.update()

    def set_data(self, band: str, neighbors: list[dict[str, Any]], my_bssid: str = "") -> None:
        self._band = band
        self._neighbors = list(neighbors)
        self._my_bssid = (my_bssid or "").lower()
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._hits.clear()

        w = float(self.width())
        h = float(self.height())
        pad_l, pad_r, pad_t, pad_b = 44.0, 20.0, 22.0, 30.0
        pw = max(10.0, w - pad_l - pad_r)
        ph = max(10.0, h - pad_t - pad_b)
        y_base = pad_t + ph

        channels = self._CH_24 if self._band == "2.4" else self._CH_5

        def ch_to_x(ch: int) -> float:
            if self._band == "2.4":
                return pad_l + ((ch - 1) / 12.0) * pw
            idx = channels.index(ch) if ch in channels else min(range(len(channels)), key=lambda i: abs(channels[i] - ch))
            return pad_l + (idx / max(1, len(channels) - 1)) * pw

        def rssi_to_y(rssi: float) -> float:
            clamped = max(-95.0, min(-30.0, float(rssi)))
            return pad_t + ((-30.0 - clamped) / 65.0) * ph

        # Gridlines
        p.setFont(QFont("Segoe UI", 9))
        grid_pen = QPen(_rgba(self._theme.text_secondary, 45), 1, Qt.PenStyle.DashLine)
        for dbm in (-30, -50, -70, -90):
            y = rssi_to_y(dbm)
            p.setPen(grid_pen)
            p.drawLine(QPointF(pad_l, y), QPointF(w - pad_r, y))
            p.setPen(QColor(self._theme.text_secondary))
            p.drawText(QRectF(0, y - 8, pad_l - 8, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, str(dbm))

        p.setPen(QPen(QColor(self._theme.border_color), 1))
        p.drawLine(QPointF(pad_l, y_base), QPointF(w - pad_r, y_base))

        for idx, ch in enumerate(channels):
            if self._band == "2.4" or idx % 2 == 0 or ch in (36, 48, 149, 161):
                cx = ch_to_x(ch)
                p.setPen(QColor(self._theme.text_secondary))
                p.drawText(QRectF(cx - 16, y_base + 5, 32, 18), Qt.AlignmentFlag.AlignCenter, str(ch))

        filtered = [
            n for n in self._neighbors
            if ((1 <= int(n.get("channel") or 0) <= 14) if self._band == "2.4" else (int(n.get("channel") or 0) >= 32))
        ]
        filtered.sort(key=lambda n: float(n.get("rssi_dbm") or -100.0), reverse=True)

        if not filtered:
            p.setPen(QColor(self._theme.text_secondary))
            p.setFont(QFont("Segoe UI", 11))
            p.drawText(QRectF(0, 0, w, h), Qt.AlignmentFlag.AlignCenter, f"Сети в диапазоне {self._band} ГГц не обнаружены")
            p.end()
            return

        palette = [self._theme.accent, "#38BDF8", "#A78BFA", self._theme.status_pending, "#FB7185", "#60A5FA"]
        span_w = (pw / max(8, len(channels))) * (1.8 if self._band == "2.4" else 0.95)
        placed_labels: list[tuple[float, float]] = []

        for idx, n in enumerate(filtered):
            ch = int(n.get("channel") or 0)
            rssi = float(n.get("rssi_dbm") if n.get("rssi_dbm") is not None else -88)
            bssid = str(n.get("bssid") or "").lower()
            is_mine = bool(self._my_bssid and bssid == self._my_bssid)
            col_hex = self._theme.status_running if is_mine else palette[idx % len(palette)]
            cx = ch_to_x(ch)
            yt = rssi_to_y(rssi)

            path = QPainterPath()
            path.moveTo(cx - span_w, y_base)
            path.quadTo(cx - span_w * 0.4, yt, cx, yt)
            path.quadTo(cx + span_w * 0.4, yt, cx + span_w, y_base)

            fill_col = _rgba(col_hex, 58 if is_mine else 24)
            p.fillPath(path, fill_col)
            p.setPen(QPen(QColor(col_hex), 2.4 if is_mine else 1.5))
            p.drawPath(path)

            tip = f"{n.get('ssid', '?')} • ch {ch} • {int(round(rssi))} dBm ({n.get('rssi_source', 'est')}) • {n.get('vendor', '')}"
            self._hits.append((path, tip))

            ly = max(pad_t + 2.0, yt - 17.0)
            collide = any(abs(cx - px) < 92 and abs(ly - py) < 16 for px, py in placed_labels)
            if is_mine or not collide:
                placed_labels.append((cx, ly))
                ssid_txt = str(n.get("ssid") or "Hidden")[:14]
                if is_mine:
                    ssid_txt = f"★ {ssid_txt}"
                p.setPen(QColor(col_hex))
                p.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold if is_mine else QFont.Weight.Medium))
                p.drawText(QRectF(cx - 58, ly, 116, 16), Qt.AlignmentFlag.AlignCenter, ssid_txt)

        p.end()

    def mouseMoveEvent(self, event) -> None:
        pt = event.position()
        for path, tip in reversed(self._hits):
            if path.contains(pt):
                QToolTip.showText(event.globalPosition().toPoint(), tip, self)
                return
        QToolTip.hideText()
        super().mouseMoveEvent(event)


class LivePingChartWidget(QWidget):
    """Real-time LAN (router) & WAN (1.1.1.1) latency chart."""

    def __init__(self, theme: ThemeConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = theme
        self._lan: list[float | None] = []
        self._wan: list[float | None] = []
        self.setMinimumHeight(230)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        self.update()

    def set_series(self, lan: list[float | None], wan: list[float | None]) -> None:
        self._lan = list(lan)
        self._wan = list(wan)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        pad_l, pad_r, pad_t, pad_b = 48.0, 20.0, 28.0, 24.0
        pw = max(10.0, w - pad_l - pad_r)
        ph = max(10.0, h - pad_t - pad_b)

        vals = [v for v in (self._lan + self._wan) if v is not None]
        max_ms = min(250.0, max(30.0, (max(vals) if vals else 30.0) * 1.25))

        p.setFont(QFont("Segoe UI", 9))
        grid_pen = QPen(_rgba(self._theme.text_secondary, 45), 1, Qt.PenStyle.DashLine)
        for i in range(5):
            y = pad_t + (ph * i) / 4.0
            v = int(round(max_ms * (1.0 - i / 4.0)))
            p.setPen(grid_pen)
            p.drawLine(QPointF(pad_l, y), QPointF(w - pad_r, y))
            p.setPen(QColor(self._theme.text_secondary))
            p.drawText(QRectF(0, y - 8, pad_l - 8, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{v}")

        # Legend
        lan_col = QColor(self._theme.status_running)
        wan_col = QColor(self._theme.accent)
        err_col = QColor(self._theme.status_error)

        p.setPen(lan_col)
        p.setFont(QFont("Segoe UI", 10, QFont.Weight.DemiBold))
        p.drawText(QPointF(pad_l, 16), "● LAN (роутер)")
        p.setPen(wan_col)
        p.drawText(QPointF(pad_l + 125, 16), "● WAN (1.1.1.1)")

        if not self._lan and not self._wan:
            p.setPen(QColor(self._theme.text_secondary))
            p.setFont(QFont("Segoe UI", 11))
            p.drawText(QRectF(pad_l, pad_t, pw, ph), Qt.AlignmentFlag.AlignCenter, "Нажмите «Запустить монитор» для измерения пинга в реальном времени")
            p.end()
            return

        def draw_series(series: list[float | None], color: QColor, mark_spikes: bool) -> None:
            if not series:
                return
            step = pw / max(1, min(59, len(series) - 1)) if len(series) > 1 else 0.0
            path = QPainterPath()
            started = False
            pen = QPen(color, 2.2)
            for idx, v in enumerate(series):
                x = pad_l + idx * step
                if v is None:
                    p.setPen(QPen(_rgba(self._theme.status_error, 140), 2))
                    p.drawLine(QPointF(x, pad_t), QPointF(x, pad_t + ph))
                    if started:
                        p.setPen(pen)
                        p.drawPath(path)
                        path = QPainterPath()
                        started = False
                else:
                    y = pad_t + ph * (1.0 - min(max_ms, float(v)) / max_ms)
                    pt = QPointF(x, y)
                    if not started:
                        path.moveTo(pt)
                        started = True
                    else:
                        path.lineTo(pt)
                    if mark_spikes and v > 15.0:
                        p.setBrush(err_col)
                        p.setPen(Qt.PenStyle.NoPen)
                        p.drawEllipse(pt, 3.5, 3.5)
                        p.setBrush(Qt.BrushStyle.NoBrush)
            if started:
                p.setPen(pen)
                p.drawPath(path)

        draw_series(self._wan, wan_col, False)
        draw_series(self._lan, lan_col, True)
        p.end()


class NetworkDiagnosticsView(QWidget):
    """Full native PyQt6 page integrating Wi-Fi & LAN Doctor Optimizer v3.0."""

    progress_updated = pyqtSignal(int, str, object)
    scan_finished = pyqtSignal(object, object, str, str)
    speedtest_finished = pyqtSignal(object, str)
    live_ping_point = pyqtSignal(object, object)
    batch_fix_finished = pyqtSignal(object)
    arp_scan_finished = pyqtSignal(object, str)
    wlan_mode_finished = pyqtSignal(bool, str)

    def __init__(self, theme: ThemeConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = theme
        self._data: dict[str, Any] | None = None
        self._analysis: dict[str, Any] | None = None
        self._current_audit_id: str | None = None
        self._last_speedtest: dict[str, Any] | None = None
        self._cached_gateway_ip = ""
        self._busy = False
        self._wlan_busy = False
        self._btn_default_texts: dict[QPushButton, str] = {}
        self._diag_filter = "ALL"
        self._rf_band = "5"
        self._selected_actions: set[str] = set()
        self._live_lan: list[float | None] = []
        self._live_wan: list[float | None] = []
        self._live_in_flight = False
        self._history_items: list[dict[str, Any]] = []
        self._wlan_guard = system_actions.WlanGameModeGuard()

        self._live_timer = QTimer(self)
        self._live_timer.setInterval(1000)
        self._live_timer.timeout.connect(self._tick_live_ping)

        # Wire thread-safe signals
        self.progress_updated.connect(self._on_progress_updated)
        self.scan_finished.connect(self._on_scan_finished)
        self.speedtest_finished.connect(self._on_speedtest_finished)
        self.live_ping_point.connect(self._on_live_ping_point)
        self.batch_fix_finished.connect(self._on_batch_fix_finished)
        self.arp_scan_finished.connect(self._on_arp_scan_finished)
        self.wlan_mode_finished.connect(self._on_wlan_mode_finished)

        self._build_ui()
        self._load_history()
        self._update_wlan_btn()

    # ---- UI Construction ----
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 14)
        root.setSpacing(10)

        # Header (two rows: full-width title/subtitle + action toolbar)
        hdr_text = QVBoxLayout()
        hdr_text.setSpacing(4)
        self.title_label = QLabel("Диагностика сети")
        self.title_label.setObjectName("PageTitle")
        self.title_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.subtitle_label = QLabel("Wi-Fi & LAN Doctor — запустите аудит сети или тест скорости")
        self.subtitle_label.setObjectName("PageSubtitle")
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.subtitle_label.setContentsMargins(0, 2, 0, 2)
        hdr_text.addWidget(self.title_label)
        hdr_text.addWidget(self.subtitle_label)
        root.addLayout(hdr_text)

        actions_row = QHBoxLayout()
        actions_row.setSpacing(8)

        self.btn_scan = QPushButton("Аудит (~5 с)")
        self.btn_scan.setObjectName("AccentBtn")
        self.btn_scan.clicked.connect(lambda: self._start_scan(with_speedtest=False))

        self.btn_speed = QPushButton("Speedtest & Bloat")
        self.btn_speed.clicked.connect(self._start_speedtest_only)

        self.btn_scan_all = QPushButton("Всё вместе")
        self.btn_scan_all.clicked.connect(lambda: self._start_scan(with_speedtest=True))

        self.btn_router = QPushButton("Роутер")
        self.btn_router.setToolTip("Открыть веб-интерфейс шлюза")
        self.btn_router.clicked.connect(self._open_router)

        self.btn_ncpa = QPushButton("Сеть")
        self.btn_ncpa.setToolTip("Открыть сетевые подключения Windows (ncpa.cpl)")
        self.btn_ncpa.clicked.connect(self._open_ncpa)

        self.btn_export = QPushButton("Экспорт ▾")
        export_menu = StyledMenu(self)
        export_menu.addAction("HTML-отчёт...").triggered.connect(lambda: self._export_report("html"))
        export_menu.addAction("Word-отчёт (.docx)...").triggered.connect(lambda: self._export_report("docx"))
        export_menu.addAction("JSON-данные...").triggered.connect(lambda: self._export_report("json"))
        self.btn_export.setMenu(export_menu)

        for b in (self.btn_scan, self.btn_speed, self.btn_scan_all):
            actions_row.addWidget(b)
        actions_row.addStretch(1)
        for b in (self.btn_router, self.btn_ncpa, self.btn_export):
            actions_row.addWidget(b)
        root.addLayout(actions_row)

        # Progress row
        prog_row = QHBoxLayout()
        prog_row.setSpacing(10)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_label = QLabel("Готов к сканированию")
        self.progress_label.setObjectName("ToolMeta")
        prog_row.addWidget(self.progress_bar, 1)
        prog_row.addWidget(self.progress_label)
        root.addLayout(prog_row)

        # Tabs
        self.tabs = QTabWidget()
        self.tabs.tabBar().setUsesScrollButtons(True)
        self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
        self.tabs.addTab(self._build_overview_tab(), "Обзор и фиксы")
        self.tabs.addTab(self._build_diag_tab(), "Диагностика")
        self.tabs.addTab(self._build_speed_tab(), "Скорость и Bloat")
        self.tabs.addTab(self._build_rf_tab(), "Радиоэфир")
        self.tabs.addTab(self._build_live_tab(), "Live-Монитор")
        self.tabs.addTab(self._build_dns_tab(), "Пинг и DNS")
        self.tabs.addTab(self._build_ports_tab(), "Порты, NAT и LAN")
        self.tabs.addTab(self._build_history_tab(), "История До/После")
        self.advanced_tools = NetAdvancedToolsWidget(self._theme, self)
        self.tabs.addTab(self.advanced_tools, "Пинг / DNS / LAN / Порты")
        root.addWidget(self.tabs, 1)

    def _make_kpi_card(self, title: str) -> tuple[QFrame, QLabel, QLabel]:
        card = QFrame()
        card.setObjectName("PanelCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(4)
        lbl = QLabel(title)
        lbl.setObjectName("ToolMeta")
        lbl.setStyleSheet("font-size: 10px; font-weight: 700; letter-spacing: 0.6px;")
        val = QLabel("—")
        val.setStyleSheet("font-size: 17px; font-weight: 700;")
        sub = QLabel("—")
        sub.setObjectName("ToolMeta")
        sub.setWordWrap(True)
        cl.addWidget(lbl)
        cl.addWidget(val)
        cl.addWidget(sub)
        return card, val, sub

    def _build_overview_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        hero = QHBoxLayout()
        hero.setSpacing(12)

        score_card = QFrame()
        score_card.setObjectName("PanelCard")
        sl = QHBoxLayout(score_card)
        sl.setContentsMargins(14, 10, 18, 10)
        sl.setSpacing(14)
        self.score_gauge = ScoreGaugeWidget(self._theme, score_card)
        sl.addWidget(self.score_gauge)
        sm = QVBoxLayout()
        sm.setSpacing(4)
        self.score_title = QLabel("Ожидает аудита")
        self.score_title.setStyleSheet("font-size: 16px; font-weight: 700;")
        self.score_summary = QLabel("Нажмите «Аудит (~5 с)» для полной проверки сети.")
        self.score_summary.setObjectName("ToolMeta")
        self.score_summary.setWordWrap(True)
        sm.addStretch(1)
        sm.addWidget(self.score_title)
        sm.addWidget(self.score_summary)
        sm.addStretch(1)
        sl.addLayout(sm, 1)
        hero.addWidget(score_card, 2)

        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(10)
        c1, self.kpi_sig_val, self.kpi_sig_sub = self._make_kpi_card("СИГНАЛ / СКОРОСТЬ")
        c2, self.kpi_lan_val, self.kpi_lan_sub = self._make_kpi_card("РОУТЕР (LAN ICMP)")
        c3, self.kpi_wan_val, self.kpi_wan_sub = self._make_kpi_card("ИНТЕРНЕТ (WAN 1.1.1.1)")
        c4, self.kpi_bloat_val, self.kpi_bloat_sub = self._make_kpi_card("BUFFERBLOAT / ПРОФИЛЬ")
        kpi_grid.addWidget(c1, 0, 0)
        kpi_grid.addWidget(c2, 0, 1)
        kpi_grid.addWidget(c3, 1, 0)
        kpi_grid.addWidget(c4, 1, 1)
        hero.addLayout(kpi_grid, 3)
        layout.addLayout(hero)

        # Batch fixes bar
        self.batch_bar = QFrame()
        self.batch_bar.setObjectName("PanelCard")
        bl = QHBoxLayout(self.batch_bar)
        bl.setContentsMargins(16, 10, 16, 10)
        b_col = QVBoxLayout()
        b_col.setSpacing(2)
        b_t = QLabel("Пакетные исправления (1 запрос UAC)")
        b_t.setObjectName("SectionTitle")
        b_h = QLabel("Отметьте нужные действия галочками и примените за один раз")
        b_h.setObjectName("ToolMeta")
        b_col.addWidget(b_t)
        b_col.addWidget(b_h)
        bl.addLayout(b_col, 1)
        self.btn_apply_batch = QPushButton("Применить выбранные")
        self.btn_apply_batch.setObjectName("AccentBtn")
        self.btn_apply_batch.clicked.connect(self._apply_selected_fixes)
        bl.addWidget(self.btn_apply_batch)
        self.batch_bar.hide()
        layout.addWidget(self.batch_bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        host = QWidget()
        self.recs_layout = QVBoxLayout(host)
        self.recs_layout.setContentsMargins(0, 0, 6, 8)
        self.recs_layout.setSpacing(10)
        scroll.setWidget(host)
        layout.addWidget(scroll, 1)
        return page

    def _build_diag_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)

        filters = QHBoxLayout()
        filters.setSpacing(6)
        self._diag_filter_btns: dict[str, QPushButton] = {}
        for key, label in (("ALL", "Все проверки"), ("ISSUES", "Проблемы"), ("INFO", "Инфо"), ("OK", "В норме")):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(key == "ALL")
            btn.clicked.connect(lambda _c=False, k=key: self._set_diag_filter(k))
            self._diag_filter_btns[key] = btn
            filters.addWidget(btn)
        filters.addStretch(1)
        layout.addLayout(filters)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        host = QWidget()
        self.diag_layout = QVBoxLayout(host)
        self.diag_layout.setContentsMargins(0, 0, 6, 8)
        self.diag_layout.setSpacing(10)
        scroll.setWidget(host)
        layout.addWidget(scroll, 1)
        return page

    def _build_speed_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        card = QFrame()
        card.setObjectName("PanelCard")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(20, 18, 20, 18)
        cl.setSpacing(16)

        cards_row = QHBoxLayout()
        cards_row.setSpacing(14)
        dl_card, self.sp_dl_val, self.sp_dl_sub = self._make_kpi_card("DOWNLOAD")
        ul_card, self.sp_ul_val, self.sp_ul_sub = self._make_kpi_card("UPLOAD")
        gr_card, self.sp_grade_val, self.sp_grade_sub = self._make_kpi_card("BUFFERBLOAT (WAVEFORM)")
        self.sp_dl_val.setText("--")
        self.sp_dl_sub.setText("Mbps")
        self.sp_ul_val.setText("--")
        self.sp_ul_sub.setText("Mbps")
        self.sp_grade_val.setText("—")
        self.sp_grade_sub.setText("Waveform Grade")
        for w in (dl_card, ul_card, gr_card):
            cards_row.addWidget(w, 1)
        cl.addLayout(cards_row)

        bars_grid = QGridLayout()
        bars_grid.setSpacing(10)
        self._speed_bars: dict[str, tuple[QProgressBar, QLabel]] = {}
        for row, (key, label) in enumerate((
            ("idle", "Idle (1.1.1.1)"),
            ("dl", "Download Loaded"),
            ("ul", "Upload Loaded"),
        )):
            bars_grid.addWidget(QLabel(label), row, 0)
            bar = QProgressBar()
            bar.setRange(0, 1000)
            bar.setValue(0)
            bar.setTextVisible(False)
            val_lbl = QLabel("—")
            val_lbl.setMinimumWidth(72)
            val_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            bars_grid.addWidget(bar, row, 1)
            bars_grid.addWidget(val_lbl, row, 2)
            self._speed_bars[key] = (bar, val_lbl)
        cl.addLayout(bars_grid)

        act_row = QHBoxLayout()
        self.btn_run_speed_tab = QPushButton("▶ Запустить Speedtest и Bufferbloat (~15 с)")
        self.btn_run_speed_tab.setObjectName("AccentBtn")
        self.btn_run_speed_tab.clicked.connect(self._start_speedtest_only)
        act_row.addStretch(1)
        act_row.addWidget(self.btn_run_speed_tab)
        act_row.addStretch(1)
        cl.addLayout(act_row)

        layout.addWidget(card)
        layout.addStretch(1)
        return page

    def _build_rf_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)

        spec_card = QFrame()
        spec_card.setObjectName("PanelCard")
        sl = QVBoxLayout(spec_card)
        sl.setContentsMargins(16, 12, 16, 12)
        sl.setSpacing(8)

        tb = QHBoxLayout()
        self.btn_band_5 = QPushButton("5 GHz")
        self.btn_band_5.setCheckable(True)
        self.btn_band_5.setChecked(True)
        self.btn_band_5.clicked.connect(lambda: self._set_rf_band("5"))
        self.btn_band_24 = QPushButton("2.4 GHz")
        self.btn_band_24.setCheckable(True)
        self.btn_band_24.clicked.connect(lambda: self._set_rf_band("2.4"))
        tb.addWidget(self.btn_band_5)
        tb.addWidget(self.btn_band_24)
        tb.addStretch(1)
        self.rf_best_lbl = QLabel("★ —")
        self.rf_best_lbl.setObjectName("AdminBadge")
        self.rf_src_lbl = QLabel("—")
        self.rf_src_lbl.setObjectName("ToolMeta")
        tb.addWidget(self.rf_best_lbl)
        tb.addWidget(self.rf_src_lbl)
        sl.addLayout(tb)

        self.spectrum = SpectrumWidget(self._theme, spec_card)
        sl.addWidget(self.spectrum)
        layout.addWidget(spec_card)

        tbl_card = QFrame()
        tbl_card.setObjectName("PanelCard")
        tl = QVBoxLayout(tbl_card)
        tl.setContentsMargins(14, 10, 14, 12)
        tl.setSpacing(8)
        self.rf_search = QLineEdit()
        self.rf_search.setPlaceholderText("Поиск SSID / MAC / вендора...")
        self.rf_search.textChanged.connect(self._render_rf_table)
        tl.addWidget(self.rf_search)
        self.rf_table = _make_table(["SSID", "BSSID", "Канал", "Сигнал (RSSI)", "Производитель"], stretch_col=4)
        tl.addWidget(self.rf_table, 1)
        layout.addWidget(tbl_card, 1)
        return page

    def _build_live_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)

        ctrl = QFrame()
        ctrl.setObjectName("PanelCard")
        cl = QHBoxLayout(ctrl)
        cl.setContentsMargins(14, 10, 14, 10)
        cl.setSpacing(8)

        self.btn_live_toggle = QPushButton("▶ Запустить монитор")
        self.btn_live_toggle.setObjectName("AccentBtn")
        self.btn_live_toggle.clicked.connect(self._toggle_live)
        btn_reset = QPushButton("Сбросить")
        btn_reset.clicked.connect(self._reset_live)
        cl.addWidget(self.btn_live_toggle)
        cl.addWidget(btn_reset)
        cl.addStretch(1)

        self.wlan_timer_combo = QComboBox()
        self.wlan_timer_combo.addItem("1 ч", 60)
        self.wlan_timer_combo.addItem("2 ч", 120)
        self.wlan_timer_combo.addItem("4 ч", 240)
        self.wlan_timer_combo.addItem("До закрытия", 0)
        self.wlan_timer_combo.setCurrentIndex(1)
        self.btn_wlan_mode = QPushButton("Игровой режим Wi-Fi")
        self.btn_wlan_mode.clicked.connect(self._toggle_wlan_game_mode)
        cl.addWidget(self.wlan_timer_combo)
        cl.addWidget(self.btn_wlan_mode)
        layout.addWidget(ctrl)

        self.wlan_warn_label = QLabel(
            "Внимание: при включении Игрового режима отключается фоновый поиск сетей — после обрыва Wi-Fi не переподключится сам. "
            "При закрытии программы или истечении таймера режим автоматически вернётся в обычный."
        )
        self.wlan_warn_label.setObjectName("ToolMeta")
        self.wlan_warn_label.setWordWrap(True)
        layout.addWidget(self.wlan_warn_label)

        k_row = QHBoxLayout()
        k_row.setSpacing(10)
        c1, self.live_lan_val, _ = self._make_kpi_card("LAN (РОУТЕР)")
        c2, self.live_wan_val, _ = self._make_kpi_card("WAN (1.1.1.1)")
        c3, self.live_jit_val, _ = self._make_kpi_card("ДЖИТТЕР LAN")
        c4, self.live_spike_val, _ = self._make_kpi_card("ПИКИ >15 мс / ПОТЕРИ")
        for w in (c1, c2, c3, c4):
            k_row.addWidget(w, 1)
        layout.addLayout(k_row)

        chart_card = QFrame()
        chart_card.setObjectName("PanelCard")
        chl = QVBoxLayout(chart_card)
        chl.setContentsMargins(14, 12, 14, 12)
        self.live_chart = LivePingChartWidget(self._theme, chart_card)
        chl.addWidget(self.live_chart)
        layout.addWidget(chart_card, 1)
        return page

    def _build_dns_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(12)
        lan_card = QFrame()
        lan_card.setObjectName("PanelCard")
        ll = QVBoxLayout(lan_card)
        ll.setContentsMargins(16, 14, 16, 14)
        lt = QLabel("Роутер (LAN, IcmpSendEcho)")
        lt.setObjectName("SectionTitle")
        self.lan_stats_lbl = QLabel("—")
        self.lan_stats_lbl.setWordWrap(True)
        ll.addWidget(lt)
        ll.addWidget(self.lan_stats_lbl)
        top.addWidget(lan_card, 1)

        wan_card = QFrame()
        wan_card.setObjectName("PanelCard")
        wl = QVBoxLayout(wan_card)
        wl.setContentsMargins(16, 14, 16, 14)
        wt = QLabel("Интернет (WAN 1.1.1.1)")
        wt.setObjectName("SectionTitle")
        self.wan_stats_lbl = QLabel("—")
        self.wan_stats_lbl.setWordWrap(True)
        wl.addWidget(wt)
        wl.addWidget(self.wan_stats_lbl)
        top.addWidget(wan_card, 1)
        layout.addLayout(top)

        dns_card = QFrame()
        dns_card.setObjectName("PanelCard")
        dl = QVBoxLayout(dns_card)
        dl.setContentsMargins(16, 14, 16, 14)
        dl.setSpacing(10)
        dh = QHBoxLayout()
        dt = QLabel("UDP-бенчмарк DNS серверов (порт 53)")
        dt.setObjectName("SectionTitle")
        dh.addWidget(dt, 1)
        btn_apply_dns = QPushButton("Применить лучший DNS")
        btn_apply_dns.setObjectName("AccentBtn")
        btn_apply_dns.clicked.connect(lambda: self._run_fixes(["APPLY_FASTEST_DNS"]))
        btn_reset_dns = QPushButton("Авто-DNS (DHCP)")
        btn_reset_dns.clicked.connect(lambda: self._run_fixes(["RESET_AUTO_DNS"]))
        dh.addWidget(btn_apply_dns)
        dh.addWidget(btn_reset_dns)
        dl.addLayout(dh)

        self.dns_bars_layout = QVBoxLayout()
        self.dns_bars_layout.setSpacing(8)
        dl.addLayout(self.dns_bars_layout)
        layout.addWidget(dns_card)
        layout.addStretch(1)
        return page

    def _build_ports_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(12)

        ports_card = QFrame()
        ports_card.setObjectName("PanelCard")
        pl = QVBoxLayout(ports_card)
        pl.setContentsMargins(14, 12, 14, 12)
        pt = QLabel("Порты шлюза / роутера")
        pt.setObjectName("SectionTitle")
        self.ports_table = _make_table(["Порт", "Служба", "Статус", "Оценка"], stretch_col=3)
        pl.addWidget(pt)
        pl.addWidget(self.ports_table, 1)
        top.addWidget(ports_card, 1)

        nat_card = QFrame()
        nat_card.setObjectName("PanelCard")
        nl = QVBoxLayout(nat_card)
        nl.setContentsMargins(14, 12, 14, 12)
        nt = QLabel("Нагрузка на NAT")
        nt.setObjectName("SectionTitle")
        self.nat_summary_lbl = QLabel("—")
        self.nat_summary_lbl.setObjectName("ToolMeta")
        self.nat_table = _make_table(["Процесс", "NAT", "Тип"], stretch_col=0)
        nl.addWidget(nt)
        nl.addWidget(self.nat_summary_lbl)
        nl.addWidget(self.nat_table, 1)
        top.addWidget(nat_card, 1)
        layout.addLayout(top, 1)

        lan_card = QFrame()
        lan_card.setObjectName("PanelCard")
        ll = QVBoxLayout(lan_card)
        ll.setContentsMargins(14, 12, 14, 12)
        lan_hdr = QHBoxLayout()
        lt = QLabel("Устройства в домашней сети (ARP)")
        lt.setObjectName("SectionTitle")
        self.btn_refresh_arp = QPushButton("↻ Обновить ARP")
        self.btn_refresh_arp.setToolTip("Выполнить активный опрос подсети (SendARP) и обновить список устройств")
        self.btn_refresh_arp.clicked.connect(self._refresh_arp_only)
        lan_hdr.addWidget(lt, 1)
        lan_hdr.addWidget(self.btn_refresh_arp)
        self.lan_table = _make_table(["IP", "MAC", "Производитель", "Роль"], stretch_col=3)
        ll.addLayout(lan_hdr)
        ll.addWidget(self.lan_table, 1)
        layout.addWidget(lan_card, 1)
        return page

    def _build_history_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(12)

        cmp_card = QFrame()
        cmp_card.setObjectName("PanelCard")
        cl = QVBoxLayout(cmp_card)
        cl.setContentsMargins(16, 12, 16, 14)
        cl.setSpacing(10)
        ch = QHBoxLayout()
        ct = QLabel("Сравнение «До / После»")
        ct.setObjectName("SectionTitle")
        btn_clr = QPushButton("Очистить историю")
        btn_clr.setObjectName("DangerBtn")
        btn_clr.clicked.connect(self._clear_history)
        ch.addWidget(ct, 1)
        ch.addWidget(btn_clr)
        cl.addLayout(ch)

        sel_row = QHBoxLayout()
        self.sel_before = QComboBox()
        self.sel_after = QComboBox()
        self.sel_before.currentIndexChanged.connect(self._render_compare)
        self.sel_after.currentIndexChanged.connect(self._render_compare)
        sel_row.addWidget(self.sel_before, 1)
        sel_row.addWidget(QLabel("→"))
        sel_row.addWidget(self.sel_after, 1)
        cl.addLayout(sel_row)

        k_row = QHBoxLayout()
        k_row.setSpacing(10)
        c1, self.cmp_score_val, self.cmp_score_sub = self._make_kpi_card("ОЦЕНКА")
        c2, self.cmp_lan_val, self.cmp_lan_sub = self._make_kpi_card("LAN ПИНГ")
        c3, self.cmp_wan_val, self.cmp_wan_sub = self._make_kpi_card("WAN ПИНГ")
        c4, self.cmp_dl_val, self.cmp_dl_sub = self._make_kpi_card("DOWNLOAD")
        for w in (c1, c2, c3, c4):
            k_row.addWidget(w, 1)
        cl.addLayout(k_row)
        layout.addWidget(cmp_card)

        hist_card = QFrame()
        hist_card.setObjectName("PanelCard")
        hl = QVBoxLayout(hist_card)
        hl.setContentsMargins(14, 12, 14, 12)
        ht = QLabel("Журнал прошлых аудитов (%LOCALAPPDATA%\\WiFiDoctor)")
        ht.setObjectName("SectionTitle")
        self.history_table = _make_table(["Время", "Сеть", "Оценка", "LAN", "WAN", "↓/↑ Mbps", "Bloat"], stretch_col=1)
        hl.addWidget(ht)
        hl.addWidget(self.history_table, 1)
        layout.addWidget(hist_card, 1)
        return page

    # ---- Public API ----
    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        self.score_gauge.set_theme(theme)
        self.spectrum.set_theme(theme)
        self.live_chart.set_theme(theme)
        if hasattr(self, "advanced_tools"):
            self.advanced_tools.set_theme(theme)
        if self._data and self._analysis:
            self._render_recs(self._analysis.get("recommendations") or [])
            self._render_diags(self._analysis.get("diagnostics") or [])
            self._render_dns_bars(self._data.get("dns_benchmark") or [])

    def cleanup(self) -> None:
        self._live_timer.stop()
        if hasattr(self, "advanced_tools"):
            self.advanced_tools.cleanup()
        try:
            st = self._wlan_guard.status()
            if st.get("active_by_us"):
                adapter = ((self._data or {}).get("wifi") or {}).get("adapter_name") or "Беспроводная сеть"
                self._wlan_guard.disable_game_mode(adapter)
        except Exception:
            pass

    def render_audit(self, data: dict[str, Any], analysis: dict[str, Any]) -> None:
        self._data = data
        self._analysis = analysis

        wifi = data.get("wifi") or {}
        net = data.get("network") or {}
        gw = data.get("gateway_health") or {}
        ext = data.get("external_health") or {}
        bb = data.get("bufferbloat") or {}
        prof = data.get("network_profile") or {}
        mtu = data.get("mtu") or {}
        is_eth = bool(wifi.get("is_ethernet"))

        gw_ip = str(net.get("gateway_ip") or "").strip()
        if gw_ip:
            self._cached_gateway_ip = gw_ip
        client_ip = str(net.get("client_ip") or "").strip()
        vpns = ", ".join(str(v.get("name")) for v in (net.get("active_vpns") or []) if v.get("name"))

        sub_parts: list[str] = []
        if is_eth:
            adapter_name = str(wifi.get("adapter_name") or "LAN").strip()
            self.title_label.setText(f"Ethernet • {adapter_name}")
            desc = str(wifi.get("adapter_desc") or "").strip()
            if desc:
                sub_parts.append(desc)
        else:
            ssid = str(wifi.get("ssid") or "Wi-Fi").strip()
            std = str(wifi.get("standard_name") or "").strip()
            self.title_label.setText(f"{ssid} • {std}" if std else ssid)
            band = str(wifi.get("band") or "").strip()
            ch = int(wifi.get("channel") or 0)
            if band and ch > 0:
                sub_parts.append(f"{band}\u00A0(ch\u00A0{ch})")
            elif band:
                sub_parts.append(band)
            elif ch > 0:
                sub_parts.append(f"ch\u00A0{ch}")

        if gw_ip:
            sub_parts.append(f"GW\u00A0{gw_ip}")
        if client_ip:
            sub_parts.append(f"IP\u00A0{client_ip}")
        if vpns:
            sub_parts.append(f"VPN:\u00A0{vpns}")
        self.subtitle_label.setText(" • ".join(sub_parts) if sub_parts else "Сеть определена")

        score = int(analysis.get("score") or 0)
        self.score_gauge.set_score(score)
        if score >= 80:
            s_lbl, s_col = "Отличное состояние", self._theme.status_running
        elif score >= 60:
            s_lbl, s_col = "Есть что улучшить", self._theme.status_pending
        else:
            s_lbl, s_col = "Обнаружены проблемы", self._theme.status_error
        self.score_title.setText(s_lbl)
        self.score_title.setStyleSheet(f"font-size: 16px; font-weight: 700; color: {s_col};")
        self.score_summary.setText(
            f"{analysis.get('diag_ok_count', 0)} OK • {analysis.get('diag_info_count', 0)} INFO • "
            f"{analysis.get('total_issues', 0)} WARN/CRIT"
        )

        if is_eth:
            self.kpi_sig_val.setText(str(wifi.get("link_speed_str") or "1 Gbps"))
            self.kpi_sig_sub.setText("Ethernet Full Duplex")
        else:
            self.kpi_sig_val.setText(f"{wifi.get('signal_percent', 0)}% ({wifi.get('rssi_dbm', 0)} dBm)")
            hw = " • HW" if wifi.get("rssi_exact") else ""
            self.kpi_sig_sub.setText(f"Rx {wifi.get('rx_rate_mbps', 0)} / Tx {wifi.get('tx_rate_mbps', 0)} Мбит/с{hw}")

        self.kpi_lan_val.setText(f"{gw.get('avg_ms', 0)} мс")
        self.kpi_lan_sub.setText(f"Джиттер {gw.get('jitter_ms', 0)} мс • Потери {gw.get('packet_loss_percent', 0)}%")
        self.kpi_wan_val.setText(f"{ext.get('avg_ms', 0)} мс" if ext.get("reachable") else "—")
        self.kpi_wan_sub.setText(f"p95 {ext.get('p95_ms', 0)} мс • Потери {ext.get('loss_percent', 0)}%")
        self.kpi_bloat_val.setText(f"{bb.get('grade', '—')} (+{bb.get('delta_ms', 0)} мс)" if bb.get("tested") else "—")
        self.kpi_bloat_sub.setText(f"{prof.get('category', 'Unknown')} • MTU {mtu.get('optimal_mtu', 1500)}")

        if not is_eth and wifi.get("band"):
            ch = int(wifi.get("channel") or 0)
            self._rf_band = "2.4" if ("2.4" in str(wifi.get("band")) or (0 < ch <= 14)) else "5"
            self.btn_band_5.setChecked(self._rf_band == "5")
            self.btn_band_24.setChecked(self._rf_band == "2.4")

        recs = analysis.get("recommendations") or []
        batchable_ids = {str(r.get("action_id")) for r in recs if r.get("batchable") and r.get("action_id")}
        self._selected_actions = set(batchable_ids)

        self._render_recs(recs)
        self._render_diags(analysis.get("diagnostics") or [])
        self._render_speed(bb)
        self._render_spectrum()
        self._render_rf_table()
        self._render_dns_stats(data)
        self._render_ports_and_lan(data)
        self._update_wlan_btn()

    # ---- Rendering helpers ----
    def _status_color(self, status: str) -> str:
        s = status.upper()
        if s in ("OK", "LOW", "NORMAL"):
            return self._theme.status_running
        if s in ("WARNING", "MEDIUM", "HIGH"):
            return self._theme.status_pending
        if s in ("CRITICAL",):
            return self._theme.status_error
        return self._theme.accent

    def _render_recs(self, recs: list[dict[str, Any]]) -> None:
        _clear_layout(self.recs_layout)
        batchable = [r for r in recs if r.get("batchable") and r.get("action_id")]
        self.batch_bar.setVisible(bool(batchable))

        if not recs:
            ok_card = QFrame()
            ok_card.setObjectName("PanelCard")
            ol = QVBoxLayout(ok_card)
            ol.setContentsMargins(16, 16, 16, 16)
            lbl = QLabel("Проблем не обнаружено — сеть настроена отлично.")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet(f"color: {self._theme.status_running}; font-weight: 700;")
            ol.addWidget(lbl)
            self.recs_layout.addWidget(ok_card)
            self.recs_layout.addStretch(1)
            return

        for r in recs:
            card = QFrame()
            card.setObjectName("PanelCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(16, 12, 16, 12)
            cl.setSpacing(6)

            prio = str(r.get("priority") or "INFO").upper()
            pcol = self._status_color(prio)

            head = QHBoxLayout()
            aid = str(r.get("action_id") or "")
            if r.get("batchable") and aid:
                chk = QCheckBox(str(r.get("title") or ""))
                chk.setChecked(aid in self._selected_actions)
                chk.setStyleSheet("font-weight: 600; font-size: 13px;")
                chk.toggled.connect(lambda on, a=aid: self._toggle_action(a, on))
                head.addWidget(chk, 1)
            else:
                t_lbl = QLabel(str(r.get("title") or ""))
                t_lbl.setStyleSheet("font-weight: 600; font-size: 13px;")
                t_lbl.setWordWrap(True)
                head.addWidget(t_lbl, 1)

            badge = QLabel(prio)
            badge.setStyleSheet(
                f"color: {pcol}; border: 1px solid {pcol}; border-radius: 6px; padding: 2px 8px; font-size: 10px; font-weight: 700;"
            )
            head.addWidget(badge)
            cl.addLayout(head)

            if r.get("summary"):
                s_lbl = QLabel(str(r["summary"]))
                s_lbl.setWordWrap(True)
                s_lbl.setObjectName("ToolMeta")
                cl.addWidget(s_lbl)

            if r.get("expected_boost"):
                b_lbl = QLabel(f"Эффект: {r['expected_boost']}")
                b_lbl.setWordWrap(True)
                b_lbl.setStyleSheet(f"color: {self._theme.status_running}; font-size: 12px;")
                cl.addWidget(b_lbl)

            cmds = r.get("commands") or []
            if cmds:
                c_row = QHBoxLayout()
                c_row.setSpacing(6)
                for cmd in cmds[:3]:
                    c_txt = str(cmd)
                    cb = QPushButton(c_txt if len(c_txt) <= 44 else c_txt[:41] + "...")
                    cb.setToolTip(f"Нажмите, чтобы скопировать:\n{c_txt}")
                    cb.clicked.connect(lambda _c=False, txt=c_txt: QApplication.clipboard().setText(txt))
                    c_row.addWidget(cb)
                c_row.addStretch(1)
                cl.addLayout(c_row)

            self.recs_layout.addWidget(card)
        self.recs_layout.addStretch(1)

    def _toggle_action(self, action_id: str, checked: bool) -> None:
        if checked:
            self._selected_actions.add(action_id)
        else:
            self._selected_actions.discard(action_id)

    def _set_diag_filter(self, key: str) -> None:
        self._diag_filter = key
        for k, b in self._diag_filter_btns.items():
            b.setChecked(k == key)
        if self._analysis:
            self._render_diags(self._analysis.get("diagnostics") or [])

    def _render_diags(self, diags: list[dict[str, Any]]) -> None:
        _clear_layout(self.diag_layout)
        filtered = []
        for d in diags:
            st = str(d.get("status") or "INFO").upper()
            if self._diag_filter == "ISSUES" and st not in ("WARNING", "CRITICAL"):
                continue
            if self._diag_filter == "INFO" and st != "INFO":
                continue
            if self._diag_filter == "OK" and st != "OK":
                continue
            filtered.append(d)

        for d in filtered:
            st = str(d.get("status") or "INFO").upper()
            scol = self._status_color(st)
            card = QFrame()
            card.setObjectName("PanelCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(16, 12, 16, 12)
            cl.setSpacing(4)

            head = QHBoxLayout()
            t_lbl = QLabel(str(d.get("title") or ""))
            t_lbl.setStyleSheet("font-weight: 600; font-size: 13px;")
            badge = QLabel(f"{st}: {d.get('status_label', '')}")
            badge.setStyleSheet(
                f"color: {scol}; border: 1px solid {scol}; border-radius: 6px; padding: 2px 8px; font-size: 10px; font-weight: 700;"
            )
            head.addWidget(t_lbl, 1)
            head.addWidget(badge)
            cl.addLayout(head)

            val_lbl = QLabel(str(d.get("detected_value") or ""))
            val_lbl.setWordWrap(True)
            val_lbl.setStyleSheet(f"color: {self._theme.accent}; font-weight: 600;")
            cl.addWidget(val_lbl)

            meta_lbl = QLabel(f"Как определено: {d.get('how_detected', '')}\nВлияние: {d.get('impact', '')}")
            meta_lbl.setWordWrap(True)
            meta_lbl.setObjectName("ToolMeta")
            cl.addWidget(meta_lbl)

            if d.get("fix_summary"):
                fix_lbl = QLabel(f"→ {d['fix_summary']}")
                fix_lbl.setWordWrap(True)
                cl.addWidget(fix_lbl)

            self.diag_layout.addWidget(card)
        self.diag_layout.addStretch(1)

    def _render_speed(self, bb: dict[str, Any]) -> None:
        tested = bool(bb.get("tested"))
        self.sp_dl_val.setText(f"{float(bb.get('download_mbps') or 0):.1f}" if tested else "--")
        self.sp_ul_val.setText(f"{float(bb.get('upload_mbps') or 0):.1f}" if tested else "--")
        grade = str(bb.get("grade") or "—")
        self.sp_grade_val.setText(grade if tested else "—")
        if tested:
            col = self._theme.status_running if grade in ("A+", "A") else (self._theme.status_pending if grade == "B" else self._theme.status_error)
            self.sp_grade_val.setStyleSheet(f"font-size: 17px; font-weight: 700; color: {col};")
            self.sp_grade_sub.setText(f"Max +{bb.get('delta_ms', 0)} мс")
        else:
            self.sp_grade_val.setStyleSheet("font-size: 17px; font-weight: 700;")
            self.sp_grade_sub.setText("Waveform Grade")

        vals = {
            "idle": float(bb.get("idle_latency_ms") or 0.0),
            "dl": float(bb.get("download_latency_ms") or 0.0),
            "ul": float(bb.get("upload_latency_ms") or 0.0),
        }
        max_ms = max(40.0, *vals.values()) * 1.1
        for k, (bar, lbl) in self._speed_bars.items():
            if tested:
                bar.setValue(int(min(1000, (vals[k] / max_ms) * 1000)))
                lbl.setText(f"{vals[k]:.1f} мс")
            else:
                bar.setValue(0)
                lbl.setText("—")

    def _set_rf_band(self, band: str) -> None:
        self._rf_band = band
        self.btn_band_5.setChecked(band == "5")
        self.btn_band_24.setChecked(band == "2.4")
        self._render_spectrum()

    def _render_spectrum(self) -> None:
        if not self._data:
            return
        sp = self._data.get("channel_spectrum") or {}
        best = sp.get("best_channel_5") if self._rf_band == "5" else sp.get("best_channel_24")
        self.rf_best_lbl.setText(f"★ {self._rf_band} GHz → ch {best or '—'}")
        neighbors = self._data.get("neighbors") or []
        hw_cnt = sum(1 for n in neighbors if n.get("rssi_source") == "hardware")
        self.rf_src_lbl.setText(f"HW RSSI: {hw_cnt}/{len(neighbors)}" if hw_cnt else "Estimated dBm")
        my_bssid = str((self._data.get("wifi") or {}).get("bssid") or "")
        self.spectrum.set_data(self._rf_band, neighbors, my_bssid)

    def _render_rf_table(self) -> None:
        if not self._data:
            return
        q = self.rf_search.text().strip().lower()
        my_bssid = str((self._data.get("wifi") or {}).get("bssid") or "").lower()
        my_ch = int((self._data.get("wifi") or {}).get("channel") or 0)
        neighbors = [
            n for n in (self._data.get("neighbors") or [])
            if not q or q in f"{n.get('ssid', '')} {n.get('bssid', '')} {n.get('vendor', '')}".lower()
        ]
        self.rf_table.setRowCount(len(neighbors))
        for row, n in enumerate(neighbors):
            bssid = str(n.get("bssid") or "")
            ch = int(n.get("channel") or 0)
            src = "HW" if n.get("rssi_source") == "hardware" else "est"
            color = None
            if my_bssid and bssid.lower() == my_bssid:
                color = self._theme.status_running
            elif my_ch and ch == my_ch:
                color = self._theme.status_pending
            _set_cell(self.rf_table, row, 0, str(n.get("ssid") or ""), color=color)
            _set_cell(self.rf_table, row, 1, bssid, color=color)
            _set_cell(self.rf_table, row, 2, f"{n.get('band', '')} (ch {ch})")
            _set_cell(self.rf_table, row, 3, f"{n.get('rssi_dbm', 0)} dBm ({n.get('signal_percent', 0)}%, {src})", align_right=True)
            _set_cell(self.rf_table, row, 4, str(n.get("vendor") or ""))
        _fit_table_columns(self.rf_table, (140, 145, 115, 160))

    def _render_dns_stats(self, data: dict[str, Any]) -> None:
        gw = data.get("gateway_health") or {}
        ext = data.get("external_health") or {}

        def fmt(s: dict[str, Any]) -> str:
            target = s.get("target") or s.get("gateway") or "—"
            return (
                f"Цель: {target}\n"
                f"Min / Avg / p95 / Max: {s.get('min_ms', 0)} / {s.get('avg_ms', 0)} / {s.get('p95_ms', 0)} / {s.get('max_ms', 0)} мс\n"
                f"Джиттер: {s.get('jitter_ms', 0)} мс\n"
                f"Потери: {s.get('packet_loss_percent', s.get('loss_percent', 0))}% ({s.get('packets_received', 0)}/{s.get('packets_sent', 0)})\n"
                f"Метод: {s.get('precision', 'icmp')}"
            )

        self.lan_stats_lbl.setText(fmt(gw))
        self.wan_stats_lbl.setText(fmt(ext))
        self._render_dns_bars(data.get("dns_benchmark") or [])

    def _render_dns_bars(self, dns_list: list[dict[str, Any]]) -> None:
        _clear_layout(self.dns_bars_layout)
        valid = [float(x.get("latency_ms") or 0) for x in dns_list if float(x.get("latency_ms") or 999) < 800]
        max_d = max(40.0, *valid) * 1.1 if valid else 40.0
        for x in dns_list:
            raw_lat = x.get("latency_ms")
            lat = 999.0 if raw_lat is None else float(raw_lat)
            row = QHBoxLayout()
            prefix = "★ " if x.get("fastest") else ""
            lbl = QLabel(f"{prefix}{x.get('name', '')} ({x.get('ip', '')})")
            lbl.setMinimumWidth(210)
            bar = QProgressBar()
            bar.setRange(0, 1000)
            bar.setTextVisible(False)
            bar.setValue(1000 if lat >= 800 else int(min(1000, (lat / max_d) * 1000)))
            ms_lbl = QLabel("timeout" if lat >= 800 else f"{lat:.1f} мс")
            ms_lbl.setMinimumWidth(70)
            ms_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if x.get("fastest"):
                ms_lbl.setStyleSheet(f"color: {self._theme.status_running}; font-weight: 700;")
            row.addWidget(lbl)
            row.addWidget(bar, 1)
            row.addWidget(ms_lbl)
            self.dns_bars_layout.addLayout(row)

    def _render_ports_and_lan(self, data: dict[str, Any]) -> None:
        ports = data.get("router_ports") or []
        self.ports_table.setRowCount(len(ports))
        for r, p in enumerate(ports):
            is_open = bool(p.get("is_open"))
            _set_cell(self.ports_table, r, 0, str(p.get("port", "")), align_right=True)
            _set_cell(self.ports_table, r, 1, str(p.get("service") or ""))
            _set_cell(
                self.ports_table,
                r,
                2,
                "● Open" if is_open else "Closed",
                color=self._theme.status_running if is_open else self._theme.text_secondary,
            )
            _set_cell(self.ports_table, r, 3, str(p.get("tag") or ""))
        _fit_table_columns(self.ports_table, (60, 110, 78))

        lc = data.get("local_conns") or {}
        self.nat_summary_lbl.setText(
            f"External NAT: {lc.get('external_nat_connections', 0)} • "
            f"Всего сокетов: {lc.get('total_active_connections', 0)} • "
            f"Established: {lc.get('established_connections', 0)}"
        )
        top_procs = lc.get("top_nat_processes") or []
        self.nat_table.setRowCount(len(top_procs))
        for r, entry in enumerate(top_procs):
            name, cnt = entry[0], entry[1]
            is_sys = str(name).lower() in ("system", "svchost.exe", "lsass.exe", "services.exe")
            _set_cell(self.nat_table, r, 0, str(name))
            _set_cell(self.nat_table, r, 1, str(cnt), align_right=True)
            _set_cell(self.nat_table, r, 2, "Windows" if is_sys else "App")
        _fit_table_columns(self.nat_table, (140, 56, 72))

        devs = data.get("lan_devices") or []
        self._render_lan_devices(devs)

    def _render_lan_devices(self, devs: list[dict[str, Any]]) -> None:
        self.lan_table.setRowCount(len(devs))
        for r, dev in enumerate(devs):
            _set_cell(self.lan_table, r, 0, str(dev.get("ip") or ""))
            _set_cell(self.lan_table, r, 1, str(dev.get("mac") or ""))
            _set_cell(self.lan_table, r, 2, str(dev.get("vendor") or ""))
            _set_cell(self.lan_table, r, 3, str(dev.get("role") or ""))
        _fit_table_columns(self.lan_table, (120, 145, 160))

    # ---- Background operations ----
    def _set_busy(
        self,
        busy: bool,
        active_btn: QPushButton | None = None,
        busy_text: str = "",
    ) -> None:
        self._busy = busy
        buttons = (
            self.btn_scan,
            self.btn_speed,
            self.btn_scan_all,
            self.btn_run_speed_tab,
            self.btn_apply_batch,
            self.btn_refresh_arp,
        )
        for b in buttons:
            if b not in self._btn_default_texts:
                self._btn_default_texts[b] = b.text()
            b.setEnabled(not busy)
            if not busy:
                b.setText(self._btn_default_texts[b])
        if busy and active_btn is not None and busy_text:
            active_btn.setText(busy_text)

    def _refresh_arp_only(self) -> None:
        if self._busy:
            return
        self._set_busy(True, self.btn_refresh_arp, "⏳ Сканирование ARP...")
        self.progress_bar.setValue(10)
        self.progress_label.setText("Активный опрос устройств в локальной сети (SendARP)...")
        cur_net = (self._data or {}).get("network") or {}
        cur_wifi = (self._data or {}).get("wifi") or {}
        client_ip = str(cur_net.get("client_ip") or "")
        gateway_ip = str(cur_net.get("gateway_ip") or "")
        client_mac = str(cur_wifi.get("mac_address") or "")

        def _worker() -> None:
            try:
                c_ip, g_ip, c_mac = client_ip, gateway_ip, client_mac
                if not c_ip or not g_ip:
                    phys = scanner.detect_active_physical_adapter()
                    net_cfg = scanner.get_network_config(active_phys=phys)
                    c_ip = c_ip or str(net_cfg.get("client_ip") or "")
                    g_ip = g_ip or str(net_cfg.get("gateway_ip") or "")
                    c_mac = c_mac or str(phys.get("mac_address") or "")
                devs = scanner.scan_lan_devices(c_ip, g_ip, c_mac, active_sweep=True)
                self.arp_scan_finished.emit(devs, "")
            except Exception as exc:
                self.arp_scan_finished.emit([], str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_arp_scan_finished(self, devs: object, err: str) -> None:
        self._set_busy(False)
        if err:
            self.progress_label.setText(f"Ошибка ARP: {err}")
            QMessageBox.warning(self, "ARP-сканирование", f"Не удалось обновить список устройств:\n{err}")
            return
        dev_list = devs if isinstance(devs, list) else []
        if self._data is not None:
            self._data["lan_devices"] = dev_list
        self._render_lan_devices(dev_list)
        self.progress_bar.setValue(100)
        self.progress_label.setText(f"Найдено устройств в LAN: {len(dev_list)}")

    def _start_scan(self, with_speedtest: bool = False) -> None:
        if self._busy:
            return
        btn = self.btn_scan_all if with_speedtest else self.btn_scan
        txt = "⏳ Полный аудит..." if with_speedtest else "⏳ Анализ сети..."
        self._set_busy(True, btn, txt)
        self.progress_bar.setValue(3)
        self.progress_label.setText("Запуск аудита сети...")

        def _worker() -> None:
            try:
                if with_speedtest:
                    data = scanner.run_full_scan(
                        progress_callback=lambda p, t: self.progress_updated.emit(int(p * 0.55), str(t), None)
                    )
                    self.progress_updated.emit(55, "Переход к тесту скорости и Bufferbloat...", None)
                    bb = speedtest_engine.run_speedtest_and_bufferbloat(
                        target_ping="1.1.1.1",
                        phase_duration_sec=6.0,
                        streams=4,
                        progress_callback=lambda p, t, lv=None: self.progress_updated.emit(55 + int(p * 0.45), str(t), lv),
                    )
                    data["bufferbloat"] = bb
                else:
                    data = scanner.run_full_scan(
                        progress_callback=lambda p, t: self.progress_updated.emit(int(p), str(t), None)
                    )
                analysis = advisor.analyze_network_data(data)
                snap = history_store.save_audit(data, analysis)
                self.scan_finished.emit(data, analysis, str(snap.get("id") or ""), "")
            except Exception as exc:
                self.scan_finished.emit(None, None, "", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _start_speedtest_only(self) -> None:
        if self._busy:
            return
        self.tabs.setCurrentIndex(2)
        self._set_busy(True, self.btn_run_speed_tab, "⏳ Выполняется Speedtest...")
        self.progress_bar.setValue(2)
        self.progress_label.setText("Запуск теста скорости и Bufferbloat...")

        def _worker() -> None:
            try:
                bb = speedtest_engine.run_speedtest_and_bufferbloat(
                    target_ping="1.1.1.1",
                    phase_duration_sec=6.5,
                    streams=4,
                    progress_callback=lambda p, t, lv=None: self.progress_updated.emit(int(p), str(t), lv),
                )
                self.speedtest_finished.emit(bb, "")
            except Exception as exc:
                self.speedtest_finished.emit(None, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_progress_updated(self, pct: int, text: str, live: object) -> None:
        self.progress_bar.setValue(max(0, min(100, pct)))
        self.progress_label.setText(text)
        if isinstance(live, dict):
            phase = live.get("phase")
            mbps = float(live.get("mbps") or 0.0)
            if phase == "download":
                self.sp_dl_val.setText(f"{mbps:.1f}")
            elif phase == "upload":
                self.sp_ul_val.setText(f"{mbps:.1f}")

    def _on_scan_finished(self, data: object, analysis: object, audit_id: str, err: str) -> None:
        self._set_busy(False)
        if err:
            self.progress_label.setText(f"Ошибка: {err}")
            QMessageBox.warning(self, "Диагностика сети", f"Ошибка сканирования:\n{err}")
            return
        self.progress_bar.setValue(100)
        self.progress_label.setText("Готово!")
        if audit_id:
            self._current_audit_id = audit_id
        if isinstance(data, dict) and isinstance(analysis, dict):
            bb = data.get("bufferbloat") or {}
            if bb.get("tested"):
                self._last_speedtest = bb
            self.render_audit(data, analysis)
        self._load_history()

    def _on_speedtest_finished(self, bb: object, err: str) -> None:
        self._set_busy(False)
        if err:
            self.progress_label.setText(f"Ошибка Speedtest: {err}")
            QMessageBox.warning(self, "Speedtest", f"Ошибка теста скорости:\n{err}")
            return
        if not isinstance(bb, dict):
            self.progress_label.setText("Ошибка Speedtest: пустой результат")
            return
        if not bb.get("tested"):
            err_msg = str(bb.get("error") or "Не удалось выполнить замер скорости.")
            self.progress_label.setText(f"Ошибка Speedtest: {err_msg}")
            if self._last_speedtest is not None:
                self._render_speed(self._last_speedtest)
            QMessageBox.warning(self, "Speedtest", f"Не удалось измерить скорость:\n{err_msg}")
            return

        self._last_speedtest = bb
        self.progress_bar.setValue(100)
        srv = str(bb.get("server") or "").strip()
        srv_suffix = f" ({srv})" if srv else ""
        self.progress_label.setText(f"Speedtest завершён{srv_suffix}")

        if self._data is not None:
            self._data["bufferbloat"] = bb
            self._analysis = advisor.analyze_network_data(self._data)
            wifi = self._data.get("wifi") or {}
            ssid = str(wifi.get("ssid") or wifi.get("adapter_name") or "")
            saved = history_store.update_latest_with_speedtest(
                bb,
                audit_id=self._current_audit_id,
                ssid=ssid,
                score=int(self._analysis.get("score") or 0),
                issues_count=int(self._analysis.get("total_issues") or 0),
            )
            if saved and saved.get("id"):
                self._current_audit_id = str(saved["id"])
            self.render_audit(self._data, self._analysis)
        else:
            saved = history_store.update_latest_with_speedtest(bb)
            if saved and saved.get("id"):
                self._current_audit_id = str(saved["id"])
            self._render_speed(bb)
            self.kpi_bloat_val.setText(f"{bb.get('grade', '—')} (+{bb.get('delta_ms', 0)} мс)")
            self.kpi_bloat_sub.setText(f"↓ {bb.get('download_mbps', 0)} / ↑ {bb.get('upload_mbps', 0)} Мбит/с")
        self._load_history()

    # ---- Fixes & WLAN game mode ----
    def _apply_selected_fixes(self) -> None:
        ids = sorted(self._selected_actions)
        if not ids:
            QMessageBox.information(self, "Исправления", "Отметьте хотя бы одно исправление галочкой.")
            return
        self._run_fixes(ids)

    def _run_fixes(self, action_ids: list[str]) -> None:
        if self._busy:
            return
        cur = self._data or {}
        dns_list = cur.get("dns_benchmark") or []
        fastest = next((d for d in dns_list if d.get("fastest")), None)
        ctx = {
            "wifi": cur.get("wifi") or {},
            "fastest_dns_ip": fastest["ip"] if fastest else "1.1.1.1",
        }
        self._set_busy(True, self.btn_apply_batch, "⏳ Применение...")
        self.progress_label.setText("Применение исправлений...")

        def _worker() -> None:
            if not ctx["wifi"]:
                try:
                    phys = scanner.detect_active_physical_adapter()
                    ctx["wifi"] = {
                        "adapter_name": phys.get("interface_alias", ""),
                        "interface_index": phys.get("interface_index", 0),
                        "adapter_desc": phys.get("interface_description", ""),
                        "is_wireless": not bool(phys.get("is_ethernet", False)),
                    }
                except Exception:
                    pass
            res = system_actions.apply_batch_fixes(action_ids, ctx, wlan_guard=self._wlan_guard)
            self.batch_fix_finished.emit(res)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_batch_fix_finished(self, res: object) -> None:
        self._set_busy(False)
        info = res if isinstance(res, dict) else {}
        msg = str(info.get("message") or "Готово.")
        if info.get("applied"):
            QMessageBox.information(self, "Исправления", msg)
            self._start_scan(with_speedtest=False)
        else:
            self.progress_label.setText(msg)
            QMessageBox.warning(self, "Исправления", msg)

    def _update_wlan_btn(self) -> None:
        guard = self._wlan_guard.status()
        wlan_auto = (self._data or {}).get("wlan_autoconfig") or {}
        active = bool(guard.get("active_by_us") or (wlan_auto.get("is_applicable") and not wlan_auto.get("enabled")))
        if active:
            rem = guard.get("remaining_sec")
            suffix = f" ({int(math.ceil(rem / 60))} м)" if rem else ""
            self.btn_wlan_mode.setText(f"Отключить игровой режим{suffix}")
            self.btn_wlan_mode.setObjectName("DangerBtn")
        else:
            self.btn_wlan_mode.setText("Игровой режим Wi-Fi")
            self.btn_wlan_mode.setObjectName("AccentBtn")
        self.btn_wlan_mode.style().unpolish(self.btn_wlan_mode)
        self.btn_wlan_mode.style().polish(self.btn_wlan_mode)

    def _toggle_wlan_game_mode(self) -> None:
        if self._wlan_busy:
            return
        guard = self._wlan_guard.status()
        wlan_auto = (self._data or {}).get("wlan_autoconfig") or {}
        active = bool(guard.get("active_by_us") or (wlan_auto.get("is_applicable") and not wlan_auto.get("enabled")))
        adapter = str(((self._data or {}).get("wifi") or {}).get("adapter_name") or "").strip()
        timer_min = int(self.wlan_timer_combo.currentData() or 0)
        self._wlan_busy = True
        self.btn_wlan_mode.setEnabled(False)
        self.btn_wlan_mode.setText("⏳ Переключение...")

        def _worker() -> None:
            try:
                target_adapter = adapter
                if not target_adapter:
                    phys = scanner.detect_active_physical_adapter()
                    target_adapter = str(phys.get("interface_alias") or "Беспроводная сеть")
                if active:
                    ok, err = self._wlan_guard.disable_game_mode(target_adapter)
                else:
                    ok, err = self._wlan_guard.enable_game_mode(target_adapter, timer_minutes=timer_min)
                self.wlan_mode_finished.emit(bool(ok), str(err or ""))
            except Exception as exc:
                self.wlan_mode_finished.emit(False, str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_wlan_mode_finished(self, ok: bool, err: str) -> None:
        self._wlan_busy = False
        self.btn_wlan_mode.setEnabled(True)
        self._update_wlan_btn()
        if not ok:
            QMessageBox.warning(self, "Игровой режим Wi-Fi", err or "Не удалось переключить режим.")

    # ---- Live ping ----
    def _toggle_live(self) -> None:
        if self._live_timer.isActive():
            self._live_timer.stop()
            self.btn_live_toggle.setText("▶ Запустить монитор")
            self.btn_live_toggle.setObjectName("AccentBtn")
        else:
            self._live_timer.start()
            self._tick_live_ping()
            self.btn_live_toggle.setText("■ Остановить")
            self.btn_live_toggle.setObjectName("DangerBtn")
        self.btn_live_toggle.style().unpolish(self.btn_live_toggle)
        self.btn_live_toggle.style().polish(self.btn_live_toggle)

    def _reset_live(self) -> None:
        self._live_lan.clear()
        self._live_wan.clear()
        self.live_lan_val.setText("—")
        self.live_wan_val.setText("—")
        self.live_jit_val.setText("—")
        self.live_spike_val.setText("—")
        self.live_chart.set_series([], [])

    def _tick_live_ping(self) -> None:
        if self._live_in_flight:
            return
        self._live_in_flight = True
        gw_ip = str(((self._data or {}).get("network") or {}).get("gateway_ip") or self._cached_gateway_ip or "")

        def _worker() -> None:
            try:
                target_gw = gw_ip
                if not target_gw:
                    phys = scanner.detect_active_physical_adapter()
                    net_cfg = scanner.get_network_config(active_phys=phys)
                    target_gw = str(net_cfg.get("gateway_ip") or "192.168.1.1")
                    self._cached_gateway_ip = target_gw
                lan_ms = scanner.ping_once(target_gw, timeout_ms=700)
                wan_ms = scanner.ping_once("1.1.1.1", timeout_ms=800)
                self.live_ping_point.emit(lan_ms, wan_ms)
            finally:
                self._live_in_flight = False

        threading.Thread(target=_worker, daemon=True).start()

    def _on_live_ping_point(self, lan_ms: object, wan_ms: object) -> None:
        lan_v = float(lan_ms) if lan_ms is not None else None
        wan_v = float(wan_ms) if wan_ms is not None else None
        self._live_lan.append(lan_v)
        self._live_wan.append(wan_v)
        if len(self._live_lan) > 60:
            self._live_lan.pop(0)
            self._live_wan.pop(0)

        self.live_lan_val.setText(f"{lan_v:.2f} мс" if lan_v is not None else "LOSS")
        self.live_wan_val.setText(f"{wan_v:.2f} мс" if wan_v is not None else "LOSS")
        valid_lan = [x for x in self._live_lan if x is not None]
        jit = 0.0
        if len(valid_lan) > 1:
            jit = sum(abs(valid_lan[i] - valid_lan[i - 1]) for i in range(1, len(valid_lan))) / (len(valid_lan) - 1)
        self.live_jit_val.setText(f"{jit:.2f} мс")
        spikes = sum(1 for x in valid_lan if x > 15.0)
        losses = sum(1 for x in self._live_lan if x is None)
        self.live_spike_val.setText(f"{spikes} / {losses}")
        self.live_chart.set_series(self._live_lan, self._live_wan)

    # ---- History ----
    def _load_history(self) -> None:
        self._history_items = history_store.load_history()
        self.history_table.setRowCount(len(self._history_items))
        for r, h in enumerate(self._history_items):
            _set_cell(self.history_table, r, 0, str(h.get("timestamp") or ""))
            _set_cell(self.history_table, r, 1, str(h.get("ssid") or "—"))
            _set_cell(self.history_table, r, 2, f"{h.get('score', 0)}/100", align_right=True)
            _set_cell(self.history_table, r, 3, f"{h.get('lan_avg_ms', 0)} мс", align_right=True)
            _set_cell(self.history_table, r, 4, f"{h.get('wan_avg_ms', 0)} мс", align_right=True)
            sp = f"{h.get('download_mbps', 0)}/{h.get('upload_mbps', 0)}" if h.get("speedtest_done") else "—"
            _set_cell(self.history_table, r, 5, sp, align_right=True)
            _set_cell(self.history_table, r, 6, str(h.get("bufferbloat_grade") or "—"), align_right=True)
        _fit_table_columns(self.history_table, (145, 140, 75, 78, 78, 95, 65))

        self.sel_before.blockSignals(True)
        self.sel_after.blockSignals(True)
        self.sel_before.clear()
        self.sel_after.clear()
        for h in self._history_items:
            lbl = f"{h.get('timestamp', '')} — {h.get('score', 0)}/100 ({h.get('ssid', '')})"
            self.sel_before.addItem(lbl)
            self.sel_after.addItem(lbl)
        if len(self._history_items) >= 2:
            self.sel_before.setCurrentIndex(1)
            self.sel_after.setCurrentIndex(0)
        self.sel_before.blockSignals(False)
        self.sel_after.blockSignals(False)
        self._render_compare()

    def _render_compare(self) -> None:
        if len(self._history_items) < 2:
            for lbl in (self.cmp_score_val, self.cmp_lan_val, self.cmp_wan_val, self.cmp_dl_val):
                lbl.setText("—")
                lbl.setStyleSheet("font-size: 17px; font-weight: 700;")
            for lbl in (self.cmp_score_sub, self.cmp_lan_sub, self.cmp_wan_sub, self.cmp_dl_sub):
                lbl.setText("Нужно минимум 2 аудита")
            return
        bi = self.sel_before.currentIndex()
        ai = self.sel_after.currentIndex()
        if not (0 <= bi < len(self._history_items) and 0 <= ai < len(self._history_items)):
            return
        b = self._history_items[bi]
        a = self._history_items[ai]
        diff = history_store.compare_audits(b, a)

        def paint_delta(val_lbl: QLabel, sub_lbl: QLabel, delta: float, unit: str, good_up: bool, old_v, new_v) -> None:
            sign = "+" if delta > 0 else ""
            val_lbl.setText(f"{sign}{delta}{unit}")
            if delta == 0:
                col = self._theme.text_primary
            elif (delta > 0) == good_up:
                col = self._theme.status_running
            else:
                col = self._theme.status_error
            val_lbl.setStyleSheet(f"font-size: 17px; font-weight: 700; color: {col};")
            sub_lbl.setText(f"{old_v} → {new_v}")

        paint_delta(self.cmp_score_val, self.cmp_score_sub, diff["score_delta"], "", True, b.get("score", 0), a.get("score", 0))
        paint_delta(self.cmp_lan_val, self.cmp_lan_sub, diff["lan_ping_delta"], " мс", False, b.get("lan_avg_ms", 0), a.get("lan_avg_ms", 0))
        paint_delta(self.cmp_wan_val, self.cmp_wan_sub, diff["wan_ping_delta"], " мс", False, b.get("wan_avg_ms", 0), a.get("wan_avg_ms", 0))
        b_speed = bool(b.get("speedtest_done", float(b.get("download_mbps") or 0.0) > 0.0))
        a_speed = bool(a.get("speedtest_done", float(a.get("download_mbps") or 0.0) > 0.0))
        if not b_speed and not a_speed:
            self.cmp_dl_val.setText("—")
            self.cmp_dl_val.setStyleSheet("font-size: 17px; font-weight: 700;")
            self.cmp_dl_sub.setText("Нет замера")
        else:
            paint_delta(self.cmp_dl_val, self.cmp_dl_sub, diff["download_delta"], " Mbps", True, b.get("download_mbps", 0), a.get("download_mbps", 0))

    def _clear_history(self) -> None:
        if QMessageBox.question(
            self,
            "Очистить историю",
            "Удалить сохранённую историю аудитов сети?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            history_store.clear_history()
            self._load_history()

    # ---- External tools & export ----
    def _open_router(self) -> None:
        gw = str(((self._data or {}).get("network") or {}).get("gateway_ip") or self._cached_gateway_ip or "")
        if not gw:
            try:
                phys = scanner.detect_active_physical_adapter()
                net_cfg = scanner.get_network_config(active_phys=phys)
                gw = str(net_cfg.get("gateway_ip") or "")
                if gw:
                    self._cached_gateway_ip = gw
            except Exception:
                gw = ""
        webbrowser.open(f"http://{gw or '192.168.1.1'}")

    def _open_ncpa(self) -> None:
        try:
            from src.win_utils import clean_child_env

            subprocess.Popen(["ncpa.cpl"], shell=True, env=clean_child_env(), close_fds=True)
        except Exception as exc:
            QMessageBox.warning(self, "Сеть", str(exc))

    def _export_report(self, fmt: str) -> None:
        if not self._data or not self._analysis:
            QMessageBox.information(self, "Экспорт", "Сначала выполните аудит сети.")
            return
        stamp = time.strftime("%Y%m%d_%H%M%S")
        filters = {
            "html": ("HTML (*.html)", f"wifi_report_{stamp}.html"),
            "docx": ("Word (*.docx)", f"wifi_report_{stamp}.docx"),
            "json": ("JSON (*.json)", f"wifi_audit_{stamp}.json"),
        }
        flt, default_name = filters[fmt]
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить отчёт", default_name, flt)
        if not path:
            return
        try:
            if fmt == "html":
                reporter.generate_html_report(self._data, self._analysis, path)
            elif fmt == "docx":
                reporter.generate_docx_report(self._data, self._analysis, path)
            else:
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump({"data": self._data, "analysis": self._analysis}, fh, ensure_ascii=False, indent=2)
            QMessageBox.information(self, "Экспорт", f"Отчёт сохранён:\n{path}")
        except Exception as exc:
            QMessageBox.warning(self, "Ошибка экспорта", str(exc))
