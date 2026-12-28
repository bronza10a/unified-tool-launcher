"""Profiles view: manage and execute multi-tool launch/stop scenarios with delays."""

from __future__ import annotations

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.models import ProfileItem, ToolItem
from src.ui.dialogs import ProfileEditDialog


class ProfilesView(QWidget):
    profiles_changed = pyqtSignal(list)   # list[ProfileItem]
    run_profile_requested = pyqtSignal(str)  # profile_id

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._profiles: list[ProfileItem] = []
        self._tools: list[ToolItem] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        top = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("Профили (сценарии)")
        title.setObjectName("PageTitle")
        subtitle = QLabel("Запускайте и останавливайте группу инструментов одним кликом с заданными задержками.")
        subtitle.setObjectName("PageSubtitle")
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        top.addLayout(title_col, 1)

        add_btn = QPushButton("+ Создать профиль")
        add_btn.setObjectName("AccentBtn")
        add_btn.clicked.connect(self._create_profile)
        top.addWidget(add_btn)
        root.addLayout(top)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.list_container = QWidget()
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 4, 0)
        self.list_layout.setSpacing(12)
        self.scroll.setWidget(self.list_container)
        root.addWidget(self.scroll, 1)

    def set_data(self, profiles: list[ProfileItem], tools: list[ToolItem]) -> None:
        self._profiles = profiles
        self._tools = tools
        self._rebuild()

    def _rebuild(self) -> None:
        while self.list_layout.count():
            item = self.list_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        tools_map = {t.id: t.name for t in self._tools}

        if not self._profiles:
            empty = QFrame()
            empty.setObjectName("PanelCard")
            el = QVBoxLayout(empty)
            el.setContentsMargins(24, 32, 24, 32)
            lbl = QLabel("Пока нет ни одного профиля.\nНажмите «+ Создать профиль», чтобы собрать сценарий (например: zapret → пауза 2с → Discord).")
            lbl.setObjectName("PageSubtitle")
            el.addWidget(lbl)
            self.list_layout.addWidget(empty)
            self.list_layout.addStretch(1)
            return

        for prof in self._profiles:
            card = QFrame()
            card.setObjectName("PanelCard")
            cl = QHBoxLayout(card)
            cl.setContentsMargins(18, 14, 18, 14)
            cl.setSpacing(12)

            info = QVBoxLayout()
            info.setSpacing(4)
            name_lbl = QLabel(prof.name)
            name_lbl.setObjectName("SectionTitle")
            info.addWidget(name_lbl)

            if prof.actions:
                parts: list[str] = []
                for step in prof.actions:
                    tname = tools_map.get(step.tool_id, "?")
                    verb = "Запуск" if step.action == "start" else "Стоп"
                    delay = f"+{step.delay_ms}мс " if step.delay_ms > 0 else ""
                    parts.append(f"{delay}{verb} {tname}")
                desc = " → ".join(parts)
            else:
                desc = "Нет шагов"
            desc_lbl = QLabel(desc)
            desc_lbl.setObjectName("ToolMeta")
            desc_lbl.setWordWrap(True)
            info.addWidget(desc_lbl)
            cl.addLayout(info, 1)

            run_btn = QPushButton("Запустить")
            run_btn.setObjectName("SuccessBtn")
            run_btn.clicked.connect(lambda _c=False, pid=prof.id: self.run_profile_requested.emit(pid))
            edit_btn = QPushButton("Изменить")
            edit_btn.clicked.connect(lambda _c=False, pid=prof.id: self._edit_profile(pid))
            del_btn = QPushButton("Удалить")
            del_btn.setObjectName("DangerBtn")
            del_btn.clicked.connect(lambda _c=False, pid=prof.id: self._delete_profile(pid))

            cl.addWidget(run_btn)
            cl.addWidget(edit_btn)
            cl.addWidget(del_btn)
            self.list_layout.addWidget(card)

        self.list_layout.addStretch(1)

    def _create_profile(self) -> None:
        if not self._tools:
            QMessageBox.information(self, "Профили", "Сначала добавьте хотя бы один инструмент на главном экране.")
            return
        dlg = ProfileEditDialog(ProfileItem(name="Новый профиль"), self._tools, self)
        if dlg.exec() and dlg.result_profile:
            self._profiles.append(dlg.result_profile)
            self.profiles_changed.emit(self._profiles)
            self._rebuild()

    def _edit_profile(self, profile_id: str) -> None:
        prof = next((p for p in self._profiles if p.id == profile_id), None)
        if not prof:
            return
        dlg = ProfileEditDialog(prof, self._tools, self)
        if dlg.exec() and dlg.result_profile:
            idx = self._profiles.index(prof)
            self._profiles[idx] = dlg.result_profile
            self.profiles_changed.emit(self._profiles)
            self._rebuild()

    def _delete_profile(self, profile_id: str) -> None:
        prof = next((p for p in self._profiles if p.id == profile_id), None)
        if not prof:
            return
        ans = QMessageBox.question(
            self,
            "Удалить профиль",
            f"Удалить профиль «{prof.name}»?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._profiles = [p for p in self._profiles if p.id != profile_id]
            self.profiles_changed.emit(self._profiles)
            self._rebuild()
