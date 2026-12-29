"""Dialogs for installing and switching versions from catalog.json, direct URL, Atom feed, or local package."""

from __future__ import annotations

import threading
import webbrowser
from pathlib import Path
from typing import Any

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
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

from src.catalog_client import CatalogClient, CatalogManifest, CatalogToolEntry
from src.github_client import (
    GitHubAsset,
    GitHubClient,
    GitHubRelease,
    is_direct_download_url,
    make_direct_url_release,
    normalize_repo_url,
    parse_github_repo_url,
    pick_best_windows_asset,
)
from src.github_updater import (
    get_rollback_backup_info,
    get_tool_managed_dir,
    install_github_release,
    install_local_package,
    rollback_github_tool,
    update_github_tool,
)
from src.models import ToolItem, new_id


def _fmt_size(size: int) -> str:
    if size <= 0:
        return "архив"
    mb = size / (1024 * 1024)
    if mb >= 1.0:
        return f"{mb:.1f} МБ"
    return f"{max(1, size // 1024)} КБ"


class GitHubInstallDialog(QDialog):
    """Install a tool from static catalog.json, third-party GitHub/direct URL (no token), or local archive/folder."""

    catalog_loaded = pyqtSignal_dummy = None  # placeholder overwritten below

    from PyQt6.QtCore import pyqtSignal as _pyqtSignal

    catalog_loaded_sig = _pyqtSignal(object, str, str)        # manifest, warning, error
    releases_loaded = _pyqtSignal(object, str, str, str)      # releases, etag, warning, error
    assets_enriched = _pyqtSignal(object)                     # GitHubRelease
    install_progress = _pyqtSignal(int, int, str)
    install_finished = _pyqtSignal(str, str, str)             # install_dir, sha256, error

    def __init__(
        self,
        catalog_client: CatalogClient | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._catalog_client = catalog_client or CatalogClient()
        self._gh_client = GitHubClient()
        self._tool_id = new_id("tool")
        self._manifest: CatalogManifest | None = None
        self._catalog_entry: CatalogToolEntry | None = None
        self._releases: list[GitHubRelease] = []
        self._etag = ""
        self._repo_url = ""
        self._selected_source_type = "catalog"
        self._local_source_path = ""
        self._cancel_event = threading.Event()
        self.install_dir: str = ""
        self.github_meta: dict[str, Any] = {}

        self.setWindowTitle("Установка утилиты (без токена)")
        self.resize(650, 520)
        self.setMinimumSize(540, 420)

        self.catalog_loaded_sig.connect(self._on_catalog_loaded)
        self.releases_loaded.connect(self._on_releases_loaded)
        self.assets_enriched.connect(self._on_assets_enriched)
        self.install_progress.connect(self._on_progress)
        self.install_finished.connect(self._on_install_finished)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        mode_row = QHBoxLayout()
        mode_row.addWidget(QLabel("Источник:"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Из каталога репозитория (catalog.json)", "catalog")
        self.mode_combo.addItem("Чужой GitHub (Atom) или прямая ссылка (.zip/.exe)", "remote")
        self.mode_combo.addItem("Локальный архив (.zip / .exe) или папка", "local")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mode_row.addWidget(self.mode_combo, 1)
        layout.addLayout(mode_row)

        self.cache_status_lbl = QLabel("")
        self.cache_status_lbl.setObjectName("ToolMeta")
        self.cache_status_lbl.setWordWrap(True)
        self.cache_status_lbl.hide()
        layout.addWidget(self.cache_status_lbl)

        # ---- Catalog source controls ----
        self.catalog_box = QWidget()
        cat_l = QHBoxLayout(self.catalog_box)
        cat_l.setContentsMargins(0, 0, 0, 0)
        cat_l.setSpacing(8)
        self.catalog_tool_combo = QComboBox()
        self.catalog_tool_combo.currentIndexChanged.connect(self._on_catalog_tool_changed)
        self.btn_refresh_catalog = QPushButton("↻ Обновить каталог")
        self.btn_refresh_catalog.clicked.connect(lambda: self._load_catalog(force_refresh=True))
        cat_l.addWidget(QLabel("Утилита:"))
        cat_l.addWidget(self.catalog_tool_combo, 1)
        cat_l.addWidget(self.btn_refresh_catalog)
        layout.addWidget(self.catalog_box)

        # ---- Remote GitHub / direct URL controls ----
        self.remote_box = QWidget()
        rem_l = QVBoxLayout(self.remote_box)
        rem_l.setContentsMargins(0, 0, 0, 0)
        rem_l.setSpacing(6)
        url_hint = QLabel(
            "Вставьте прямую ссылку на .zip/.exe или URL чужого GitHub-репозитория "
            "(теги читаются через releases.atom без токена и лимитов REST API):"
        )
        url_hint.setObjectName("ToolMeta")
        url_hint.setWordWrap(True)
        rem_l.addWidget(url_hint)

        url_row = QHBoxLayout()
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://github.com/owner/repo или https://.../app-win64.zip")
        self.fetch_btn = QPushButton("Загрузить версии")
        self.fetch_btn.setObjectName("AccentBtn")
        self.fetch_btn.clicked.connect(self._fetch_remote)
        url_row.addWidget(self.url_edit, 1)
        url_row.addWidget(self.fetch_btn)
        rem_l.addLayout(url_row)

        sha_row = QHBoxLayout()
        sha_row.addWidget(QLabel("SHA-256 (опционально для прямой ссылки):"))
        self.direct_sha_edit = QLineEdit()
        self.direct_sha_edit.setPlaceholderText("64 hex-символа (если указан — файл будет проверен)")
        sha_row.addWidget(self.direct_sha_edit, 1)
        rem_l.addLayout(sha_row)
        layout.addWidget(self.remote_box)

        # ---- Local archive / folder controls ----
        self.local_box = QWidget()
        loc_l = QVBoxLayout(self.local_box)
        loc_l.setContentsMargins(0, 0, 0, 0)
        loc_l.setSpacing(6)
        loc_hint = QLabel("Выберите локальный файл (.zip / .exe) или папку — файлы будут скопированы в data\\apps\\.")
        loc_hint.setObjectName("ToolMeta")
        loc_hint.setWordWrap(True)
        loc_l.addWidget(loc_hint)
        loc_row = QHBoxLayout()
        self.local_path_edit = QLineEdit()
        self.local_path_edit.setPlaceholderText("Путь к .zip, .exe или папке...")
        self.local_path_edit.textChanged.connect(self._on_local_path_changed)
        self.btn_pick_local_file = QPushButton("Файл (.zip/.exe)...")
        self.btn_pick_local_file.clicked.connect(self._pick_local_file)
        self.btn_pick_local_dir = QPushButton("Папка...")
        self.btn_pick_local_dir.clicked.connect(self._pick_local_dir)
        loc_row.addWidget(self.local_path_edit, 1)
        loc_row.addWidget(self.btn_pick_local_file)
        loc_row.addWidget(self.btn_pick_local_dir)
        loc_l.addLayout(loc_row)
        layout.addWidget(self.local_box)

        # ---- Shared version / asset / preserve form ----
        self.form_widget = QWidget()
        form = QFormLayout(self.form_widget)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(8)

        self.channel_combo = QComboBox()
        self.channel_combo.addItem("Только стабильные (stable)", "stable")
        self.channel_combo.addItem("Включая pre-release", "prerelease")
        self.channel_combo.currentIndexChanged.connect(self._populate_releases_combo)
        form.addRow("Канал релизов:", self.channel_combo)

        self.release_combo = QComboBox()
        self.release_combo.currentIndexChanged.connect(self._on_release_selected)
        form.addRow("Версия / тег:", self.release_combo)

        self.asset_combo = QComboBox()
        form.addRow("Файл (ассет):", self.asset_combo)

        self.preserve_edit = QLineEdit("lists, config.ini, user.bat")
        self.preserve_edit.setPlaceholderText("Относительные пути через запятую (не затираются при обновлении)")
        form.addRow("Сохранять пути:", self.preserve_edit)

        self.chk_auto_update = QCheckBox("Включить фоновое автообновление")
        form.addRow("", self.chk_auto_update)
        layout.addWidget(self.form_widget)

        self.open_page_btn = QPushButton("Открыть страницу релиза в браузере")
        self.open_page_btn.hide()
        self.open_page_btn.clicked.connect(self._open_release_page)
        layout.addWidget(self.open_page_btn)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.status_label = QLabel("Загрузка каталога...")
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

        self._on_mode_changed()
        self._load_catalog(force_refresh=False)

    def _current_mode(self) -> str:
        return str(self.mode_combo.currentData() or "catalog")

    def _on_mode_changed(self) -> None:
        mode = self._current_mode()
        self.catalog_box.setVisible(mode == "catalog")
        self.remote_box.setVisible(mode == "remote")
        self.local_box.setVisible(mode == "local")
        self.form_widget.setVisible(mode != "local")
        self.open_page_btn.hide()
        if mode == "catalog":
            self.install_btn.setText("Скачать и установить")
            self._selected_source_type = "catalog"
            if self._manifest is not None:
                self._on_catalog_tool_changed()
            else:
                self.install_btn.setEnabled(False)
        elif mode == "remote":
            self.install_btn.setText("Скачать и установить")
            self._selected_source_type = "github_releases"
            self.install_btn.setEnabled(self.asset_combo.count() > 0)
            self.status_label.setText("Введите ссылку на GitHub-репозиторий или прямой URL на .zip / .exe.")
        else:
            self.install_btn.setText("Установить локально")
            self._selected_source_type = "local"
            self._on_local_path_changed(self.local_path_edit.text())

    def _load_catalog(self, force_refresh: bool = False) -> None:
        self.btn_refresh_catalog.setEnabled(False)
        if self._current_mode() == "catalog":
            self.status_label.setText("Загрузка catalog.json...")

        def _worker() -> None:
            res = self._catalog_client.fetch_catalog(force_refresh=force_refresh)
            self.catalog_loaded_sig.emit(res.manifest, res.warning, res.error)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_catalog_loaded(self, manifest: object, warning: str, err: str) -> None:
        self.btn_refresh_catalog.setEnabled(True)
        if warning:
            self.cache_status_lbl.setText(f"⚠ {warning}")
            self.cache_status_lbl.show()
        else:
            self.cache_status_lbl.hide()

        if isinstance(manifest, CatalogManifest):
            self._manifest = manifest
            self.catalog_tool_combo.blockSignals(True)
            self.catalog_tool_combo.clear()
            for entry in manifest.tools:
                self.catalog_tool_combo.addItem(f"{entry.name} ({entry.id})", entry)
            self.catalog_tool_combo.blockSignals(False)
            if self._current_mode() == "catalog":
                if manifest.tools:
                    self._on_catalog_tool_changed()
                else:
                    idx_remote = self.mode_combo.findData("remote")
                    if idx_remote >= 0:
                        self.mode_combo.setCurrentIndex(idx_remote)
                    self.status_label.setText(
                        "В catalog.json пока нет утилит — можно вставить ссылку на GitHub, прямой URL (.zip/.exe) или локальный архив."
                    )
        elif err and self._current_mode() == "catalog":
            idx_remote = self.mode_combo.findData("remote")
            if idx_remote >= 0 and self.catalog_tool_combo.count() == 0:
                self.mode_combo.setCurrentIndex(idx_remote)
            self.status_label.setText(f"⚠ {err} Вы можете использовать прямую ссылку или локальный архив.")
            self.install_btn.setEnabled(False)

    def _on_catalog_tool_changed(self) -> None:
        if self._current_mode() != "catalog":
            return
        entry: CatalogToolEntry | None = self.catalog_tool_combo.currentData()
        self._catalog_entry = entry
        if entry is None:
            self._releases = []
            self.release_combo.clear()
            self.asset_combo.clear()
            self.install_btn.setEnabled(False)
            return
        self._repo_url = entry.repo_url
        if entry.preserve_paths:
            self.preserve_edit.setText(", ".join(entry.preserve_paths))
        self._releases = [r.to_github_release() for r in entry.releases]
        self._populate_releases_combo()
        if entry.releases:
            self.status_label.setText(
                f"{entry.description or entry.name}. Доступно версий: {len(entry.releases)} (проверка SHA-256)."
            )
        else:
            self.status_label.setText("Для этой утилиты нет опубликованных версий.")

    def _fetch_remote(self) -> None:
        raw_url = self.url_edit.text().strip()
        if not raw_url:
            self.status_label.setText("Введите ссылку на репозиторий GitHub или прямой URL на .zip / .exe.")
            return

        # 1. Direct .zip / .exe link — zero metadata fetch needed
        if is_direct_download_url(raw_url):
            try:
                rel, asset = make_direct_url_release(raw_url, sha256=self.direct_sha_edit.text().strip())
            except ValueError as exc:
                self.status_label.setText(f"Ошибка: {exc}")
                return
            self._catalog_entry = None
            self._selected_source_type = "github_releases"
            self._repo_url = raw_url
            self._releases = [rel]
            self._populate_releases_combo()
            self.status_label.setText(f"Готово к прямой загрузке: {asset.name}")
            return

        # 2. GitHub repo URL -> check catalog.json first, otherwise token-free releases.atom
        try:
            owner, repo = parse_github_repo_url(raw_url)
            self._repo_url = normalize_repo_url(raw_url)
        except ValueError as exc:
            self.status_label.setText(f"Ошибка: {exc}")
            return

        if self._manifest is not None:
            matched = self._manifest.find_tool(repo_url=self._repo_url)
            if matched is not None and matched.releases:
                self._catalog_entry = matched
                self._selected_source_type = "catalog"
                self._releases = [r.to_github_release() for r in matched.releases]
                if matched.preserve_paths:
                    self.preserve_edit.setText(", ".join(matched.preserve_paths))
                self._populate_releases_combo()
                self.status_label.setText(
                    f"Найдено в catalog.json ({matched.name}): {len(matched.releases)} версий с SHA-256."
                )
                return

        self._catalog_entry = None
        self._selected_source_type = "github_releases"
        self.fetch_btn.setEnabled(False)
        self.install_btn.setEnabled(False)
        self.status_label.setText(f"Чтение releases.atom для {owner}/{repo} (без токена)...")

        def _worker() -> None:
            try:
                rels, etag, _not_mod = self._gh_client.fetch_releases_atom(owner, repo)
                self.releases_loaded.emit(rels or [], etag, "", "")
            except Exception as exc:
                self.releases_loaded.emit([], "", "", str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_releases_loaded(self, releases: object, etag: str, warning: str, err: str) -> None:
        self.fetch_btn.setEnabled(True)
        if warning:
            self.cache_status_lbl.setText(f"⚠ {warning}")
            self.cache_status_lbl.show()
        if err:
            self.status_label.setText(
                f"⚠ Не удалось получить список версий: {err}. "
                "Можно вставить прямую ссылку на .zip/.exe или выбрать локальный архив."
            )
            return
        self._releases = list(releases) if isinstance(releases, list) else []
        self._etag = etag
        if not self._releases:
            self.status_label.setText("Релизы и теги не найдены.")
            self.open_page_btn.setVisible(bool(self._repo_url))
            return
        self._populate_releases_combo()
        self.status_label.setText(
            f"Загружено версий через Atom-ленту: {len(self._releases)}. Выберите версию и файл."
        )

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
        self._on_release_selected()

    def _on_release_selected(self) -> None:
        rel: GitHubRelease | None = self.release_combo.currentData()
        self._populate_assets_combo()
        # Best-effort fetch of binary release assets for Atom-loaded GitHub releases
        if (
            self._current_mode() == "remote"
            and rel is not None
            and not rel.assets
            and not rel.is_tag_fallback
            and self._catalog_entry is None
            and not is_direct_download_url(self._repo_url)
        ):
            try:
                owner, repo = parse_github_repo_url(self._repo_url)
            except ValueError:
                return

            def _enrich() -> None:
                self._gh_client.enrich_release_assets(owner, repo, rel)
                self.assets_enriched.emit(rel)

            threading.Thread(target=_enrich, daemon=True).start()

    def _on_assets_enriched(self, enriched_rel: object) -> None:
        cur: GitHubRelease | None = self.release_combo.currentData()
        if cur is enriched_rel:
            self._populate_assets_combo()

    def _populate_assets_combo(self) -> None:
        rel: GitHubRelease | None = self.release_combo.currentData()
        self.asset_combo.clear()
        if rel is None:
            if self._current_mode() != "local":
                self.install_btn.setEnabled(False)
            self.open_page_btn.hide()
            return

        best = pick_best_windows_asset(rel)
        items: list[GitHubAsset] = list(rel.assets)
        if not items and best is not None:
            items = [best]
        for a in items:
            tag = " [SHA-256]" if a.sha256 else ""
            self.asset_combo.addItem(f"{a.name} ({_fmt_size(a.size)}){tag}", a)
        if best is not None:
            idx = self.asset_combo.findData(best)
            if idx >= 0:
                self.asset_combo.setCurrentIndex(idx)

        no_binary = not rel.assets
        self.open_page_btn.setVisible(no_binary or rel.is_tag_fallback)
        if self._current_mode() != "local":
            self.install_btn.setEnabled(self.asset_combo.count() > 0)

    def _pick_local_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите архив или программу",
            "",
            "Архивы и программы (*.zip *.exe);;Все файлы (*.*)",
        )
        if path:
            self.local_path_edit.setText(path)

    def _pick_local_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Выберите папку с утилитой")
        if folder:
            self.local_path_edit.setText(folder)

    def _on_local_path_changed(self, text: str) -> None:
        if self._current_mode() != "local":
            return
        p = Path(str(text or "").strip()) if str(text or "").strip() else None
        exists = bool(p is not None and p.exists())
        self._local_source_path = str(p) if exists else ""
        self.install_btn.setEnabled(exists)
        if exists and p is not None:
            self.status_label.setText(f"Выбран локальный источник: {p.name}")
        else:
            self.status_label.setText("Выберите существующий .zip, .exe или папку.")

    def _open_release_page(self) -> None:
        rel: GitHubRelease | None = self.release_combo.currentData()
        url = rel.html_url if rel and rel.html_url else self._repo_url
        if url:
            webbrowser.open(url)

    def _start_install(self) -> None:
        mode = self._current_mode()
        if mode == "local":
            if not self._local_source_path:
                return
            self.install_btn.setEnabled(False)
            self.status_label.setText("Копирование и распаковка локального пакета...")
            src = Path(self._local_source_path)

            def _worker_local() -> None:
                try:
                    cur_dir = install_local_package(self._tool_id, src)
                    self.install_finished.emit(str(cur_dir), "", "")
                except Exception as exc:
                    self.install_finished.emit("", "", str(exc))

            threading.Thread(target=_worker_local, daemon=True).start()
            return

        rel: GitHubRelease | None = self.release_combo.currentData()
        asset: GitHubAsset | None = self.asset_combo.currentData()
        if not rel or not asset:
            return

        require_sha = self._selected_source_type == "catalog"
        self._cancel_event.clear()
        self.install_btn.setEnabled(False)
        self.fetch_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self.status_label.setText(f"Скачивание {asset.name}...")

        def _worker() -> None:
            try:
                cur_dir, sha = install_github_release(
                    self._tool_id,
                    rel,
                    asset,
                    self._gh_client,
                    progress_cb=lambda d, t, m: self.install_progress.emit(d, t, m),
                    cancel_event=self._cancel_event,
                    require_sha256=require_sha,
                )
                self.install_finished.emit(str(cur_dir), sha, "")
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
            self.status_label.setText(f"⚠ Ошибка: {err}")
            return
        preserve = [x.strip() for x in self.preserve_edit.text().split(",") if x.strip()]
        self.install_dir = install_dir
        if self._current_mode() == "local":
            self.github_meta = {
                "id": self._tool_id,
                "source_type": "local",
                "catalog_tool_id": "",
                "repo_url": "",
                "channel": "stable",
                "installed_version": "",
                "latest_available_version": "",
                "asset_name": Path(self._local_source_path).name if self._local_source_path else "",
                "auto_update": False,
                "preserve_paths": preserve,
                "etag": "",
                "install_root": str(get_tool_managed_dir(self._tool_id)),
            }
        else:
            rel: GitHubRelease = self.release_combo.currentData()
            asset: GitHubAsset = self.asset_combo.currentData()
            self.github_meta = {
                "id": self._tool_id,
                "source_type": self._selected_source_type,
                "catalog_tool_id": self._catalog_entry.id if self._catalog_entry is not None else "",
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
    """Switch, downgrade, or rollback a managed tool using catalog.json history, Atom feed, or local backup."""

    from PyQt6.QtCore import pyqtSignal as _pyqtSignal

    releases_loaded = _pyqtSignal(object, str, str, str, bool)  # releases, etag, warning, error, from_catalog
    assets_enriched = _pyqtSignal(object)
    update_progress = _pyqtSignal(int, int, str)
    update_finished = _pyqtSignal(bool, str)

    def __init__(
        self,
        tool: ToolItem,
        catalog_client: CatalogClient | None = None,
        process_manager=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._tool = tool
        self._pm = process_manager
        self._catalog_client = catalog_client or CatalogClient()
        self._gh_client = GitHubClient()
        self._releases: list[GitHubRelease] = []
        self._from_catalog = False
        self._cancel_event = threading.Event()
        self._backup_info = get_rollback_backup_info(tool)

        self.setWindowTitle(f"Версии и откат: {tool.name}")
        self.resize(610, 410)
        self.setMinimumSize(500, 320)

        self.releases_loaded.connect(self._on_releases_loaded)
        self.assets_enriched.connect(self._on_assets_enriched)
        self.update_progress.connect(self._on_progress)
        self.update_finished.connect(self._on_update_finished)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        src_lbl = tool.catalog_tool_id or tool.repo_url or "—"
        cur_lbl = QLabel(
            f"Источник: {src_lbl}\n"
            f"Установленная версия: {tool.installed_version or 'неизвестна'}"
        )
        cur_lbl.setWordWrap(True)
        layout.addWidget(cur_lbl)

        self.cache_banner_lbl = QLabel("")
        self.cache_banner_lbl.setObjectName("ToolMeta")
        self.cache_banner_lbl.setWordWrap(True)
        self.cache_banner_lbl.hide()
        layout.addWidget(self.cache_banner_lbl)

        form = QFormLayout()
        self.channel_combo = QComboBox()
        self.channel_combo.addItem("Стабильные (stable)", "stable")
        self.channel_combo.addItem("Все (вкл. pre-release)", "prerelease")
        if tool.channel == "prerelease":
            self.channel_combo.setCurrentIndex(1)
        self.channel_combo.currentIndexChanged.connect(self._populate_releases)
        form.addRow("Канал:", self.channel_combo)

        self.release_combo = QComboBox()
        self.release_combo.currentIndexChanged.connect(self._on_release_selected)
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
        self.offline_rollback_btn: QPushButton | None = None
        if self._backup_info is not None:
            bver = self._backup_info.get("version") or "предыдущая"
            self.offline_rollback_btn = QPushButton(f"Офлайн-откат ({bver})")
            self.offline_rollback_btn.clicked.connect(self._apply_offline_rollback)
            btn_row.addButton(self.offline_rollback_btn, QDialogButtonBox.ButtonRole.ActionRole)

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
            # 1. Try static catalog.json first
            cat_res = self._catalog_client.fetch_catalog(force_refresh=False)
            if cat_res.manifest is not None:
                entry = cat_res.manifest.find_tool(
                    self._tool.catalog_tool_id or self._tool.id,
                    self._tool.repo_url,
                )
                if entry is not None and entry.releases:
                    rels = [r.to_github_release() for r in entry.releases]
                    self.releases_loaded.emit(rels, cat_res.etag, cat_res.warning, "", True)
                    return

            if self._tool.source_type == "catalog":
                err = cat_res.error or "Утилита не найдена в catalog.json."
                self.releases_loaded.emit([], "", cat_res.warning, err, True)
                return

            # 2. Fallback to token-free releases.atom for third-party GitHub repos
            try:
                owner, repo = parse_github_repo_url(self._tool.repo_url)
                rels, etag, _ = self._gh_client.fetch_releases_atom(owner, repo)
                self.releases_loaded.emit(rels or [], etag, cat_res.warning, "", False)
            except Exception as exc:
                self.releases_loaded.emit([], "", cat_res.warning, str(exc), False)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_releases_loaded(
        self,
        releases: object,
        etag: str,
        warning: str,
        err: str,
        from_catalog: bool,
    ) -> None:
        self._from_catalog = from_catalog
        if warning:
            self.cache_banner_lbl.setText(f"⚠ {warning}")
            self.cache_banner_lbl.show()
        if err:
            self.status_label.setText(f"⚠ {err}")
            return
        self._releases = list(releases) if isinstance(releases, list) else []
        if etag:
            self._tool.etag = etag
        self._populate_releases()
        src_note = "из catalog.json" if from_catalog else "из releases.atom"
        self.status_label.setText(f"Доступно версий ({src_note}): {len(self._releases)}.")

    def _populate_releases(self) -> None:
        from src.self_updater import is_newer_launcher_version

        ch = str(self.channel_combo.currentData() or "stable")
        eligible = [r for r in self._releases if ch == "prerelease" or not r.prerelease]
        if not eligible:
            eligible = list(self._releases)

        cur_ver = str(self._tool.installed_version or "").strip()
        cur_norm = cur_ver.lstrip("vV").strip()

        self.release_combo.blockSignals(True)
        self.release_combo.clear()
        for r in eligible:
            label = r.display_label
            r_norm = str(r.tag_name or "").lstrip("vV").strip()
            if cur_norm and r_norm == cur_norm:
                label += " — текущая"
            elif cur_ver and is_newer_launcher_version(cur_ver, r.tag_name):
                label += " — откат"
            self.release_combo.addItem(label, r)
        self.release_combo.blockSignals(False)
        self._on_release_selected()

    def _on_release_selected(self) -> None:
        rel: GitHubRelease | None = self.release_combo.currentData()
        self._populate_assets()
        if not self._from_catalog and rel is not None and not rel.assets and not rel.is_tag_fallback:
            try:
                owner, repo = parse_github_repo_url(self._tool.repo_url)
            except ValueError:
                return

            def _enrich() -> None:
                self._gh_client.enrich_release_assets(owner, repo, rel)
                self.assets_enriched.emit(rel)

            threading.Thread(target=_enrich, daemon=True).start()

    def _on_assets_enriched(self, enriched_rel: object) -> None:
        if self.release_combo.currentData() is enriched_rel:
            self._populate_assets()

    def _populate_assets(self) -> None:
        rel: GitHubRelease | None = self.release_combo.currentData()
        self.asset_combo.clear()
        if not rel:
            self.apply_btn.setEnabled(False)
            return
        best = pick_best_windows_asset(rel)
        items = list(rel.assets) or ([best] if best else [])
        for a in items:
            tag = " [SHA-256]" if a.sha256 else ""
            self.asset_combo.addItem(f"{a.name} ({_fmt_size(a.size)}){tag}", a)
        if best:
            idx = self.asset_combo.findData(best)
            if idx >= 0:
                self.asset_combo.setCurrentIndex(idx)
        self.apply_btn.setEnabled(self.asset_combo.count() > 0)

    def _apply_offline_rollback(self) -> None:
        ok, _ver, msg = rollback_github_tool(self._tool, process_manager=self._pm)
        if ok:
            self.accept()
        else:
            QMessageBox.warning(self, "Офлайн-откат", msg)

    def _apply(self) -> None:
        rel: GitHubRelease | None = self.release_combo.currentData()
        asset: GitHubAsset | None = self.asset_combo.currentData()
        if not rel or not asset:
            return
        self._cancel_event.clear()
        self.apply_btn.setEnabled(False)
        self.progress_bar.setValue(0)
        self.status_label.setText(f"Установка версии {rel.tag_name}...")

        require_sha = self._from_catalog

        def _worker() -> None:
            ok, msg = update_github_tool(
                self._tool,
                rel,
                asset,
                self._gh_client,
                process_manager=self._pm,
                progress_cb=lambda d, t, m: self.update_progress.emit(d, t, m),
                cancel_event=self._cancel_event,
                require_sha256=require_sha,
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
            self.status_label.setText(f"⚠ Ошибка: {msg}")
