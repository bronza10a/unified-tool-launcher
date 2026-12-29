"""Dialogs for adding tools (folder scanner / file), editing tools, viewing logs, and editing profiles."""

from __future__ import annotations

import os
import re
from pathlib import Path

from typing import TYPE_CHECKING

from PyQt6.QtCore import QFileInfo, QSize, QTimer, Qt
from PyQt6.QtGui import QFontMetrics, QIcon
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFileIconProvider,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

if TYPE_CHECKING:
    from src.process_manager import ProcessManager

from src.models import (
    CategoryItem,
    ProfileAction,
    ProfileItem,
    STOP_MODE_CHOICES,
    TOOL_CATEGORY_CHOICES,
    ToolItem,
    default_categories,
    new_id,
)
from src.scanner import (
    DiscoveredApp,
    ScanResult,
    detect_process_names_from_bat,
    discover_installed_shortcuts,
    parse_lnk_shortcut,
    parse_url_shortcut,
    scan_folder,
    suggest_category,
)


def _combo_set_data(combo: QComboBox, value: str) -> None:
    idx = combo.findData(value)
    if idx >= 0:
        combo.setCurrentIndex(idx)


class AddFolderToolDialog(QDialog):
    """Presents scanned candidates from a folder so user picks main entry and extra scripts."""

    def __init__(
        self,
        scan: ScanResult,
        parent: QWidget | None = None,
        categories: list[CategoryItem] | None = None,
    ) -> None:
        super().__init__(parent)
        self.scan = scan
        self.result_tool: ToolItem | None = None
        self.setWindowTitle("Добавление из папки")
        self.resize(660, 580)
        self.setMinimumSize(560, 440)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        header = QLabel(f"Найдено в папке: {scan.folder}")
        header.setObjectName("SectionTitle")
        header.setWordWrap(True)
        layout.addWidget(header)

        form = QFormLayout()
        form.setSpacing(8)

        self.name_edit = QLineEdit(scan.suggested_name)
        form.addRow("Название:", self.name_edit)

        self.cat_combo = QComboBox()
        cat_items = categories if categories else default_categories()
        for cat in cat_items:
            self.cat_combo.addItem(cat.name, cat.id)
        if self.cat_combo.findData(scan.suggested_category) >= 0:
            _combo_set_data(self.cat_combo, scan.suggested_category)
        elif self.cat_combo.findData("other") >= 0:
            _combo_set_data(self.cat_combo, "other")
        elif self.cat_combo.count() > 0:
            self.cat_combo.setCurrentIndex(0)
        form.addRow("Категория:", self.cat_combo)

        self.entry_combo = QComboBox()
        for path in scan.all_candidates:
            rel = os.path.relpath(path, scan.folder)
            self.entry_combo.addItem(rel, path)
        if scan.suggested_entry:
            _combo_set_data(self.entry_combo, scan.suggested_entry)
        self.entry_combo.currentIndexChanged.connect(self._on_entry_changed)
        form.addRow("Основной файл:", self.entry_combo)

        self.args_edit = QLineEdit("")
        self.args_edit.setPlaceholderText("Необязательно, например: --minimized --port 8080")
        form.addRow("Аргументы запуска:", self.args_edit)

        self.proc_edit = QLineEdit(", ".join(scan.suggested_process_names))
        self.proc_edit.setPlaceholderText("Например: winws.exe, Discord.exe")
        form.addRow("Процессы (через запятую):", self.proc_edit)

        self.stop_mode_combo = QComboBox()
        for mid, mlabel in STOP_MODE_CHOICES:
            self.stop_mode_combo.addItem(mlabel, mid)
        _combo_set_data(self.stop_mode_combo, "taskkill_tree")
        form.addRow("Режим остановки:", self.stop_mode_combo)

        layout.addLayout(form)

        # Extra checkboxes
        flags_row = QHBoxLayout()
        self.chk_admin = QCheckBox("Запускать от администратора")
        self.chk_admin.setChecked(scan.suggested_category == "dpi")
        self.chk_console = QCheckBox("Показывать консоль")
        self.chk_autostart = QCheckBox("Автозапуск с лаунчером")
        flags_row.addWidget(self.chk_admin)
        flags_row.addWidget(self.chk_console)
        flags_row.addWidget(self.chk_autostart)
        layout.addLayout(flags_row)

        scripts_head = QHBoxLayout()
        scripts_lbl = QLabel("Дополнительные скрипты / конфиги (для быстрого переключения в развёртке):")
        scripts_lbl.setObjectName("ToolMeta")
        scripts_head.addWidget(scripts_lbl, 1)
        self.btn_select_all_scripts = QPushButton("Выбрать все")
        self.btn_select_all_scripts.clicked.connect(lambda: self._set_all_scripts_checked(True))
        self.btn_clear_all_scripts = QPushButton("Снять все")
        self.btn_clear_all_scripts.clicked.connect(lambda: self._set_all_scripts_checked(False))
        scripts_head.addWidget(self.btn_select_all_scripts)
        scripts_head.addWidget(self.btn_clear_all_scripts)
        layout.addLayout(scripts_head)

        self.scripts_list = QListWidget()
        for path in scan.all_candidates:
            rel = os.path.relpath(path, scan.folder)
            item = QListWidgetItem(rel)
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            # Check all scripts by default (excluding stop scripts)
            is_bat = Path(path).suffix.lower() in (".bat", ".cmd")
            is_stop = any(k in Path(path).name.lower() for k in ("stop", "remove", "kill"))
            checked = (path == scan.suggested_entry) or (is_bat and not is_stop)
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self.scripts_list.addItem(item)
        layout.addWidget(self.scripts_list, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Добавить")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("AccentBtn")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _set_all_scripts_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.scripts_list.count()):
            item = self.scripts_list.item(i)
            if item is not None:
                item.setCheckState(state)

    def _on_entry_changed(self) -> None:
        entry = str(self.entry_combo.currentData() or "")
        if not entry:
            return
        ext = Path(entry).suffix.lower()
        if ext in (".bat", ".cmd"):
            detected = detect_process_names_from_bat(entry)
            if detected:
                self.proc_edit.setText(", ".join(detected))
        elif ext == ".exe":
            self.proc_edit.setText(Path(entry).name)

    def _accept(self) -> None:
        name = self.name_edit.text().strip()
        entry = str(self.entry_combo.currentData() or "")
        if not name or not entry:
            QMessageBox.warning(self, "Проверка", "Укажите название и основной файл.")
            return

        selected_scripts: list[str] = [entry]
        for i in range(self.scripts_list.count()):
            item = self.scripts_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                p = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if p and p not in selected_scripts:
                    selected_scripts.append(p)

        procs = [x.strip() for x in self.proc_edit.text().split(",") if x.strip()]
        self.result_tool = ToolItem(
            name=name,
            category=str(self.cat_combo.currentData() or "other"),
            entry_path=entry,
            arguments=self.args_edit.text().strip(),
            working_dir=str(Path(entry).parent),
            available_scripts=selected_scripts,
            process_names=procs,
            stop_mode=str(self.stop_mode_combo.currentData() or "taskkill_tree"),
            stop_script_path=self.scan.suggested_stop_script,
            run_as_admin=self.chk_admin.isChecked(),
            show_console=self.chk_console.isChecked(),
            auto_start_with_launcher=self.chk_autostart.isChecked(),
        )
        self.accept()


class EditToolDialog(QDialog):
    """Create or edit a single ToolItem (used for adding a single file or editing any card)."""

    def __init__(
        self,
        tool: ToolItem,
        is_new: bool = False,
        parent: QWidget | None = None,
        categories: list[CategoryItem] | None = None,
    ) -> None:
        super().__init__(parent)
        self._base_tool = tool
        self.result_tool: ToolItem | None = None
        self.setWindowTitle("Добавить инструмент" if is_new else f"Настройки: {tool.name}")
        self.resize(600, 590)
        self.setMinimumSize(520, 460)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        form = QFormLayout(content)
        form.setSpacing(10)

        self.name_edit = QLineEdit(tool.name)
        form.addRow("Название:", self.name_edit)

        self.cat_combo = QComboBox()
        cat_items = categories if categories else default_categories()
        for cat in cat_items:
            self.cat_combo.addItem(cat.name, cat.id)
        if self.cat_combo.findData(tool.category) >= 0:
            _combo_set_data(self.cat_combo, tool.category)
        elif tool.category == "network" and self.cat_combo.findData("dpi") >= 0:
            _combo_set_data(self.cat_combo, "dpi")
        elif tool.category:
            self.cat_combo.addItem(tool.category, tool.category)
            _combo_set_data(self.cat_combo, tool.category)
        form.addRow("Категория:", self.cat_combo)

        # Entry path
        self.entry_edit = QLineEdit(tool.entry_path)
        entry_btn = QPushButton("Обзор...")
        entry_btn.clicked.connect(self._browse_entry)
        entry_row = QHBoxLayout()
        entry_row.addWidget(self.entry_edit, 1)
        entry_row.addWidget(entry_btn)
        form.addRow("Основной файл:", entry_row)

        # Launch arguments
        self.args_edit = QLineEdit(tool.arguments)
        self.args_edit.setPlaceholderText("Необязательно, например: /c echo hello или --flag")
        form.addRow("Аргументы:", self.args_edit)

        # Working dir
        self.cwd_edit = QLineEdit(tool.working_dir)
        cwd_btn = QPushButton("Обзор...")
        cwd_btn.clicked.connect(self._browse_cwd)
        cwd_row = QHBoxLayout()
        cwd_row.addWidget(self.cwd_edit, 1)
        cwd_row.addWidget(cwd_btn)
        form.addRow("Рабочая папка:", cwd_row)

        # Icon path
        self.icon_edit = QLineEdit(tool.icon_path)
        self.icon_edit.setPlaceholderText("Пусто — автоизвлечение из .exe или монограмма")
        icon_btn = QPushButton("Обзор...")
        icon_btn.clicked.connect(self._browse_icon)
        icon_row = QHBoxLayout()
        icon_row.addWidget(self.icon_edit, 1)
        icon_row.addWidget(icon_btn)
        form.addRow("Иконка:", icon_row)

        # Process names
        self.proc_edit = QLineEdit(", ".join(tool.process_names))
        self.proc_edit.setPlaceholderText("winws.exe, Discord.exe")
        form.addRow("Процессы:", self.proc_edit)

        # Stop mode
        self.stop_combo = QComboBox()
        for mid, mlabel in STOP_MODE_CHOICES:
            self.stop_combo.addItem(mlabel, mid)
        _combo_set_data(self.stop_combo, tool.stop_mode)
        form.addRow("Режим остановки:", self.stop_combo)

        # Stop script
        self.stop_script_edit = QLineEdit(tool.stop_script_path)
        stop_btn = QPushButton("Обзор...")
        stop_btn.clicked.connect(self._browse_stop_script)
        stop_row = QHBoxLayout()
        stop_row.addWidget(self.stop_script_edit, 1)
        stop_row.addWidget(stop_btn)
        form.addRow("Скрипт остановки:", stop_row)

        # Flags
        self.chk_admin = QCheckBox("Запускать от администратора (UAC)")
        self.chk_admin.setChecked(tool.run_as_admin)
        form.addRow("", self.chk_admin)

        self.chk_console = QCheckBox("Показывать окно консоли (.bat/.cmd)")
        self.chk_console.setChecked(tool.show_console)
        form.addRow("", self.chk_console)

        self.chk_autostart = QCheckBox("Автозапуск вместе с лаунчером")
        self.chk_autostart.setChecked(tool.auto_start_with_launcher)
        form.addRow("", self.chk_autostart)

        self.gh_channel_combo: QComboBox | None = None
        self.gh_preserve_edit: QLineEdit | None = None
        self.chk_gh_auto: QCheckBox | None = None
        if tool.is_online_managed:
            src_title = "Каталог" if tool.source_type == "catalog" else "GitHub"
            ref_txt = tool.catalog_tool_id or tool.repo_url or "—"
            repo_lbl = QLabel(f"{ref_txt}  (установлена: {tool.installed_version or '—'})")
            repo_lbl.setWordWrap(True)
            repo_lbl.setObjectName("ToolMeta")
            form.addRow(f"{src_title}:", repo_lbl)

            self.gh_channel_combo = QComboBox()
            self.gh_channel_combo.addItem("Стабильные (stable)", "stable")
            self.gh_channel_combo.addItem("Включая pre-release", "prerelease")
            _combo_set_data(self.gh_channel_combo, tool.channel)
            form.addRow("Канал обновлений:", self.gh_channel_combo)

            self.gh_preserve_edit = QLineEdit(", ".join(tool.preserve_paths))
            self.gh_preserve_edit.setPlaceholderText("lists, config.ini, user.bat")
            form.addRow("Сохранять пути:", self.gh_preserve_edit)

            self.chk_gh_auto = QCheckBox("Автообновление")
            self.chk_gh_auto.setChecked(tool.auto_update)
            form.addRow("", self.chk_gh_auto)

        # Available scripts list
        scripts_wrap = QVBoxLayout()
        self.scripts_list = QListWidget()
        self.scripts_list.setMinimumHeight(90)
        for sp in tool.available_scripts:
            self.scripts_list.addItem(sp)
        scripts_wrap.addWidget(self.scripts_list)
        s_btns = QHBoxLayout()
        add_s_btn = QPushButton("+ Добавить скрипт")
        add_s_btn.clicked.connect(self._add_script)
        rem_s_btn = QPushButton("Удалить выбранный")
        rem_s_btn.clicked.connect(self._remove_script)
        s_btns.addWidget(add_s_btn)
        s_btns.addWidget(rem_s_btn)
        s_btns.addStretch(1)
        scripts_wrap.addLayout(s_btns)
        form.addRow("Доп. скрипты:", scripts_wrap)

        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("AccentBtn")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _browse_entry(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите файл",
            self.cwd_edit.text() or "",
            "Программы, ярлыки и скрипты (*.exe *.lnk *.url *.bat *.cmd);;Все файлы (*.*)",
            options=QFileDialog.Option.DontResolveSymlinks,
        )
        if not path:
            return
        p = Path(path)
        ext = p.suffix.lower()
        resolved_path = str(p)
        resolved_cwd = str(p.parent)

        if ext == ".lnk":
            lnk = parse_lnk_shortcut(p)
            args = lnk.get("arguments", "").strip()
            icon_loc = lnk.get("icon_location", "").strip().split(",")[0].strip().strip('"')
            target = QFileInfo(str(p)).symLinkTarget()
            if args:
                resolved_path = str(p)
                resolved_cwd = lnk.get("working_dir") or str(p.parent)
                if icon_loc and os.path.exists(icon_loc) and not self.icon_edit.text().strip():
                    self.icon_edit.setText(icon_loc)
                exe_refs = _extract_exe_paths_from_args(args)
                if not exe_refs and icon_loc and icon_loc.lower().endswith(".exe") and os.path.isfile(icon_loc):
                    exe_refs = [icon_loc]
                self.entry_edit.setText(resolved_path)
                if not self.cwd_edit.text().strip():
                    self.cwd_edit.setText(resolved_cwd)
                if not self.proc_edit.text().strip():
                    if exe_refs:
                        self.proc_edit.setText(", ".join(dict.fromkeys(Path(x).name for x in exe_refs)))
                    elif target and os.path.isfile(target) and Path(target).suffix.lower() == ".exe":
                        self.proc_edit.setText(Path(target).name)
                return
            if target and os.path.isfile(target):
                tp = Path(target)
                resolved_path = str(tp)
                resolved_cwd = lnk.get("working_dir") or str(tp.parent)
                ext = tp.suffix.lower()
                path = resolved_path
            if icon_loc and os.path.exists(icon_loc) and not self.icon_edit.text().strip():
                self.icon_edit.setText(icon_loc)
        elif ext == ".url":
            info = parse_url_shortcut(p)
            icon_file = info.get("iconfile", "")
            if icon_file and os.path.exists(icon_file) and not self.icon_edit.text().strip():
                self.icon_edit.setText(icon_file)

        self.entry_edit.setText(resolved_path)
        if not self.cwd_edit.text().strip():
            self.cwd_edit.setText(resolved_cwd)
        if not self.proc_edit.text().strip():
            if ext in (".bat", ".cmd"):
                detected = detect_process_names_from_bat(path)
                if detected:
                    self.proc_edit.setText(", ".join(detected))
            elif ext == ".exe":
                self.proc_edit.setText(Path(path).name)

    def _browse_cwd(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Выберите рабочую папку", self.cwd_edit.text() or "")
        if d:
            self.cwd_edit.setText(d)

    def _browse_icon(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите иконку", "", "Изображения (*.png *.ico *.jpg *.bmp *.svg);;Все файлы (*.*)"
        )
        if path:
            self.icon_edit.setText(path)

    def _browse_stop_script(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите скрипт остановки", self.cwd_edit.text() or "", "Скрипты и exe (*.bat *.cmd *.exe);;Все файлы (*.*)"
        )
        if path:
            self.stop_script_edit.setText(path)

    def _add_script(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Добавить скрипты",
            self.cwd_edit.text() or "",
            "Программы, ярлыки и скрипты (*.exe *.lnk *.url *.bat *.cmd);;Все файлы (*.*)",
        )
        existing = {self.scripts_list.item(i).text() for i in range(self.scripts_list.count())}
        for p in paths:
            if p not in existing:
                self.scripts_list.addItem(p)
                existing.add(p)

    def _remove_script(self) -> None:
        row = self.scripts_list.currentRow()
        if row >= 0:
            self.scripts_list.takeItem(row)

    def _accept(self) -> None:
        name = self.name_edit.text().strip()
        entry = self.entry_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Проверка", "Введите название инструмента.")
            return
        if not entry:
            QMessageBox.warning(self, "Проверка", "Укажите путь к основному файлу.")
            return
        cwd = self.cwd_edit.text().strip() or str(Path(entry).parent)
        scripts = [self.scripts_list.item(i).text() for i in range(self.scripts_list.count())]
        if entry not in scripts:
            scripts.insert(0, entry)
        procs = [x.strip() for x in self.proc_edit.text().split(",") if x.strip()]

        base = self._base_tool
        channel = str(self.gh_channel_combo.currentData() or base.channel) if self.gh_channel_combo else base.channel
        preserve = (
            [x.strip() for x in self.gh_preserve_edit.text().split(",") if x.strip()]
            if self.gh_preserve_edit is not None
            else list(base.preserve_paths)
        )
        auto_upd = self.chk_gh_auto.isChecked() if self.chk_gh_auto is not None else base.auto_update

        self.result_tool = ToolItem(
            id=base.id,
            name=name,
            category=str(self.cat_combo.currentData() or "other"),
            icon_path=self.icon_edit.text().strip(),
            entry_path=entry,
            arguments=self.args_edit.text().strip(),
            working_dir=cwd,
            available_scripts=scripts,
            process_names=procs,
            stop_mode=str(self.stop_combo.currentData() or "taskkill_tree"),
            stop_script_path=self.stop_script_edit.text().strip(),
            run_as_admin=self.chk_admin.isChecked(),
            show_console=self.chk_console.isChecked(),
            auto_start_with_launcher=self.chk_autostart.isChecked(),
            source_type=base.source_type,
            repo_url=base.repo_url,
            channel=channel,
            installed_version=base.installed_version,
            latest_available_version=base.latest_available_version,
            asset_name=base.asset_name,
            auto_update=auto_upd,
            preserve_paths=preserve,
            etag=base.etag,
            last_checked_at=base.last_checked_at,
            install_root=base.install_root,
        )
        self.accept()


class ManageScriptsDialog(QDialog):
    """Dialog to add, remove, or toggle scripts/configs attached to a ToolItem."""

    def __init__(self, tool: ToolItem, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tool = tool
        self.result_scripts: list[str] | None = None
        self.setWindowTitle(f"Скрипты: {tool.name}")
        self.resize(600, 460)
        self.setMinimumSize(500, 360)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        base_dir = ""
        if tool.working_dir and os.path.isdir(tool.working_dir):
            base_dir = tool.working_dir
        elif tool.entry_path and os.path.isdir(str(Path(tool.entry_path).parent)):
            base_dir = str(Path(tool.entry_path).parent)
        self._base_dir = base_dir

        head = QHBoxLayout()
        lbl = QLabel("Отметьте скрипты для быстрого переключения в развёртке:")
        lbl.setObjectName("ToolMeta")
        head.addWidget(lbl, 1)
        self.btn_select_all = QPushButton("Выбрать все")
        self.btn_select_all.clicked.connect(lambda: self._set_all_checked(True))
        self.btn_clear_all = QPushButton("Снять все")
        self.btn_clear_all.clicked.connect(lambda: self._set_all_checked(False))
        head.addWidget(self.btn_select_all)
        head.addWidget(self.btn_clear_all)
        layout.addLayout(head)

        self.scripts_list = QListWidget()
        layout.addWidget(self.scripts_list, 1)

        # Merge existing available_scripts with scanned folder candidates (deduplicated)
        selected_keys = {os.path.normcase(os.path.normpath(p)) for p in tool.available_scripts if p}
        if tool.entry_path:
            selected_keys.add(os.path.normcase(os.path.normpath(tool.entry_path)))

        ordered_paths: list[str] = []
        seen_keys: set[str] = set()

        def _add_candidate(path: str, checked: bool) -> None:
            if not path:
                return
            key = os.path.normcase(os.path.normpath(path))
            if key in seen_keys:
                return
            seen_keys.add(key)
            ordered_paths.append(path)
            display = path
            if base_dir:
                try:
                    rel = os.path.relpath(path, base_dir)
                    if not rel.startswith(".."):
                        display = rel
                except ValueError:
                    pass
            item = QListWidgetItem(display)
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
            self.scripts_list.addItem(item)

        if tool.entry_path:
            _add_candidate(tool.entry_path, True)
        for p in tool.available_scripts:
            _add_candidate(p, True)
        if base_dir:
            try:
                scan = scan_folder(base_dir)
                for p in scan.all_candidates:
                    key = os.path.normcase(os.path.normpath(p))
                    _add_candidate(p, key in selected_keys)
            except Exception:
                pass

        ctrl_row = QHBoxLayout()
        add_btn = QPushButton("+ Добавить файл...")
        add_btn.clicked.connect(self._add_files)
        rem_btn = QPushButton("Удалить из списка")
        rem_btn.clicked.connect(self._remove_selected)
        ctrl_row.addWidget(add_btn)
        ctrl_row.addWidget(rem_btn)
        ctrl_row.addStretch(1)
        layout.addLayout(ctrl_row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("AccentBtn")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _set_all_checked(self, checked: bool) -> None:
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for i in range(self.scripts_list.count()):
            item = self.scripts_list.item(i)
            if item is not None:
                item.setCheckState(state)

    def _add_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Добавить скрипты / конфиги",
            self._base_dir or "",
            "Программы, ярлыки и скрипты (*.exe *.lnk *.url *.bat *.cmd);;Все файлы (*.*)",
        )
        existing_keys = {
            os.path.normcase(os.path.normpath(str(self.scripts_list.item(i).data(Qt.ItemDataRole.UserRole) or "")))
            for i in range(self.scripts_list.count())
        }
        for p in paths:
            key = os.path.normcase(os.path.normpath(p))
            if key in existing_keys:
                continue
            existing_keys.add(key)
            display = p
            if self._base_dir:
                try:
                    rel = os.path.relpath(p, self._base_dir)
                    if not rel.startswith(".."):
                        display = rel
                except ValueError:
                    pass
            item = QListWidgetItem(display)
            item.setData(Qt.ItemDataRole.UserRole, p)
            item.setToolTip(p)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.scripts_list.addItem(item)

    def _remove_selected(self) -> None:
        row = self.scripts_list.currentRow()
        if row >= 0:
            self.scripts_list.takeItem(row)

    def _accept(self) -> None:
        selected: list[str] = []
        if self._tool.entry_path:
            selected.append(self._tool.entry_path)
        for i in range(self.scripts_list.count()):
            item = self.scripts_list.item(i)
            if item is not None and item.checkState() == Qt.CheckState.Checked:
                p = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if p and p not in selected:
                    selected.append(p)
        self.result_scripts = selected
        self.accept()


class ToolLogDialog(QDialog):
    def __init__(self, tool: ToolItem, lines: list[str], on_launch_console, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Логи: {tool.name}")
        self.resize(680, 440)

        layout = QVBoxLayout(self)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setStyleSheet('font-family: "Consolas", "Cascadia Mono", monospace; font-size: 12px;')
        self.text.setPlainText("\n".join(lines) if lines else "Логов пока нет.")
        layout.addWidget(self.text, 1)

        btn_row = QHBoxLayout()
        con_btn = QPushButton("Запустить с видимой консолью")
        con_btn.clicked.connect(lambda: (on_launch_console(tool.id), self.accept()))
        btn_row.addWidget(con_btn)
        btn_row.addStretch(1)
        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)


class ToolProcessesDialog(QDialog):
    """Live viewer for processes associated with a ToolItem."""

    def __init__(
        self,
        tool: ToolItem,
        process_manager: ProcessManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tool = tool
        self._pm = process_manager
        self.setWindowTitle(f"Процессы: {tool.name}")
        self.resize(820, 460)
        self.setMinimumSize(640, 360)
        self._did_initial_fit = False

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        if tool.process_names:
            names_text = f"Подписанные процессы: {', '.join(tool.process_names)}"
        else:
            names_text = "Подписанные процессы: не указаны (отслеживаются только запущенные лаунчером)"
        names_label = QLabel(names_text)
        names_label.setWordWrap(True)
        layout.addWidget(names_label)

        self.summary_label = QLabel("Активных процессов сейчас нет.")
        self.summary_label.setObjectName("ToolMeta")
        layout.addWidget(self.summary_label)

        self.table = QTableWidget(0, 5, self)
        self.table.setHorizontalHeaderLabels(["Процесс", "PID", "Память", "Источник", "Путь"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setWordWrap(False)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        for col in range(4):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 160)
        self.table.setColumnWidth(1, 80)
        self.table.setColumnWidth(2, 100)
        self.table.setColumnWidth(3, 145)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        refresh_btn = QPushButton("Обновить")
        refresh_btn.clicked.connect(self.refresh)
        btn_row.addWidget(refresh_btn)

        self.kill_btn = QPushButton("Завершить процесс")
        self.kill_btn.setObjectName("DangerBtn")
        self.kill_btn.setEnabled(False)
        self.kill_btn.clicked.connect(self._kill_selected)
        btn_row.addWidget(self.kill_btn)

        btn_row.addStretch(1)
        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()

        self.refresh()

    def _selected_pid(self) -> int | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        pid_item = self.table.item(row, 1)
        if pid_item is None:
            return None
        data = pid_item.data(Qt.ItemDataRole.UserRole)
        if isinstance(data, int):
            return data
        try:
            return int(pid_item.text())
        except ValueError:
            return None

    def _update_buttons(self) -> None:
        self.kill_btn.setEnabled(self._selected_pid() is not None)

    def refresh(self) -> None:
        prev_pid = self._selected_pid()
        procs = self._pm.get_tool_processes(self._tool)

        self.table.setRowCount(len(procs))
        restore_row = -1
        for row, info in enumerate(procs):
            pid = int(info["pid"])
            name = str(info["name"])
            mem_mb = float(info["memory_mb"])
            source = str(info["source"])
            exe = str(info["exe"])

            name_item = QTableWidgetItem(name)
            name_item.setToolTip(name)
            pid_item = QTableWidgetItem(str(pid))
            pid_item.setData(Qt.ItemDataRole.UserRole, pid)
            pid_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            pid_item.setToolTip(str(pid))
            mem_text = f"{mem_mb:.1f} МБ"
            mem_item = QTableWidgetItem(mem_text)
            mem_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            mem_item.setToolTip(mem_text)
            src_item = QTableWidgetItem(source)
            src_item.setToolTip(source)
            exe_item = QTableWidgetItem(exe)
            if exe:
                exe_item.setToolTip(exe)

            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, pid_item)
            self.table.setItem(row, 2, mem_item)
            self.table.setItem(row, 3, src_item)
            self.table.setItem(row, 4, exe_item)

            if prev_pid is not None and pid == prev_pid:
                restore_row = row

        self._fit_columns()
        self._did_initial_fit = True

        if restore_row >= 0:
            self.table.selectRow(restore_row)
        self._update_buttons()

        if procs:
            self.summary_label.setText(f"Активно процессов: {len(procs)}")
        else:
            self.summary_label.setText("Активных процессов сейчас нет.")

    def _fit_columns(self) -> None:
        min_widths = (160, 80, 100, 145)
        fm = QFontMetrics(self.table.font())
        h_fm = QFontMetrics(self.table.horizontalHeader().font())
        for col, min_w in enumerate(min_widths):
            hdr_item = self.table.horizontalHeaderItem(col)
            hdr_text = hdr_item.text() if hdr_item is not None else ""
            needed = max(min_w, h_fm.horizontalAdvance(hdr_text) + 32)
            for row in range(self.table.rowCount()):
                item = self.table.item(row, col)
                if item is not None:
                    needed = max(needed, fm.horizontalAdvance(item.text()) + 32)
            if not self._did_initial_fit or needed > self.table.columnWidth(col):
                self.table.setColumnWidth(col, needed)

    def _kill_selected(self) -> None:
        pid = self._selected_pid()
        if pid is None:
            return
        ok, err = self._pm.kill_pid(pid, tree=False)
        if not ok:
            QMessageBox.warning(
                self,
                "Завершение процесса",
                f"Не удалось завершить процесс PID {pid}:\n{err}",
            )
        self.refresh()

    def done(self, result: int) -> None:
        self._timer.stop()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)


class ProfileEditDialog(QDialog):
    def __init__(self, profile: ProfileItem, tools: list[ToolItem], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._base = profile
        self._tools = tools
        self._tools_map = {t.id: t for t in tools}
        self._actions: list[ProfileAction] = [
            ProfileAction(a.tool_id, a.action, a.delay_ms) for a in profile.actions
        ]
        self.result_profile: ProfileItem | None = None

        self.setWindowTitle("Редактирование профиля")
        self.resize(580, 460)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(profile.name)
        form.addRow("Название профиля:", self.name_edit)
        layout.addLayout(form)

        lbl = QLabel("Шаги выполнения (выполняются по порядку):")
        lbl.setObjectName("ToolMeta")
        layout.addWidget(lbl)

        self.list_widget = QListWidget()
        layout.addWidget(self.list_widget, 1)

        # Add step controls
        add_box = QHBoxLayout()
        self.tool_combo = QComboBox()
        for t in tools:
            self.tool_combo.addItem(t.name, t.id)
        self.action_combo = QComboBox()
        self.action_combo.addItem("Запустить", "start")
        self.action_combo.addItem("Остановить", "stop")
        self.delay_spin = QSpinBox()
        self.delay_spin.setRange(0, 60000)
        self.delay_spin.setSingleStep(500)
        self.delay_spin.setSuffix(" мс")
        self.delay_spin.setToolTip("Задержка перед этим шагом")
        add_btn = QPushButton("+ Шаг")
        add_btn.clicked.connect(self._add_step)
        add_box.addWidget(self.tool_combo, 2)
        add_box.addWidget(self.action_combo, 1)
        add_box.addWidget(self.delay_spin)
        add_box.addWidget(add_btn)
        layout.addLayout(add_box)

        # Reorder/delete
        ctrl_row = QHBoxLayout()
        up_btn = QPushButton("↑ Вверх")
        up_btn.clicked.connect(lambda: self._move_step(-1))
        down_btn = QPushButton("↓ Вниз")
        down_btn.clicked.connect(lambda: self._move_step(1))
        del_btn = QPushButton("Удалить шаг")
        del_btn.setObjectName("DangerBtn")
        del_btn.clicked.connect(self._del_step)
        ctrl_row.addWidget(up_btn)
        ctrl_row.addWidget(down_btn)
        ctrl_row.addWidget(del_btn)
        ctrl_row.addStretch(1)
        layout.addLayout(ctrl_row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("AccentBtn")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._refresh_list()

    def _refresh_list(self) -> None:
        self.list_widget.clear()
        for idx, a in enumerate(self._actions, start=1):
            t = self._tools_map.get(a.tool_id)
            tname = t.name if t else f"[удалён: {a.tool_id}]"
            act_txt = "Запустить" if a.action == "start" else "Остановить"
            delay_txt = f" (пауза {a.delay_ms} мс перед шагом)" if a.delay_ms > 0 else ""
            self.list_widget.addItem(f"{idx}. {act_txt}: {tname}{delay_txt}")

    def _add_step(self) -> None:
        tid = str(self.tool_combo.currentData() or "")
        if not tid:
            return
        act = str(self.action_combo.currentData() or "start")
        delay = int(self.delay_spin.value())
        self._actions.append(ProfileAction(tool_id=tid, action=act, delay_ms=delay))
        self._refresh_list()

    def _move_step(self, delta: int) -> None:
        row = self.list_widget.currentRow()
        if row < 0:
            return
        target = row + delta
        if 0 <= target < len(self._actions):
            self._actions[row], self._actions[target] = self._actions[target], self._actions[row]
            self._refresh_list()
            self.list_widget.setCurrentRow(target)

    def _del_step(self) -> None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._actions):
            self._actions.pop(row)
            self._refresh_list()

    def _accept(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Проверка", "Введите название профиля.")
            return
        self.result_profile = ProfileItem(
            id=self._base.id,
            name=name,
            actions=self._actions,
        )
        self.accept()


class CategoryEditDialog(QDialog):
    """Dialog to create or rename/edit a single sidebar category."""

    def __init__(self, category: CategoryItem | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._base = category
        self.result_category: CategoryItem | None = None
        self.setWindowTitle("Добавить категорию" if category is None else f"Редактировать: {category.name}")
        self.setFixedWidth(420)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        form = QFormLayout()
        form.setSpacing(8)

        self.name_edit = QLineEdit(category.name if category else "")
        self.name_edit.setPlaceholderText("Например: Работа, Разработка, VPN")
        form.addRow("Название:", self.name_edit)

        self.subtitle_edit = QLineEdit(category.subtitle if category else "")
        self.subtitle_edit.setPlaceholderText("Краткое описание раздела (необязательно)")
        form.addRow("Описание:", self.subtitle_edit)

        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("AccentBtn")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.name_edit.setFocus()

    def _accept(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Проверка", "Введите название категории.")
            return
        subtitle = self.subtitle_edit.text().strip()
        self.result_category = CategoryItem(
            id=self._base.id if self._base else new_id("cat"),
            name=name,
            subtitle=subtitle,
        )
        self.accept()


class ManageCategoriesDialog(QDialog):
    """Dialog to add, edit, reorder, and delete sidebar categories."""

    def __init__(
        self,
        categories: list[CategoryItem],
        tool_counts: dict[str, int] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._categories: list[CategoryItem] = [
            CategoryItem(c.id, c.name, c.subtitle) for c in categories
        ]
        self._tool_counts = tool_counts or {}
        self.result_categories: list[CategoryItem] | None = None

        self.setWindowTitle("Управление категориями")
        self.resize(520, 440)
        self.setMinimumSize(440, 360)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        hint = QLabel("Настройте пункты левого меню. Двойной клик по пункту открывает редактирование.")
        hint.setObjectName("ToolMeta")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.list_widget = QListWidget()
        self.list_widget.itemDoubleClicked.connect(lambda _item: self._edit_selected())
        layout.addWidget(self.list_widget, 1)

        ctrl_row = QHBoxLayout()
        add_btn = QPushButton("+ Добавить")
        add_btn.clicked.connect(self._add_category)
        edit_btn = QPushButton("Изменить")
        edit_btn.clicked.connect(self._edit_selected)
        up_btn = QPushButton("↑ Вверх")
        up_btn.clicked.connect(lambda: self._move_selected(-1))
        down_btn = QPushButton("↓ Вниз")
        down_btn.clicked.connect(lambda: self._move_selected(1))
        del_btn = QPushButton("Удалить")
        del_btn.setObjectName("DangerBtn")
        del_btn.clicked.connect(self._delete_selected)

        for b in (add_btn, edit_btn, up_btn, down_btn, del_btn):
            ctrl_row.addWidget(b)
        layout.addLayout(ctrl_row)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("AccentBtn")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._refresh_list()

    def _refresh_list(self, select_row: int | None = None) -> None:
        self.list_widget.clear()
        for cat in self._categories:
            count = self._tool_counts.get(cat.id, 0)
            label = f"{cat.name} ({count})" if count > 0 else cat.name
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, cat.id)
            if cat.subtitle:
                item.setToolTip(cat.subtitle)
            self.list_widget.addItem(item)
        if select_row is not None and 0 <= select_row < self.list_widget.count():
            self.list_widget.setCurrentRow(select_row)

    def _add_category(self) -> None:
        dlg = CategoryEditDialog(None, self)
        if dlg.exec() and dlg.result_category:
            self._categories.append(dlg.result_category)
            self._refresh_list(select_row=len(self._categories) - 1)

    def _edit_selected(self) -> None:
        row = self.list_widget.currentRow()
        if not (0 <= row < len(self._categories)):
            return
        dlg = CategoryEditDialog(self._categories[row], self)
        if dlg.exec() and dlg.result_category:
            self._categories[row] = dlg.result_category
            self._refresh_list(select_row=row)

    def _move_selected(self, delta: int) -> None:
        row = self.list_widget.currentRow()
        if row < 0:
            return
        target = row + delta
        if 0 <= target < len(self._categories):
            self._categories[row], self._categories[target] = (
                self._categories[target],
                self._categories[row],
            )
            self._refresh_list(select_row=target)

    def _delete_selected(self) -> None:
        row = self.list_widget.currentRow()
        if not (0 <= row < len(self._categories)):
            return
        if len(self._categories) <= 1:
            QMessageBox.warning(self, "Удаление", "Должна остаться хотя бы одна категория.")
            return
        self._categories.pop(row)
        self._refresh_list(select_row=min(row, len(self._categories) - 1))

    def _accept(self) -> None:
        self.result_categories = list(self._categories)
        self.accept()


class CloseChoiceDialog(QDialog):
    """Dialog shown when user clicks the window close (✕) button."""

    def __init__(self, tray_available: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.choice: str = "cancel"
        self.setWindowTitle("Закрытие лаунчера")
        self.setFixedWidth(440)
        self.setModal(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(10)

        title = QLabel("Закрытие лаунчера")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        desc = QLabel("Выберите действие при закрытии окна:")
        desc.setObjectName("PageSubtitle")
        desc.setWordWrap(True)
        layout.addWidget(desc)

        layout.addSpacing(4)

        btn_quit_only = QPushButton("Завершить только лаунчер\n(оставить процессы и приложения)")
        btn_quit_only.setObjectName("AccentBtn")
        btn_quit_only.setMinimumHeight(48)
        btn_quit_only.clicked.connect(lambda: self._choose("quit_only"))
        layout.addWidget(btn_quit_only)

        btn_stop_all = QPushButton("Полностью завершить лаунчер\nи все запущенные процессы")
        btn_stop_all.setObjectName("DangerBtn")
        btn_stop_all.setMinimumHeight(48)
        btn_stop_all.clicked.connect(lambda: self._choose("stop_all_and_quit"))
        layout.addWidget(btn_stop_all)

        if tray_available:
            btn_tray = QPushButton("Свернуть в системный трей")
            btn_tray.setMinimumHeight(38)
            btn_tray.clicked.connect(lambda: self._choose("tray"))
            layout.addWidget(btn_tray)

        btn_cancel = QPushButton("Отмена")
        btn_cancel.setMinimumHeight(36)
        btn_cancel.clicked.connect(self.reject)
        layout.addWidget(btn_cancel)

    def _choose(self, choice: str) -> None:
        self.choice = choice
        self.accept()


_ARG_EXE_RE = re.compile(r'"([^"]+?\.exe)"|([A-Za-z]:\\[^\s"]+?\.exe)', re.IGNORECASE)


def _extract_exe_paths_from_args(args: str) -> list[str]:
    """Extract existing .exe file paths referenced in shortcut arguments."""
    out: list[str] = []
    seen: set[str] = set()
    for q_match, u_match in _ARG_EXE_RE.findall(args):
        cand = (q_match or u_match).strip()
        low = cand.lower()
        if cand and low not in seen and os.path.isfile(cand):
            seen.add(low)
            out.append(cand)
    return out


def make_tool_from_single_file(file_path: str) -> ToolItem:
    p = Path(file_path)
    ext = p.suffix.lower()
    name = p.stem
    entry_path = str(p)
    working_dir = str(p.parent)
    icon_path = ""
    procs: list[str] = []
    scripts: list[str] = []
    cat_hint = str(p)

    if ext == ".lnk":
        lnk = parse_lnk_shortcut(p)
        args = lnk.get("arguments", "").strip()
        icon_loc = lnk.get("icon_location", "").strip().split(",")[0].strip().strip('"')
        target = QFileInfo(str(p)).symLinkTarget()
        if args:
            # Keep .lnk as entry so wrapper arguments are preserved on launch
            entry_path = str(p)
            working_dir = lnk.get("working_dir") or str(p.parent)
            if icon_loc and os.path.exists(icon_loc):
                icon_path = icon_loc
            exe_refs = _extract_exe_paths_from_args(args)
            if not exe_refs and icon_loc and icon_loc.lower().endswith(".exe") and os.path.isfile(icon_loc):
                exe_refs = [icon_loc]
            if exe_refs:
                procs = list(dict.fromkeys(Path(x).name for x in exe_refs))
                scripts = [entry_path, *[x for x in exe_refs if x != entry_path]]
            elif target and os.path.isfile(target) and Path(target).suffix.lower() == ".exe":
                procs = [Path(target).name]
            cat_hint = " ".join(part for part in (str(p), target, args, icon_loc) if part)
        elif target and os.path.isfile(target):
            tp = Path(target)
            entry_path = str(tp)
            working_dir = lnk.get("working_dir") or str(tp.parent)
            if icon_loc and os.path.exists(icon_loc):
                icon_path = icon_loc
            cat_hint = f"{p} {tp}"
            t_ext = tp.suffix.lower()
            if t_ext in (".bat", ".cmd"):
                procs = detect_process_names_from_bat(tp)
            elif t_ext == ".exe":
                procs = [tp.name]
    elif ext == ".url":
        info = parse_url_shortcut(p)
        url_val = info.get("url", "")
        if url_val:
            cat_hint = f"{p} {url_val}"
        icon_file = info.get("iconfile", "")
        if icon_file and os.path.exists(icon_file):
            icon_path = icon_file
    elif ext in (".bat", ".cmd"):
        procs = detect_process_names_from_bat(p)
    elif ext == ".exe":
        procs = [p.name]

    if not scripts:
        scripts = [entry_path]

    cat = suggest_category(name, cat_hint, procs)
    return ToolItem(
        name=name,
        category=cat,
        entry_path=entry_path,
        working_dir=working_dir,
        available_scripts=scripts,
        process_names=procs,
        icon_path=icon_path,
        stop_mode="taskkill_tree",
        run_as_admin=(cat == "dpi"),
        show_console=False,
        auto_start_with_launcher=False,
    )


class PickInstalledAppDialog(QDialog):
    """Browse and pick apps from Desktop (user + public) and Start Menu shortcuts."""

    def __init__(self, parent: QWidget | None = None, apps: list[DiscoveredApp] | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Выбор приложения")
        self.resize(560, 520)
        self.selected_paths: list[str] = []
        self._apps: list[DiscoveredApp] = apps if apps is not None else discover_installed_shortcuts()
        self._icon_provider = QFileIconProvider()

        root = QVBoxLayout(self)
        root.setSpacing(10)

        header = QLabel("Найденные приложения (Рабочий стол и меню Пуск)")
        header.setObjectName("SectionTitle")
        root.addWidget(header)

        hint = QLabel("Отметьте одно или несколько приложений (или сделайте двойной клик).")
        hint.setObjectName("ToolMeta")
        root.addWidget(hint)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Поиск приложения (например: INCY, Rust, Telegram)...")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self._apply_filter)
        root.addWidget(self.search_edit)

        self.list_widget = QListWidget()
        self.list_widget.setIconSize(QSize(24, 24))
        self.list_widget.itemDoubleClicked.connect(self._on_item_double_clicked)
        root.addWidget(self.list_widget, 1)

        for app in self._apps:
            item = QListWidgetItem(f"{app.name}  —  {app.source}")
            item.setData(Qt.ItemDataRole.UserRole, app.shortcut_path)
            item.setData(Qt.ItemDataRole.UserRole + 1, app.name.lower())
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setToolTip(app.shortcut_path)
            icon = self._load_shortcut_icon(app.shortcut_path)
            if not icon.isNull():
                item.setIcon(icon)
            self.list_widget.addItem(item)

        self.count_label = QLabel(f"Найдено: {len(self._apps)}")
        self.count_label.setObjectName("ToolMeta")
        root.addWidget(self.count_label)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Добавить")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _load_shortcut_icon(self, shortcut_path: str) -> QIcon:
        p = Path(shortcut_path)
        if p.suffix.lower() == ".url":
            icon_file = parse_url_shortcut(p).get("iconfile", "")
            if icon_file and os.path.exists(icon_file):
                ic = QIcon(icon_file)
                if not ic.isNull():
                    return ic
        return self._icon_provider.icon(QFileInfo(shortcut_path))

    def _apply_filter(self, text: str) -> None:
        q = text.strip().lower()
        visible = 0
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            name_low = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
            path_low = str(item.data(Qt.ItemDataRole.UserRole) or "").lower()
            match = (not q) or (q in name_low) or (q in path_low)
            item.setHidden(not match)
            if match:
                visible += 1
        self.count_label.setText(f"Показано: {visible} из {len(self._apps)}")

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        path = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if path:
            self.selected_paths = [path]
            self.accept()

    def _accept(self) -> None:
        checked: list[str] = []
        for i in range(self.list_widget.count()):
            item = self.list_widget.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                path = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if path:
                    checked.append(path)
        if not checked:
            cur = self.list_widget.currentItem()
            if cur is not None and not cur.isHidden():
                path = str(cur.data(Qt.ItemDataRole.UserRole) or "")
                if path:
                    checked.append(path)
        if not checked:
            QMessageBox.information(self, "Выбор приложения", "Выберите хотя бы одно приложение.")
            return
        self.selected_paths = checked
        self.accept()


def scan_folder_helper(folder_path: str) -> ScanResult:
    return scan_folder(folder_path)
