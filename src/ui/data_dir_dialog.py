"""Dialog for managing launcher data directory: portable data\\, custom path, and mode comparison."""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.paths import (
    copy_user_data,
    create_portable_data_dir,
    get_data_dir_info,
    set_custom_data_dir,
)
from src.win_utils import open_in_explorer


class DataDirDialog(QDialog):
    """Manage portable data\\ folder, manual path override, and explain differences between modes."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Папка данных лаунчера (data\\)")
        self.setMinimumWidth(620)
        self.data_dir_changed = False

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        title = QLabel("Хранение данных лаунчера")
        title.setObjectName("PageTitle")
        root.addWidget(title)

        # Status card
        status_card = QFrame(self)
        status_card.setObjectName("PanelCard")
        sl = QVBoxLayout(status_card)
        sl.setContentsMargins(14, 12, 14, 12)
        sl.setSpacing(6)

        self.mode_lbl = QLabel()
        self.mode_lbl.setObjectName("SectionTitle")
        self.current_path_lbl = QLabel()
        self.current_path_lbl.setObjectName("ToolMeta")
        self.current_path_lbl.setWordWrap(True)
        self.current_path_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.portable_status_lbl = QLabel()
        self.portable_status_lbl.setWordWrap(True)

        sl.addWidget(self.mode_lbl)
        sl.addWidget(self.current_path_lbl)
        sl.addWidget(self.portable_status_lbl)
        root.addWidget(status_card)

        # Actions grid (2x2 so buttons never clip)
        act_grid = QGridLayout()
        act_grid.setSpacing(10)

        self.btn_create_portable = QPushButton("Создать data\\ рядом с лаунчером")
        self.btn_create_portable.setObjectName("AccentBtn")
        self.btn_create_portable.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_create_portable.clicked.connect(self._create_portable)

        self.btn_pick_custom = QPushButton("Указать папку вручную...")
        self.btn_pick_custom.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pick_custom.clicked.connect(self._pick_custom)

        self.btn_open_current = QPushButton("Открыть текущую папку")
        self.btn_open_current.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_current.clicked.connect(self._open_current)

        self.btn_reset_custom = QPushButton("Сбросить ручной путь")
        self.btn_reset_custom.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_reset_custom.clicked.connect(self._reset_custom)

        act_grid.addWidget(self.btn_create_portable, 0, 0)
        act_grid.addWidget(self.btn_pick_custom, 0, 1)
        act_grid.addWidget(self.btn_open_current, 1, 0)
        act_grid.addWidget(self.btn_reset_custom, 1, 1)
        act_grid.setColumnStretch(0, 1)
        act_grid.setColumnStretch(1, 1)
        root.addLayout(act_grid)

        # Explanation card: difference with vs without data\
        diff_card = QFrame(self)
        diff_card.setObjectName("PanelCard")
        dl = QVBoxLayout(diff_card)
        dl.setContentsMargins(14, 12, 14, 12)
        dl.setSpacing(8)

        diff_title = QLabel("В чём разница: с папкой data\\ рядом или без неё?")
        diff_title.setObjectName("SectionTitle")
        dl.addWidget(diff_title)

        diff_text = QLabel(
            "<b>• С папкой data\\ рядом с .exe (Портативный режим):</b><br>"
            "Все настройки, карточки, профили, темы, карантин и логи хранятся в папке <code>data\\</code> прямо рядом с "
            "<code>UnifiedToolLauncher.exe</code>. Удобно переносить лаунчер на флешку или другой ПК — всё сохранится, а система Windows не засоряется.<br><br>"
            "<b>• Без папки data\\ рядом (Профиль Windows %APPDATA%):</b><br>"
            "Если рядом с .exe нет папки <code>data\\</code> (или папка защищена от записи, например <code>Program Files</code>), "
            "данные хранятся в профиле текущего пользователя Windows (<code>%APPDATA%\\UnifiedToolLauncher</code>). "
            "Удобно, если вы держите один .exe на Рабочем столе без лишних папок рядом, но при переносе .exe настройки не перенесутся вместе с ним.<br><br>"
            "<b>• Свой путь вручную:</b><br>"
            "Вы можете выбрать любую папку (например, на другом диске или в облачной синхронизации). "
            "Путь сохраняется в <code>utl_data_path.txt</code> и используется при каждом запуске."
        )
        diff_text.setWordWrap(True)
        diff_text.setTextFormat(Qt.TextFormat.RichText)
        dl.addWidget(diff_text)
        root.addWidget(diff_card)

        # Footer
        foot = QHBoxLayout()
        foot.addStretch(1)
        btn_close = QPushButton("Закрыть")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        root.addLayout(foot)

        self._refresh_status()

    def _refresh_status(self) -> None:
        info = get_data_dir_info()
        mode = str(info["mode"])
        mode_names = {
            "portable": "Текущий режим: Портативный (папка data\\ рядом с лаунчером)",
            "custom": "Текущий режим: Пользовательская папка (указана вручную)",
            "appdata": "Текущий режим: Профиль Windows (%APPDATA%, без папки data\\ рядом)",
            "env": "Текущий режим: Переопределено через переменную UTL_DATA_DIR",
        }
        self.mode_lbl.setText(mode_names.get(mode, mode))
        self.current_path_lbl.setText(f"Активная папка данных: {info['current_dir']}")

        if info["portable_exists"]:
            self.portable_status_lbl.setText(f"✓ Папка data\\ найдена рядом с лаунчером: {info['portable_dir']}")
            self.btn_create_portable.setText("Использовать data\\ рядом с лаунчером")
            self.btn_create_portable.setEnabled(mode != "portable")
        else:
            self.portable_status_lbl.setText(
                f"⚠ Папка data\\ рядом с лаунчером НЕ найдена ({info['portable_dir']}). "
                "Нажмите «Создать data\\ рядом с лаунчером» для портативного режима."
            )
            self.btn_create_portable.setText("Создать data\\ рядом с лаунчером")
            self.btn_create_portable.setEnabled(bool(info["portable_writable"]))

        self.btn_reset_custom.setEnabled(info["custom_dir"] is not None)

    def _create_portable(self) -> None:
        info = get_data_dir_info()
        cur_dir: Path = info["current_dir"]
        ok, msg, _portable = create_portable_data_dir(migrate_from=cur_dir)
        if ok:
            self.data_dir_changed = True
            self._refresh_status()
            QMessageBox.information(self, "Папка data\\", msg)
        else:
            QMessageBox.warning(self, "Папка data\\", msg)

    def _pick_custom(self) -> None:
        info = get_data_dir_info()
        cur_dir: Path = info["current_dir"]
        folder = QFileDialog.getExistingDirectory(self, "Выберите папку для хранения данных лаунчера", str(cur_dir))
        if not folder:
            return
        dest = Path(folder)
        ok, msg = set_custom_data_dir(dest)
        if not ok:
            QMessageBox.warning(self, "Папка данных", msg)
            return
        copied = copy_user_data(cur_dir, dest)
        self.data_dir_changed = True
        self._refresh_status()
        extra = f"\nПеренесено существующих файлов конфигурации: {copied}." if copied > 0 else ""
        QMessageBox.information(self, "Папка данных", f"{msg}{extra}")

    def _reset_custom(self) -> None:
        ok, msg = set_custom_data_dir(None)
        if ok:
            self.data_dir_changed = True
            self._refresh_status()
            QMessageBox.information(self, "Папка данных", msg)

    def _open_current(self) -> None:
        info = get_data_dir_info()
        open_in_explorer(info["current_dir"])
