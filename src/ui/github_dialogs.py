"""Dialogs for installing and switching versions of GitHub-hosted tools."""

from __future__ import annotations

import threading
import webbrowser
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.github_client import (
    GitHubApiError,
    GitHubAsset,
    GitHubClient,
    GitHubRelease,
    normalize_repo_url,
    parse_github_repo_url,
    pick_best_windows_asset,
)
from src.github_updater import get_tool_managed_dir, install_github_release, update_github_tool
from src.models import ToolItem, new_id


def _fmt_size(size: int) -> str:
    if size <= 0:
        return "source zip"
    mb = size / (1024 * 1024)
    if mb >= 1.0:
        return f"{mb:.1f} МБ"
    return f"{max(1, size // 1024)} КБ"


class GitHubInstallDialog(QDialog):
    """Install a new tool from a GitHub repository URL."""

    releases_loaded = pyqtSignal(object, str, str)  # releases, etag, error
    install_progress = pyqtSignal(int, int, str)
    install_finished = pyqtSignal(str, str, str)      # install_dir, sha256, error

    def __init__(self, github_token: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._client = GitHubClient(token=github_token)
        self._tool_id = new_id("tool")
        self._releases: list[GitHubRelease] = []
        self._etag = ""
        self._repo_url = ""
        self._cancel_event = threading.Event()
        self.install_dir: str = ""
        self.github_meta: dict[str, Any] = {}

        self.setWindowTitle("Установка из GitHub")
        self.resize(620, 470)
        self.setMinimumSize(520, 390)

        self.releases_loaded.connect(self._on_releases_loaded)
        self.install_progress.connect(self._on_progress)
        self.install_finished.connect(self._on_install_finished)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        hint = QLabel("Вставьте ссылку на репозиторий GitHub (например, https://github.com/Flowseal/zapret-discord-youtube):")
        hint.setObjectName("ToolMeta")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        url_row = QHBoxLayout()
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://github.com/owner/repo")
        self.fetch_btn = QPushButton("Загрузить версии")
        self.fetch_btn.setObjectName("AccentBtn")
        self.fetch_btn.clicked.connect(self._fetch_releases)
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(self.fetch_btn)
        layout.addLayout(url_row)

        form = QFormLayout()
        form.setSpacing(8)

        self.channel_combo = QComboBox()
        self.channel_combo.addItem("Только стабильные (stable)", "stable")
        self.channel_combo.addItem("Включая pre-release", "prerelease")
        self.channel_combo.currentIndexChanged.connect(self._populate_releases_combo)
        form.addRow("Канал релизов:", self.channel_combo)

        self.release_combo = QComboBox()
        self.release_combo.currentIndexChanged.connect(self._populate_assets_combo)
        form.addRow("Версия / тег:", self.release_combo)

        self.asset_combo = QComboBox()
        form.addRow("Файл (ассет):", self.asset_combo)

        self.preserve_edit = QLineEdit("lists, config.ini, user.bat")
        self.preserve_edit.setPlaceholderText("Относительные пути через запятую (не затираются при обновлении)")
        form.addRow("Сохранять пути:", self.preserve_edit)

        self.chk_auto_update = QCheckBox("Включить фоновое автообновление")
        form.addRow("", self.chk_auto_update)
        layout.addLayout(form)

        self.open_page_btn = QPushButton("Открыть страницу релиза в браузере")
        self.open_page_btn.hide()
        self.open_page_btn.clicked.connect(self._open_release_page)
        layout.addWidget(self.open_page_btn)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.status_label = QLabel("Ожидание ссылки...")
        self.status_label.setObjectName("ToolMeta")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.status_label)

        buttons = QDialogButtonBox()
        self.install_btn = QPushButton("Скачать и установить")
        self.install_btn.setObjectName("AccentBtn")
        self.install_btn.setEnabled(False)
        self.install_btn.clicked.connect(self._start_install)
        cancel_btn = QPushButton("Отмена")
        cancel_btn.clicked.connect(self._on_cancel)
        buttons.addButton(self.install_btn, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(cancel_btn, QDialogButtonBox.ButtonRole.RejectRole)
        layout.addWidget(buttons)

    def _fetch_releases(self) -> None:
        raw_url = self.url_edit.text().strip()
        try:
            owner, repo = parse_github_repo_url(raw_url)
            self._repo_url = normalize_repo_url(raw_url)
        except ValueError as exc:
            QMessageBox.warning(self, "Проверка ссылки", str(exc))
            return

        self.fetch_btn.setEnabled(False)
        self.install_btn.setEnabled(False)
        self.status_label.setText(f"Запрос релизов для {owner}/{repo}...")

        def _worker() -> None:
            try:
                rels, etag, _not_mod = self._client.fetch_releases(owner, repo)
                self.releases_loaded.emit(rels or [], etag, "")
            except Exception as exc:
                self.releases_loaded.emit([], "", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_releases_loaded(self, releases: object, etag: str, err: str) -> None:
        self.fetch_btn.setEnabled(True)
        if err:
            self.status_label.setText(f"Ошибка: {err}")
            QMessageBox.warning(self, "GitHub API", err)
            return
        self._releases = list(releases) if isinstance(releases, list) else []
        self._etag = etag
        if not self._releases:
            self.status_label.setText("Релизы, теги и ветки не найдены.")
            self.open_page_btn.setVisible(bool(self._repo_url))
            return
        self._populate_releases_combo()
        self.status_label.setText(f"Найдено версий: {len(self._releases)}. Выберите версию и нажмите «Скачать и установить».")

    def _populate_releases_combo(self) -> None:
        ch = str(self.channel_combo.currentData() or "stable")
        eligible = [r for r in self._releases if ch == "prerelease" or not r.prerelease]
        if not eligible:
            eligible = list(self._releases)
        self.release_combo.blockSignals(True)
        self.release_combo.clear()
        for rel in eligible:
            self.release_combo.addItem(rel.display_label, rel)
        self.release_combo.blockSignals(False)
        self._populate_assets_combo()

    def _populate_assets_combo(self) -> None:
        rel: GitHubRelease | None = self.release_combo.currentData()
        self.asset_combo.clear()
        if rel is None:
            self.install_btn.setEnabled(False)
            self.open_page_btn.hide()
            return

        best = pick_best_windows_asset(rel)
        items: list[GitHubAsset] = list(rel.assets)
        if not items and best is not None:
            items = [best]
        for a in items:
            self.asset_combo.addItem(f"{a.name} ({_fmt_size(a.size)})", a)
        if best is not None:
            idx = self.asset_combo.findData(best)
            if idx >= 0:
                self.asset_combo.setCurrentIndex(idx)

        no_binary = not rel.assets
        self.open_page_btn.setVisible(no_binary or rel.is_tag_fallback)
        self.install_btn.setEnabled(self.asset_combo.count() > 0)
        if no_binary and best is not None:
            self.status_label.setText("Бинарные ассеты не найдены — доступен исходный архив (.zip) или открытие страницы в браузере.")

    def _open_release_page(self) -> None:
        rel: GitHubRelease | None = self.release_combo.currentData()
        url = (rel.html_url if rel and rel.html_url else self._repo_url)
        if url:
            webbrowser.open(url)

    def _start_install(self) -> None:
        rel: GitHubRelease | None = self.release_combo.currentData()
        asset: GitHubAsset | None = self.asset_combo.currentData()
        if not rel or not asset:
            return
        self._cancel_event.clear()
        self.install_btn.setEnabled(False)
        self.fetch_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self.status_label.setText(f"Скачивание {asset.name}...")

        def _worker() -> None:
            try:
                cur_dir, _sha = install_github_release(
                    self._tool_id,
                    rel,
                    asset,
                    self._client,
                    progress_cb=lambda d, t, m: self.install_progress.emit(d, t, m),
                    cancel_event=self._cancel_event,
                )
                self.install_finished.emit(str(cur_dir), _sha, "")
            except Exception as exc:
                self.install_finished.emit("", "", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_progress(self, done: int, total: int, msg: str) -> None:
        if total > 0:
            pct = int(min(100, (done / total) * 100))
            self.progress_bar.setValue(pct)
            self.status_label.setText(f"{msg} {pct}%")
        else:
            self.status_label.setText(f"{msg} ({_fmt_size(done)})")

    def _on_install_finished(self, install_dir: str, _sha: str, err: str) -> None:
        self.fetch_btn.setEnabled(True)
        if err:
            self.install_btn.setEnabled(True)
            self.status_label.setText(f"Ошибка: {err}")
            QMessageBox.warning(self, "Установка из GitHub", err)
            return
        rel: GitHubRelease = self.release_combo.currentData()
        asset: GitHubAsset = self.asset_combo.currentData()
        preserve = [x.strip() for x in self.preserve_edit.text().split(",") if x.strip()]
        self.install_dir = install_dir
        self.github_meta = {
            "id": self._tool_id,
            "source_type": "github_releases",
            "repo_url": self._repo_url,
            "channel": str(self.channel_combo.currentData() or "stable"),
            "installed_version": rel.tag_name,
            "latest_available_version": "",
            "asset_name": asset.name,
            "auto_update": self.chk_auto_update.isChecked(),
            "preserve_paths": preserve,
            "etag": self._etag,
            "install_root": str(get_tool_managed_dir(self._tool_id)),
        }
        self.accept()

    def _on_cancel(self) -> None:
        self._cancel_event.set()
        self.reject()


class GitHubVersionSwitchDialog(QDialog):
    """Switch or update an existing GitHub tool to any available release/tag."""

    releases_loaded = pyqtSignal(object, str, str)
    update_progress = pyqtSignal(int, int, str)
    update_finished = pyqtSignal(bool, str)

    def __init__(
        self,
        tool: ToolItem,
        github_token: str = "",
        process_manager=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tool = tool
        self._pm = process_manager
        self._client = GitHubClient(token=github_token)
        self._releases: list[GitHubRelease] = []
        self._cancel_event = threading.Event()

        self.setWindowTitle(f"Версии: {tool.name}")
        self.resize(580, 360)
        self.setMinimumSize(480, 300)

        self.releases_loaded.connect(self._on_releases_loaded)
        self.update_progress.connect(self._on_progress)
        self.update_finished.connect(self._on_update_finished)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        cur_lbl = QLabel(
            f"Репозиторий: {tool.repo_url}\n"
            f"Установленная версия: {tool.installed_version or 'неизвестна'}"
        )
        cur_lbl.setWordWrap(True)
        layout.addWidget(cur_lbl)

        form = QFormLayout()
        self.release_combo = QComboBox()
        self.release_combo.currentIndexChanged.connect(self._populate_assets)
        form.addRow("Выберите версию:", self.release_combo)

        self.asset_combo = QComboBox()
        form.addRow("Файл (ассет):", self.asset_combo)
        layout.addLayout(form)

        if tool.preserve_paths:
            pr_lbl = QLabel(f"Будут сохранены: {', '.join(tool.preserve_paths)}")
            pr_lbl.setObjectName("ToolMeta")
            pr_lbl.setWordWrap(True)
            layout.addWidget(pr_lbl)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.status_label = QLabel("Загрузка списка версий...")
        self.status_label.setObjectName("ToolMeta")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.progress_bar)
        layout.addWidget(self.status_label)

        btn_row = QDialogButtonBox()
        self.apply_btn = QPushButton("Установить выбранную")
        self.apply_btn.setObjectName("AccentBtn")
        self.apply_btn.setEnabled(False)
        self.apply_btn.clicked.connect(self._apply)
        cancel_btn = QPushButton("Отмена")
        cancel_btn.clicked.connect(lambda: (self._cancel_event.set(), self.reject()))
        btn_row.addButton(self.apply_btn, QDialogButtonBox.ButtonRole.AcceptRole)
        btn_row.addButton(cancel_btn, QDialogButtonBox.ButtonRole.RejectRole)
        layout.addWidget(btn_row)

        self._load()

    def _load(self) -> None:
        def _worker() -> None:
            try:
                owner, repo = parse_github_repo_url(self._tool.repo_url)
                rels, etag, _ = self._client.fetch_releases(owner, repo)
                self.releases_loaded.emit(rels or [], etag, "")
            except Exception as exc:
                self.releases_loaded.emit([], "", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_releases_loaded(self, releases: object, etag: str, err: str) -> None:
        if err:
            self.status_label.setText(f"Ошибка: {err}")
            return
        self._releases = list(releases) if isinstance(releases, list) else []
        if etag:
            self._tool.etag = etag
        self.release_combo.blockSignals(True)
        self.release_combo.clear()
        for r in self._releases:
            self.release_combo.addItem(r.display_label, r)
        self.release_combo.blockSignals(False)
        self._populate_assets()
        self.status_label.setText(f"Доступно версий: {len(self._releases)}.")

    def _populate_assets(self) -> None:
        rel: GitHubRelease | None = self.release_combo.currentData()
        self.asset_combo.clear()
        if not rel:
            self.apply_btn.setEnabled(False)
            return
        best = pick_best_windows_asset(rel)
        items = list(rel.assets) or ([best] if best else [])
        for a in items:
            self.asset_combo.addItem(f"{a.name} ({_fmt_size(a.size)})", a)
        if best:
            idx = self.asset_combo.findData(best)
            if idx >= 0:
                self.asset_combo.setCurrentIndex(idx)
        self.apply_btn.setEnabled(self.asset_combo.count() > 0)

    def _apply(self) -> None:
        rel: GitHubRelease | None = self.release_combo.currentData()
        asset: GitHubAsset | None = self.asset_combo.currentData()
        if not rel or not asset:
            return
        self._cancel_event.clear()
        self.apply_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self.status_label.setText(f"Обновление до {rel.tag_name}...")

        def _worker() -> None:
            ok, msg = update_github_tool(
                self._tool,
                rel,
                asset,
                self._client,
                process_manager=self._pm,
                progress_cb=lambda d, t, m: self.update_progress.emit(d, t, m),
                cancel_event=self._cancel_event,
            )
            self.update_finished.emit(ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_progress(self, done: int, total: int, msg: str) -> None:
        if total > 0:
            pct = int(min(100, (done / total) * 100))
            self.progress_bar.setValue(pct)
            self.status_label.setText(f"{msg} {pct}%")
        else:
            self.status_label.setText(msg)

    def _on_update_finished(self, ok: bool, msg: str) -> None:
        if ok:
            self.accept()
        else:
            self.apply_btn.setEnabled(True)
            self.status_label.setText(f"Ошибка: {msg}")
            QMessageBox.warning(self, "Обновление", msg)
