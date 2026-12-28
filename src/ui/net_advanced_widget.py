"""Extended Network Doctor panel (CDN speed test, live ping/jitter chart, DNS/reset, LAN scanner, ports)."""

from __future__ import annotations

import threading
from collections import deque

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableView,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.models import ThemeConfig
from src.net_doctor.advanced_tools import (
    CDN_SPEED_SOURCES,
    DNS_PRESETS,
    PortEntry,
    apply_dns_preset,
    compute_jitter,
    list_active_adapters,
    list_listening_ports,
    ping_once_ms,
    reset_network_stack,
    run_cdn_download_test,
    scan_local_network,
)
from src.ui.system_monitor_view import SparklineChart

_PORT_HEADERS = ["Протокол", "Локальный адрес", "Удалённый адрес", "Статус", "PID", "Процесс"]


class _PortsModel(QAbstractTableModel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[PortEntry] = []

    def set_rows(self, rows: list[PortEntry]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(_PORT_HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return _PORT_HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        e = self._rows[index.row()]
        c = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return (e.proto, e.local_addr, e.remote_addr, e.status, str(e.pid), e.process_name)[c]
        if role == Qt.ItemDataRole.ToolTipRole:
            return str((e.proto, e.local_addr, e.remote_addr, e.status, str(e.pid), f"{e.process_name} ({e.exe_path})" if e.exe_path else e.process_name)[c] or "")
        return None


class NetAdvancedToolsWidget(QWidget):
    _speed_progress = pyqtSignal(int, float)
    _speed_done = pyqtSignal(bool, float, str)
    _ping_sample = pyqtSignal(object)  # float | None
    _op_done = pyqtSignal(str, bool, str)
    _lan_done = pyqtSignal(object)
    _ports_done = pyqtSignal(object)

    def __init__(self, theme: ThemeConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = theme
        self._speed_cancel = threading.Event()
        self._lan_cancel = threading.Event()
        self._ping_samples: deque[float] = deque(maxlen=120)
        self._ping_busy = False
        self._all_ports: list[PortEntry] = []

        self._speed_progress.connect(self._on_speed_progress)
        self._speed_done.connect(self._on_speed_done)
        self._ping_sample.connect(self._on_ping_sample)
        self._op_done.connect(self._on_op_done)
        self._lan_done.connect(self._on_lan_done)
        self._ports_done.connect(self._on_ports_done)

        self._ping_timer = QTimer(self)
        self._ping_timer.setInterval(1500)
        self._ping_timer.timeout.connect(self._tick_ping)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        self.tabs = QTabWidget(self)
        root.addWidget(self.tabs, 1)

        # Sub-tab 1: Ping/Jitter + CDN speed test
        t1 = QWidget()
        l1 = QVBoxLayout(t1)
        pbar = QHBoxLayout()
        pbar.addWidget(QLabel("Узел пинга:"))
        self.ping_host_edit = QLineEdit("1.1.1.1")
        self.ping_host_edit.setFixedWidth(160)
        self.btn_ping_toggle = QPushButton("Запустить мониторинг пинга")
        self.btn_ping_toggle.setObjectName("AccentBtn")
        self.btn_ping_toggle.clicked.connect(self._toggle_ping)
        self.ping_stats_lbl = QLabel("Ожидание...")
        self.ping_stats_lbl.setObjectName("ToolMeta")
        pbar.addWidget(self.ping_host_edit)
        pbar.addWidget(self.btn_ping_toggle)
        pbar.addWidget(self.ping_stats_lbl, 1)
        l1.addLayout(pbar)

        self.ping_chart = SparklineChart("Ping (мс)", theme.accent, 150.0, t1)
        self.ping_chart.setMinimumHeight(140)
        l1.addWidget(self.ping_chart)

        speed_card = QFrame()
        speed_card.setObjectName("PanelCard")
        sl = QVBoxLayout(speed_card)
        sl.setContentsMargins(14, 10, 14, 12)
        srow = QHBoxLayout()
        srow.addWidget(QLabel("Замер скорости скачивания:"))
        self.cdn_combo = QComboBox()
        self.cdn_combo.setMinimumWidth(210)
        for sid, lbl, _u in CDN_SPEED_SOURCES:
            self.cdn_combo.addItem(lbl, sid)
        self.cdn_combo.setCurrentIndex(1)  # Cloudflare by default, user can pick disabled
        self.btn_speed_start = QPushButton("Тест скорости")
        self.btn_speed_start.clicked.connect(self._start_speed_test)
        self.btn_speed_cancel = QPushButton("Отмена")
        self.btn_speed_cancel.setEnabled(False)
        self.btn_speed_cancel.clicked.connect(lambda: self._speed_cancel.set())
        srow.addWidget(self.cdn_combo, 1)
        srow.addWidget(self.btn_speed_start)
        srow.addWidget(self.btn_speed_cancel)
        sl.addLayout(srow)
        self.speed_progress = QProgressBar()
        sl.addWidget(self.speed_progress)
        self.speed_lbl = QLabel("Выберите источник (или «Отключено»).")
        self.speed_lbl.setObjectName("ToolMeta")
        sl.addWidget(self.speed_lbl)
        l1.addWidget(speed_card)
        l1.addStretch(1)
        self.tabs.addTab(t1, "Пинг и Скорость")

        # Sub-tab 2: DNS & Stack Reset
        t2 = QWidget()
        l2 = QVBoxLayout(t2)
        dns_card = QFrame()
        dns_card.setObjectName("PanelCard")
        dl = QVBoxLayout(dns_card)
        dl.setContentsMargins(14, 12, 14, 12)
        dl.setSpacing(10)
        arow = QHBoxLayout()
        arow.addWidget(QLabel("Адаптер:"))
        self.adapter_combo = QComboBox()
        self.adapter_combo.setMinimumWidth(210)
        btn_ref_adapters = QPushButton("Обновить")
        btn_ref_adapters.clicked.connect(self._refresh_adapters)
        arow.addWidget(self.adapter_combo, 1)
        arow.addWidget(btn_ref_adapters)
        dl.addLayout(arow)

        prow = QHBoxLayout()
        prow.addWidget(QLabel("DNS пресет [UAC]:"))
        self.dns_combo = QComboBox()
        self.dns_combo.setMinimumWidth(230)
        for pid, lbl, _ips in DNS_PRESETS:
            self.dns_combo.addItem(lbl, pid)
        self.btn_apply_dns = QPushButton("Применить DNS")
        self.btn_apply_dns.setObjectName("AccentBtn")
        self.btn_apply_dns.clicked.connect(self._apply_dns)
        prow.addWidget(self.dns_combo, 1)
        prow.addWidget(self.btn_apply_dns)
        dl.addLayout(prow)
        dl.addWidget(QLabel("Предыдущий DNS автоматически сохраняется в Журнале действий для отката в 1 клик."))
        l2.addWidget(dns_card)

        reset_card = QFrame()
        reset_card.setObjectName("PanelCard")
        rl = QHBoxLayout(reset_card)
        rl.setContentsMargins(14, 12, 14, 12)
        rl.addWidget(QLabel("Сброс сетевого стека (flushdns + winsock + ip reset) [UAC]:"), 1)
        self.btn_reset_net = QPushButton("Сбросить сеть...")
        self.btn_reset_net.setObjectName("DangerBtn")
        self.btn_reset_net.clicked.connect(self._reset_network)
        rl.addWidget(self.btn_reset_net)
        l2.addWidget(reset_card)
        l2.addStretch(1)
        self.tabs.addTab(t2, "DNS и Сброс сети")

        # Sub-tab 3: LAN Scanner
        t3 = QWidget()
        l3 = QVBoxLayout(t3)
        lbar = QHBoxLayout()
        self.btn_lan_scan = QPushButton("Сканировать локальную сеть (/24)")
        self.btn_lan_scan.setObjectName("AccentBtn")
        self.btn_lan_scan.clicked.connect(self._start_lan_scan)
        self.btn_lan_cancel = QPushButton("Отмена")
        self.btn_lan_cancel.setEnabled(False)
        self.btn_lan_cancel.clicked.connect(lambda: self._lan_cancel.set())
        self.lan_lbl = QLabel("ARP + Ping Sweep (макс. 24 потока)")
        self.lan_lbl.setObjectName("ToolMeta")
        lbar.addWidget(self.btn_lan_scan)
        lbar.addWidget(self.btn_lan_cancel)
        lbar.addWidget(self.lan_lbl, 1)
        l3.addLayout(lbar)
        self.lan_table = QTableWidget(0, 3)
        self.lan_table.setHorizontalHeaderLabels(["IP адрес", "MAC адрес", "Отклик"])
        self.lan_table.setAlternatingRowColors(True)
        self.lan_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.lan_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.lan_table.setWordWrap(False)
        self.lan_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.lan_table.verticalHeader().setVisible(False)
        self.lan_table.verticalHeader().setDefaultSectionSize(32)
        self.lan_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        l3.addWidget(self.lan_table, 1)
        self.tabs.addTab(t3, "LAN-сканер")

        # Sub-tab 4: Listening Ports -> Process
        t4 = QWidget()
        l4 = QVBoxLayout(t4)
        ptbar = QHBoxLayout()
        self.ports_filter = QLineEdit()
        self.ports_filter.setPlaceholderText("Фильтр по порту, адресу, процессу или PID...")
        self.ports_filter.textChanged.connect(self._apply_ports_filter)
        self.btn_ports_refresh = QPushButton("Обновить порты")
        self.btn_ports_refresh.clicked.connect(self._refresh_ports)
        ptbar.addWidget(self.ports_filter, 1)
        ptbar.addWidget(self.btn_ports_refresh)
        l4.addLayout(ptbar)
        self.ports_model = _PortsModel(self)
        self.ports_table = QTableView(self)
        self.ports_table.setModel(self.ports_model)
        self.ports_table.setAlternatingRowColors(True)
        self.ports_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.ports_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ports_table.setWordWrap(False)
        self.ports_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.ports_table.verticalHeader().setVisible(False)
        self.ports_table.verticalHeader().setDefaultSectionSize(32)
        phdr = self.ports_table.horizontalHeader()
        phdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        phdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        phdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        phdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        phdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        phdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.ports_table.setColumnWidth(0, 82)
        self.ports_table.setColumnWidth(1, 180)
        self.ports_table.setColumnWidth(2, 180)
        self.ports_table.setColumnWidth(3, 120)
        self.ports_table.setColumnWidth(4, 78)
        l4.addWidget(self.ports_table, 1)
        self.tabs.addTab(t4, "Порты и процессы")

        self._refresh_adapters()
        self._refresh_ports()

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme
        self.ping_chart.set_theme_colors(theme.accent, theme.text_primary)

    def cleanup(self) -> None:
        self._ping_timer.stop()
        self._speed_cancel.set()
        self._lan_cancel.set()

    def hideEvent(self, event) -> None:
        self._ping_timer.stop()
        self.btn_ping_toggle.setText("Запустить мониторинг пинга")
        super().hideEvent(event)

    def _toggle_ping(self) -> None:
        if self._ping_timer.isActive():
            self._ping_timer.stop()
            self.btn_ping_toggle.setText("Запустить мониторинг пинга")
        else:
            self._ping_samples.clear()
            self._ping_timer.start()
            self.btn_ping_toggle.setText("Остановить пинг")
            self._tick_ping()

    def _tick_ping(self) -> None:
        if self._ping_busy:
            return
        host = self.ping_host_edit.text().strip() or "1.1.1.1"
        self._ping_busy = True

        def _worker() -> None:
            rtt = ping_once_ms(host, timeout_ms=1000)
            self._ping_sample.emit(rtt)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_ping_sample(self, rtt: object) -> None:
        self._ping_busy = False
        if isinstance(rtt, (int, float)):
            val = float(rtt)
            self._ping_samples.append(val)
            jit = compute_jitter(list(self._ping_samples))
            self.ping_chart.push_value(val, f"{val:.1f} мс · jitter {jit:.1f} мс")
            self.ping_stats_lbl.setText(f"Последний: {val:.1f} мс · Джиттер: {jit:.1f} мс")
        else:
            self.ping_chart.push_value(150.0, "ПОТЕРЯ")
            self.ping_stats_lbl.setText("Таймаут / потеря пакета")

    def _start_speed_test(self) -> None:
        sid = str(self.cdn_combo.currentData() or "disabled")
        if sid == "disabled":
            QMessageBox.information(self, "Тест скорости", "Выберите CDN-источник в выпадающем списке.")
            return
        self._speed_cancel.clear()
        self.speed_progress.setValue(0)
        self.btn_speed_start.setEnabled(False)
        self.btn_speed_cancel.setEnabled(True)
        self.speed_lbl.setText("Загрузка тестового файла...")

        def _worker() -> None:
            ok, mbps, msg = run_cdn_download_test(
                sid,
                cancel_event=self._speed_cancel,
                progress_cb=lambda pct, spd: self._speed_progress.emit(pct, spd),
            )
            self._speed_done.emit(ok, mbps, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_speed_progress(self, pct: int, mbps: float) -> None:
        self.speed_progress.setValue(pct)
        self.speed_lbl.setText(f"Текущая скорость: {mbps:.1f} Мбит/с")

    def _on_speed_done(self, ok: bool, _mbps: float, msg: str) -> None:
        self.btn_speed_start.setEnabled(True)
        self.btn_speed_cancel.setEnabled(False)
        self.speed_progress.setValue(100 if ok else 0)
        self.speed_lbl.setText(msg)

    def _refresh_adapters(self) -> None:
        self.adapter_combo.clear()
        for name in list_active_adapters():
            self.adapter_combo.addItem(name, name)

    def _apply_dns(self) -> None:
        adapter = str(self.adapter_combo.currentData() or "").strip()
        if not adapter:
            return
        pid = str(self.dns_combo.currentData() or "dhcp")
        ips = next((servers for p, _lbl, servers in DNS_PRESETS if p == pid), [])
        ans = QMessageBox.question(
            self,
            "Смена DNS [UAC]",
            f"Применить DNS для адаптера «{adapter}»?\nБудет запрошено подтверждение UAC.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.btn_apply_dns.setEnabled(False)

        def _worker() -> None:
            ok, msg = apply_dns_preset(adapter, ips)
            self._op_done.emit("dns", ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _reset_network(self) -> None:
        ans = QMessageBox.question(
            self,
            "Сброс сетевого стека [UAC]",
            "Выполнить flushdns, winsock reset и int ip reset?\nМожет потребоваться перезагрузка ПК.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self.btn_reset_net.setEnabled(False)

        def _worker() -> None:
            ok, msg = reset_network_stack()
            self._op_done.emit("reset", ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_op_done(self, kind: str, ok: bool, msg: str) -> None:
        if kind == "dns":
            self.btn_apply_dns.setEnabled(True)
        elif kind == "reset":
            self.btn_reset_net.setEnabled(True)
        if ok:
            QMessageBox.information(self, "Готово", msg)
        else:
            QMessageBox.warning(self, "Ошибка", msg)

    def _start_lan_scan(self) -> None:
        self._lan_cancel.clear()
        self.btn_lan_scan.setEnabled(False)
        self.btn_lan_cancel.setEnabled(True)
        self.lan_lbl.setText("Сканирование локальной подсети...")

        def _worker() -> None:
            rows = scan_local_network(cancel_event=self._lan_cancel, max_workers=24)
            self._lan_done.emit(rows)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_lan_done(self, rows_obj: object) -> None:
        rows = list(rows_obj) if isinstance(rows_obj, list) else []
        self.btn_lan_scan.setEnabled(True)
        self.btn_lan_cancel.setEnabled(False)
        self.lan_table.setRowCount(len(rows))
        for r, item in enumerate(rows):
            self.lan_table.setItem(r, 0, QTableWidgetItem(item["ip"]))
            self.lan_table.setItem(r, 1, QTableWidgetItem(item["mac"]))
            self.lan_table.setItem(r, 2, QTableWidgetItem(item["ping"]))
        self.lan_lbl.setText(f"Найдено узлов: {len(rows)}")

    def _refresh_ports(self) -> None:
        def _worker() -> None:
            self._ports_done.emit(list_listening_ports())

        threading.Thread(target=_worker, daemon=True).start()

    def _on_ports_done(self, ports_obj: object) -> None:
        self._all_ports = list(ports_obj) if isinstance(ports_obj, list) else []
        self._apply_ports_filter()

    def _apply_ports_filter(self) -> None:
        q = self.ports_filter.text().strip().lower()
        rows = [
            e for e in self._all_ports
            if not q or q in f"{e.proto} {e.local_addr} {e.remote_addr} {e.status} {e.pid} {e.process_name}".lower()
        ]
        self.ports_model.set_rows(rows)
