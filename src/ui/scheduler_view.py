"""Scheduler UI view managing periodic non-overlapping launcher tasks."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from src.models import ThemeConfig
from src.scheduler import TaskScheduler


class SchedulerView(QWidget):
    def __init__(self, scheduler: TaskScheduler, theme: ThemeConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scheduler = scheduler
        self._theme = theme
        self._rows: dict[str, tuple[QCheckBox, QSpinBox, QLabel, QPushButton, QPushButton]] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        title = QLabel("Планировщик задач")
        title.setObjectName("PageTitle")
        sub = QLabel("Периодические задачи работают пока лаунчер открыт или в трее. Задачи никогда не пересекаются.")
        sub.setObjectName("PageSubtitle")
        root.addWidget(title)
        root.addWidget(sub)

        for job in self._scheduler.jobs:
            card = QFrame()
            card.setObjectName("PanelCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(16, 12, 16, 12)
            cl.setSpacing(6)

            top = QHBoxLayout()
            chk = QCheckBox(job.name)
            chk.setChecked(job.enabled)
            chk.toggled.connect(lambda val, jid=job.id: self._scheduler.update_job(jid, enabled=val))
            top.addWidget(chk, 1)

            top.addWidget(QLabel("Каждые:"))
            spin = QSpinBox()
            spin.setRange(1, 10080)
            spin.setSuffix(" мин")
            spin.setMinimumWidth(116)
            spin.setValue(job.interval_min)
            spin.valueChanged.connect(lambda val, jid=job.id: self._scheduler.update_job(jid, interval_min=val))
            top.addWidget(spin)

            btn_run = QPushButton("Запустить")
            btn_run.setObjectName("AccentBtn")
            btn_run.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_run.clicked.connect(lambda _c=False, jid=job.id: self._on_run_clicked(jid))
            top.addWidget(btn_run)

            btn_cancel = QPushButton("Отмена")
            btn_cancel.setEnabled(False)
            btn_cancel.clicked.connect(lambda _c=False, jid=job.id: self._on_cancel_clicked(jid))
            top.addWidget(btn_cancel)
            cl.addLayout(top)

            desc = QLabel(job.description)
            desc.setObjectName("ToolMeta")
            desc.setWordWrap(True)
            cl.addWidget(desc)

            status = QLabel()
            status.setObjectName("ToolMeta")
            cl.addWidget(status)

            self._rows[job.id] = (chk, spin, status, btn_run, btn_cancel)
            root.addWidget(card)

        root.addStretch(1)
        self._scheduler.jobs_updated.connect(self._refresh)
        self._refresh()

    def set_theme(self, theme: ThemeConfig) -> None:
        self._theme = theme

    def _on_run_clicked(self, job_id: str) -> None:
        if not self._scheduler.run_job_now(job_id):
            active_id = self._scheduler.active_job_id()
            if active_id and active_id != job_id:
                active_job = next((j for j in self._scheduler.jobs if j.id == active_id), None)
                name = active_job.name if active_job else active_id
                QMessageBox.information(
                    self,
                    "Планировщик задач",
                    f"Сейчас уже выполняется задача «{name}». Дождитесь её завершения или нажмите «Отмена».",
                )
            elif active_id == job_id:
                QMessageBox.information(self, "Планировщик задач", "Эта задача уже выполняется.")
            else:
                QMessageBox.information(self, "Планировщик задач", "Не удалось запустить задачу (обработчик недоступен).")

    def _on_cancel_clicked(self, job_id: str) -> None:
        self._scheduler.cancel_job(job_id)
        widgets = self._rows.get(job_id)
        if widgets:
            widgets[2].setText("Статус: отмена...")

    def _refresh(self) -> None:
        for job in self._scheduler.jobs:
            widgets = self._rows.get(job.id)
            if not widgets:
                continue
            _chk, _spin, status_lbl, btn_run, btn_cancel = widgets
            running = self._scheduler.is_job_running(job.id)
            if running:
                status_lbl.setText("Статус: выполняется...")
            else:
                ts = job.last_run_at or "—"
                status_lbl.setText(f"Последний запуск: {ts} · {job.last_status}")
            btn_run.setEnabled(not running)
            btn_cancel.setEnabled(running)
