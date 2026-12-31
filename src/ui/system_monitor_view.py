"""System Monitor UI view with Sparkline charts, conditional GPU/temperatures, and virtualized process table."""

from __future__ import annotations

import threading
from collections import deque
from typing import Any

from PyQt6.QtCore import QAbstractTableModel, QItemSelectionModel, QModelIndex, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from src.models import ThemeConfig
from src.system_monitor import (
    SystemMonitorCollector,
    SystemSnapshot,
    list_top_processes,
    probe_gpu_info,
    probe_temperatures,
    terminate_process,
)
from src.win_utils import open_in_explorer

_PROC_HEADERS = ["Процесс", "PID", "CPU %", "RAM (МБ)", "Пользователь", "Путь"]


class SparklineChart(QWidget):
    """Lightweight QPainter chart backed by a bounded deque(maxlen=120)."""

    def __init__(self, title: str, color_hex: str = "#6C8CFF", max_value: float = 100.0, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(96)
        self._title = title
        self._color = QColor(color_hex)
        self._max_value = max(1.0, float(max_value))
        self._values: deque[float] = deque(maxlen=120)
        self._label_text = "0%"
        self._text_color = QColor("#E6E9F0")
        self._grid_color = QColor(255, 255, 255, 26)

    def set_theme_colors(self, accent_hex: str, text_hex: str) -> None:
        self._color = QColor(accent_hex)
        self._text_color = QColor(text_hex)
        self.update()

    def push_value(self, value: float, label_text: str) -> None:
        self._values.append(max(0.0, float(value)))
        self._label_text = label_text
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        h = self.height()

        p.setPen(QPen(self._grid_color, 1))
        top_pad = 24
        plot_h = max(10, h - top_pad - 6)
        for frac in (0.0, 0.5, 1.0):
            y = int(top_pad + plot_h * frac)
            p.drawLine(4, y, w - 4, y)

        p.setPen(self._text_color)
        p.drawText(6, 16, f"{self._title}: {self._label_text}")

        if len(self._values) >= 2:
            vals = list(self._values)
            step_x = (w - 8) / max(1, len(vals) - 1)
            path = QPainterPath()
            fill_path = QPainterPath()
            for i, v in enumerate(vals):
                x = 4 + i * step_x
                norm = min(1.0, v / self._max_value)
                y = top_pad + plot_h * (1.0 - norm)
                if i == 0:
                    path.moveTo(x, y)
                    fill_path.moveTo(x, top_pad + plot_h)
                    fill_path.lineTo(x, y)
                else:
                    path.lineTo(x, y)
                    fill_path.lineTo(x, y)
            fill_path.lineTo(4 + (len(vals) - 1) * step_x, top_pad + plot_h)
            fill_path.closeSubpath()

            fill_col = QColor(self._color)
            fill_col.setAlpha(48)
            p.fillPath(fill_path, fill_col)
            p.setPen(QPen(self._color, 2))
            p.drawPath(path)
        p.end()


class _ProcessTableModel(QAbstractTableModel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[dict[str, Any]] = []

    def set_rows(self, rows: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def row_at(self, row: int) -> dict[str, Any] | None:
        return self._rows[row] if 0 <= row < len(self._rows) else None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(_PROC_HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return _PROC_HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        r = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return r["name"]
            if col == 1:
                return str(r["pid"])
            if col == 2:
                return f"{r['cpu']:.1f}"
            if col == 3:
                return f"{r['ram_mb']:.1f}"
            if col == 4:
                return r["user"]
            if col == 5:
                return r["exe"]
        elif role == Qt.ItemDataRole.TextAlignmentRole and col in (1, 2, 3):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        elif role == Qt.ItemDataRole.ToolTipRole:
            return str((r["name"], r["pid"], f"{r['cpu']:.1f}%", f"{r['ram_mb']:.1f} МБ", r["user"], r["exe"])[col] or "")
        return None


class SystemMonitorView(QWidget):
    _sample_ready = pyqtSignal(object, object)  # SystemSnapshot, list[dict]
    _hw_ready = pyqtSignal(str, object)         # gpu_summary, temps
    telemetry_updated = pyqtSignal(float, float)  # cpu_percent, ram_percent

    def __init__(self, theme: ThemeConfig, poll_interval_ms: int = 1500, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = theme
        self._collector = SystemMonitorCollector()
        self._gpu_info = ""
        self._temps: list[tuple[str, float]] = []
        self._hw_probed = False
        self._polling = False
        self._window_active = True
        self._all_procs: list[dict[str, Any]] = []
        self._selected_pid: int | None = None
        self._restoring_sel = False

        self._sample_ready.connect(self._on_sample_ready)
        self._hw_ready.connect(self._on_hw_ready)

        self._timer = QTimer(self)
        self._timer.setInterval(max(1000, min(5000, int(poll_interval_ms))))
        self._timer.timeout.connect(self._trigger_sample)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(2)
        title = QLabel("Мониторинг системы")
        title.setObjectName("PageTitle")
        self.subtitle = QLabel("Опрос активен только пока вкладка открыта")
        self.subtitle.setObjectName("PageSubtitle")
        col.addWidget(title)
        col.addWidget(self.subtitle)
        head.addLayout(col, 1)

        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.clicked.connect(self._trigger_sample)
        head.addWidget(self.refresh_btn)

        self.open_dir_btn = QPushButton("Открыть папку")
        self.open_dir_btn.clicked.connect(self._open_selected_location)
        head.addWidget(self.open_dir_btn)

        self.kill_btn = QPushButton("Завершить процесс")
        self.kill_btn.setObjectName("DangerBtn")
        self.kill_btn.clicked.connect(lambda: self._kill_selected(tree=False))
        head.addWidget(self.kill_btn)

        self.kill_tree_btn = QPushButton("Убить дерево")
        self.kill_tree_btn.setObjectName("DangerBtn")
        self.kill_tree_btn.clicked.connect(lambda: self._kill_selected(tree=True))
        head.addWidget(self.kill_tree_btn)
        root.addLayout(head)

        # Charts row
        charts_row = QHBoxLayout()
        charts_row.setSpacing(12)
        cpu_card = QFrame()
        cpu_card.setObjectName("PanelCard")
        ccl = QVBoxLayout(cpu_card)
        ccl.setContentsMargins(12, 10, 12, 10)
        self.cpu_chart = SparklineChart("CPU", theme.accent, 100.0, cpu_card)
        ccl.addWidget(self.cpu_chart)
        charts_row.addWidget(cpu_card, 1)

        ram_card = QFrame()
        ram_card.setObjectName("PanelCard")
        rcl = QVBoxLayout(ram_card)
        rcl.setContentsMargins(12, 10, 12, 10)
        self.ram_chart = SparklineChart("RAM", theme.status_running, 100.0, ram_card)
        rcl.addWidget(self.ram_chart)
        charts_row.addWidget(ram_card, 1)
        root.addLayout(charts_row)

        # Info bar (disk I/O, network, GPU, optional temperatures)
        info_card = QFrame()
        info_card.setObjectName("PanelCard")
        il = QVBoxLayout(info_card)
        il.setContentsMargins(14, 10, 14, 10)
        il.setSpacing(4)
        self.io_label = QLabel("Диск: —  ·  Сеть: —")
        self.gpu_label = QLabel("GPU: определение...")
        self.gpu_label.setObjectName("ToolMeta")
        self.temp_label = QLabel("")
        self.temp_label.setObjectName("ToolMeta")
        self.temp_label.hide()
        self.disks_label = QLabel("")
        self.disks_label.setObjectName("ToolMeta")
        il.addWidget(self.io_label)
        il.addWidget(self.gpu_label)
        il.addWidget(self.temp_label)
        il.addWidget(self.disks_label)
        root.addWidget(info_card)

        # Filter + virtualized process table
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Фильтр процессов по имени или PID...")
        self.filter_edit.textChanged.connect(self._apply_filter)
        root.addWidget(self.filter_edit)

        self.model = _ProcessTableModel(self)
        self.table = QTableView(self)
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(32)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 210)
        self.table.setColumnWidth(1, 82)
        self.table.setColumnWidth(2, 82)
        self.table.setColumnWidth(3, 100)
        self.table.setColumnWidth(4, 140)
        self.table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        root.addWidget(self.table, 1)

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        self.cpu_chart.set_theme_colors(theme.accent, theme.text_primary)
        self.ram_chart.set_theme_colors(theme.status_running, theme.text_primary)

    def set_poll_interval(self, interval_ms: int) -> None:
        self._timer.setInterval(max(1000, min(5000, int(interval_ms))))

    def set_window_active(self, active: bool) -> None:
        self._window_active = bool(active)
        if active and self.isVisible():
            self._timer.start()
            self._trigger_sample()
        else:
            self._timer.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._hw_probed:
            self._hw_probed = True
            threading.Thread(target=self._probe_hw, daemon=True).start()
        if self._window_active:
            self._timer.start()
            self._trigger_sample()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def cleanup(self) -> None:
        self._timer.stop()

    def _probe_hw(self) -> None:
        gpu = probe_gpu_info()
        temps = probe_temperatures()
        self._hw_ready.emit(gpu, temps)

    def _on_hw_ready(self, gpu: str, temps: object) -> None:
        self._gpu_info = gpu
        self.gpu_label.setText(f"GPU: {gpu}" if gpu else "GPU: нет данных WMI")
        tlist = list(temps) if isinstance(temps, list) else []
        self._temps = tlist
        if tlist:
            txt = "  ·  ".join(f"{name}: {val:.1f} °C" for name, val in tlist)
            self.temp_label.setText(f"Температуры: {txt}")
            self.temp_label.show()
        else:
            self.temp_label.hide()

    def _trigger_sample(self) -> None:
        if self._polling:
            return
        self._polling = True

        def _worker() -> None:
            try:
                snap = self._collector.sample(gpu_summary=self._gpu_info, temperatures=self._temps)
                procs = list_top_processes(200)
                self._sample_ready.emit(snap, procs)
            except Exception:
                self._polling = False

        threading.Thread(target=_worker, daemon=True).start()

    def _on_sample_ready(self, snap: object, procs: object) -> None:
        self._polling = False
        if isinstance(snap, SystemSnapshot):
            self.cpu_chart.push_value(snap.cpu_percent, f"{snap.cpu_percent:.1f}% ({len(snap.cpu_per_core)} потоков)")
            self.ram_chart.push_value(
                snap.ram_percent,
                f"{snap.ram_percent:.1f}% ({snap.ram_used_gb:.1f} / {snap.ram_total_gb:.1f} ГБ)",
            )
            self.telemetry_updated.emit(snap.cpu_percent, snap.ram_percent)
            self.io_label.setText(
                f"Диск: чтение {snap.disk_read_mb_s:.2f} МБ/с · запись {snap.disk_write_mb_s:.2f} МБ/с   |   "
                f"Сеть: ↓ {snap.net_recv_mb_s:.2f} МБ/с · ↑ {snap.net_sent_mb_s:.2f} МБ/с"
            )
            if snap.disks:
                d_txt = "  ·  ".join(
                    f"{d['drive']} {d['free_gb']:.1f} / {d['total_gb']:.1f} ГБ своб. ({d['percent']:.0f}%)"
                    for d in snap.disks
                )
                self.disks_label.setText(f"Диски: {d_txt}")
        if isinstance(procs, list):
            self._all_procs = procs
            self._apply_filter()

    def _on_selection_changed(self) -> None:
        if self._restoring_sel:
            return
        sel = self.table.selectionModel().selectedRows()
        if sel:
            row = self.model.row_at(sel[0].row())
            self._selected_pid = int(row["pid"]) if row else None
        else:
            self._selected_pid = None

    def _selected_process(self) -> dict[str, Any] | None:
        sel = self.table.selectionModel().selectedRows()
        if sel:
            return self.model.row_at(sel[0].row())
        if self._selected_pid is not None:
            for idx in range(self.model.rowCount()):
                row = self.model.row_at(idx)
                if row and int(row["pid"]) == self._selected_pid:
                    return row
        return None

    def _apply_filter(self) -> None:
        q = self.filter_edit.text().strip().lower()
        if not q:
            rows = self._all_procs
        else:
            rows = [r for r in self._all_procs if q in str(r["name"]).lower() or q in str(r["pid"])]
        vbar = self.table.verticalScrollBar()
        scroll_val = vbar.value()
        keep_pid = self._selected_pid
        self._restoring_sel = True
        try:
            self.model.set_rows(rows)
            if keep_pid is not None:
                for i, r in enumerate(rows):
                    if int(r["pid"]) == keep_pid:
                        idx = self.model.index(i, 0)
                        self.table.selectionModel().select(
                            idx,
                            QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
                        )
                        self.table.setCurrentIndex(idx)
                        break
        finally:
            self._restoring_sel = False
        vbar.setValue(scroll_val)

    def _open_selected_location(self) -> None:
        row = self._selected_process()
        if not row:
            QMessageBox.information(self, "Мониторинг системы", "Сначала выберите процесс в таблице.")
            return
        exe = str(row.get("exe") or "").strip()
        if not exe:
            QMessageBox.information(self, "Мониторинг системы", "Путь к исполняемому файлу недоступен (возможно, системный процесс).")
            return
        open_in_explorer(exe)

    def _kill_selected(self, *, tree: bool) -> None:
        row = self._selected_process()
        if not row:
            QMessageBox.information(self, "Мониторинг системы", "Сначала выберите процесс в таблице.")
            return
        pid = int(row["pid"])
        name = str(row["name"])
        ans = QMessageBox.question(
            self,
            "Завершение процесса",
            f"Завершить {'дерево процесса' if tree else 'процесс'} «{name}» (PID {pid})?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        ok, msg = terminate_process(pid, tree=tree, allow_uac=True)
        if ok:
            self._selected_pid = None
            QMessageBox.information(self, "Готово", msg)
            self._trigger_sample()
        else:
            QMessageBox.warning(self, "Ошибка", msg)
