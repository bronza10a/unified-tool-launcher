"""Data models for tools, profiles, settings, and themes."""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class ToolStatus(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    ERROR = "error"


CATEGORIES: list[tuple[str, str]] = [
    ("all", "Все"),
    ("dpi", "DPI / Сеть"),
    ("apps", "Приложения"),
    ("games", "Игры"),
    ("other", "Прочее"),
]

MANAGEMENT_SECTIONS: list[tuple[str, str]] = [
    ("profiles", "nav.profiles"),
    ("disks", "nav.disks"),
    ("net_diag", "nav.net_diag"),
    ("system_hub", "nav.system_hub"),
    ("journal", "nav.journal"),
]
TOGGLEABLE_SECTION_IDS: tuple[str, ...] = tuple(k for k, _ in MANAGEMENT_SECTIONS)

TOOL_CATEGORY_CHOICES: list[tuple[str, str]] = [
    ("dpi", "DPI / Сеть"),
    ("network", "Сеть"),
    ("apps", "Приложения"),
    ("games", "Игры"),
    ("other", "Прочее"),
]

STOP_MODE_CHOICES: list[tuple[str, str]] = [
    ("taskkill_tree", "Убить дерево процессов"),
    ("soft", "Мягко (terminate)"),
    ("stop_script", "Скрипт остановки"),
]


def new_id(prefix: str = "") -> str:
    raw = uuid.uuid4().hex[:10]
    return f"{prefix}_{raw}" if prefix else raw


@dataclass
class ToolItem:
    id: str = field(default_factory=lambda: new_id("tool"))
    name: str = "Новый инструмент"
    category: str = "other"
    icon_path: str = ""
    entry_path: str = ""
    arguments: str = ""
    working_dir: str = ""
    available_scripts: list[str] = field(default_factory=list)
    process_names: list[str] = field(default_factory=list)
    stop_mode: str = "taskkill_tree"
    stop_script_path: str = ""
    run_as_admin: bool = False
    show_console: bool = False
    auto_start_with_launcher: bool = False
    # Catalog / GitHub installer & updater fields (backward compatible)
    source_type: str = "local"  # "local" | "catalog" | "github_releases"
    catalog_tool_id: str = ""
    repo_url: str = ""
    channel: str = "stable"  # "stable" | "prerelease"
    installed_version: str = ""
    latest_available_version: str = ""
    asset_name: str = ""
    auto_update: bool = False
    preserve_paths: list[str] = field(default_factory=list)
    etag: str = ""
    last_checked_at: str = ""
    install_root: str = ""

    @property
    def is_online_managed(self) -> bool:
        return self.source_type in ("catalog", "github_releases")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ToolItem:
        src_type = str(data.get("source_type") or "local")
        if src_type not in ("local", "catalog", "github_releases"):
            src_type = "local"
        channel = str(data.get("channel") or "stable")
        if channel not in ("stable", "prerelease"):
            channel = "stable"
        return cls(
            id=str(data.get("id") or new_id("tool")),
            name=str(data.get("name") or "Без имени"),
            category=str(data.get("category") or "other"),
            icon_path=str(data.get("icon_path") or ""),
            entry_path=str(data.get("entry_path") or ""),
            arguments=str(data.get("arguments") or ""),
            working_dir=str(data.get("working_dir") or ""),
            available_scripts=[str(x) for x in (data.get("available_scripts") or [])],
            process_names=[str(x) for x in (data.get("process_names") or [])],
            stop_mode=str(data.get("stop_mode") or "taskkill_tree"),
            stop_script_path=str(data.get("stop_script_path") or ""),
            run_as_admin=bool(data.get("run_as_admin", False)),
            show_console=bool(data.get("show_console", False)),
            auto_start_with_launcher=bool(data.get("auto_start_with_launcher", False)),
            source_type=src_type,
            catalog_tool_id=str(data.get("catalog_tool_id") or "").strip(),
            repo_url=str(data.get("repo_url") or ""),
            channel=channel,
            installed_version=str(data.get("installed_version") or ""),
            latest_available_version=str(data.get("latest_available_version") or ""),
            asset_name=str(data.get("asset_name") or ""),
            auto_update=bool(data.get("auto_update", False)),
            preserve_paths=[str(x) for x in (data.get("preserve_paths") or []) if str(x).strip()],
            etag=str(data.get("etag") or ""),
            last_checked_at=str(data.get("last_checked_at") or ""),
            install_root=str(data.get("install_root") or ""),
        )


@dataclass
class ProfileAction:
    tool_id: str
    action: str = "start"  # "start" | "stop"
    delay_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProfileAction:
        action = str(data.get("action") or "start")
        if action not in ("start", "stop"):
            action = "start"
        return cls(
            tool_id=str(data.get("tool_id") or ""),
            action=action,
            delay_ms=max(0, int(data.get("delay_ms") or 0)),
        )


@dataclass
class ProfileItem:
    id: str = field(default_factory=lambda: new_id("prof"))
    name: str = "Новый профиль"
    actions: list[ProfileAction] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "actions": [a.to_dict() for a in self.actions],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProfileItem:
        raw_actions = data.get("actions") or []
        return cls(
            id=str(data.get("id") or new_id("prof")),
            name=str(data.get("name") or "Профиль"),
            actions=[ProfileAction.from_dict(a) for a in raw_actions if isinstance(a, dict)],
        )


@dataclass
class CategoryItem:
    id: str = field(default_factory=lambda: new_id("cat"))
    name: str = "Новая категория"
    subtitle: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CategoryItem:
        cid = str(data.get("id") or "").strip() or new_id("cat")
        name = str(data.get("name") or "").strip() or "Категория"
        subtitle = str(data.get("subtitle") or "").strip()
        return cls(id=cid, name=name, subtitle=subtitle)


def default_categories() -> list[CategoryItem]:
    return [
        CategoryItem("dpi", "DPI / Сеть", "Утилиты обхода блокировок, прокси и сетевые скрипты"),
        CategoryItem("apps", "Приложения", "Десктопные программы и мессенджеры"),
        CategoryItem("games", "Игры", "Игровые лаунчеры и клиенты"),
        CategoryItem("other", "Прочее", "Остальные скрипты и утилиты"),
    ]


DEFAULT_CATALOG_URL = (
    "https://raw.githubusercontent.com/bronza10a/unified-tool-launcher/gh-pages/catalog.json"
)


@dataclass
class AppSettings:
    active_theme_id: str = "soft_dark"
    custom_theme: dict[str, Any] = field(default_factory=dict)
    start_minimized_to_tray: bool = False
    minimize_to_tray_on_close: bool = False
    autostart_windows: bool = False
    poll_interval_ms: int = 1500
    categories: list[CategoryItem] = field(default_factory=default_categories)
    catalog_url: str = DEFAULT_CATALOG_URL
    catalog_cache_ttl_min: int = 20
    github_check_interval_min: int = 30
    glass_enabled: bool = False
    glass_opacity: float = 0.78
    start_maximized: bool = False
    # v2.0 offline settings
    language: str = "ru"
    log_level: str = "INFO"
    hotkey_enabled: bool = True
    global_hotkey: str = "Ctrl+Alt+Space"
    notify_on_complete: bool = True
    notify_on_net_drop: bool = True
    notify_low_disk_gb: int = 10
    recent_files: list[str] = field(default_factory=list)
    disabled_sections: list[str] = field(default_factory=list)
    check_launcher_updates_on_start: bool = True
    sidebar_cat_height: int = 200

    def is_section_enabled(self, section_id: str) -> bool:
        if section_id == "settings":
            return True
        return section_id not in self.disabled_sections

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AppSettings:
        try:
            poll = int(data.get("poll_interval_ms") or 1500)
        except (TypeError, ValueError):
            poll = 1500
        poll = max(500, min(15000, poll))
        try:
            gh_interval = max(0, min(1440, int(data.get("github_check_interval_min", 30))))
        except (TypeError, ValueError):
            gh_interval = 30
        try:
            ttl_min = max(15, min(30, int(data.get("catalog_cache_ttl_min", 20))))
        except (TypeError, ValueError):
            ttl_min = 20
        catalog_url = str(data.get("catalog_url") or "").strip() or DEFAULT_CATALOG_URL
        try:
            glass_op = float(data.get("glass_opacity", 0.78))
        except (TypeError, ValueError):
            glass_op = 0.78
        glass_op = max(0.35, min(0.98, glass_op))
        try:
            low_disk = max(1, min(500, int(data.get("notify_low_disk_gb", 10))))
        except (TypeError, ValueError):
            low_disk = 10
        try:
            sidebar_cat_h = max(72, min(800, int(data.get("sidebar_cat_height", 200))))
        except (TypeError, ValueError):
            sidebar_cat_h = 200
        lang = str(data.get("language") or "ru").lower()
        if lang not in ("ru", "en"):
            lang = "ru"
        log_lvl = str(data.get("log_level") or "INFO").upper()
        if log_lvl not in ("DEBUG", "INFO", "WARNING", "ERROR"):
            log_lvl = "INFO"
        custom = data.get("custom_theme")
        if not isinstance(custom, dict):
            custom = {}
        raw_cats = data.get("categories")
        categories: list[CategoryItem] = []
        if isinstance(raw_cats, list):
            seen_ids: set[str] = set()
            for entry in raw_cats:
                if not isinstance(entry, dict):
                    continue
                item = CategoryItem.from_dict(entry)
                if item.id == "all" or item.id in seen_ids:
                    continue
                seen_ids.add(item.id)
                categories.append(item)
        if not categories:
            categories = default_categories()
        raw_recent = data.get("recent_files") or []
        recent = [str(x) for x in raw_recent if isinstance(x, str) and x.strip()][:25]
        raw_disabled = data.get("disabled_sections")
        disabled_sections: list[str] = []
        if isinstance(raw_disabled, list):
            seen_sec: set[str] = set()
            valid_sec = set(TOGGLEABLE_SECTION_IDS)
            for item in raw_disabled:
                sec = str(item or "").strip()
                if sec in valid_sec and sec not in seen_sec:
                    seen_sec.add(sec)
                    disabled_sections.append(sec)
        return cls(
            active_theme_id=str(data.get("active_theme_id") or "soft_dark"),
            custom_theme=custom,
            start_minimized_to_tray=bool(data.get("start_minimized_to_tray", False)),
            minimize_to_tray_on_close=bool(data.get("minimize_to_tray_on_close", False)),
            autostart_windows=bool(data.get("autostart_windows", False)),
            poll_interval_ms=poll,
            categories=categories,
            catalog_url=catalog_url,
            catalog_cache_ttl_min=ttl_min,
            github_check_interval_min=gh_interval,
            glass_enabled=bool(data.get("glass_enabled", False)),
            glass_opacity=glass_op,
            start_maximized=bool(data.get("start_maximized", False)),
            language=lang,
            log_level=log_lvl,
            hotkey_enabled=bool(data.get("hotkey_enabled", True)),
            global_hotkey=str(data.get("global_hotkey") or "Ctrl+Alt+Space"),
            notify_on_complete=bool(data.get("notify_on_complete", True)),
            notify_on_net_drop=bool(data.get("notify_on_net_drop", True)),
            notify_low_disk_gb=low_disk,
            recent_files=recent,
            disabled_sections=disabled_sections,
            check_launcher_updates_on_start=bool(data.get("check_launcher_updates_on_start", True)),
            sidebar_cat_height=sidebar_cat_h,
        )


@dataclass
class ThemeConfig:
    id: str = "soft_dark"
    name: str = "Soft Dark"
    is_builtin: bool = False
    bg_window: str = "#16181D"
    bg_sidebar: str = "#1D2028"
    bg_card: str = "#232732"
    bg_card_hover: str = "#2A2F3D"
    bg_input: str = "#1A1D24"
    border_color: str = "#323846"
    text_primary: str = "#E6E9F0"
    text_secondary: str = "#949DAE"
    accent: str = "#6C8CFF"
    status_running: str = "#34D399"
    status_stopped: str = "#6B7280"
    status_error: str = "#F87171"
    status_pending: str = "#FBBF24"
    border_radius: int = 14
    glow_intensity: float = 0.45
    glow_blur_radius: int = 22

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ThemeConfig:
        radius = max(0, min(28, int(data.get("border_radius", 14))))
        glow = max(0.0, min(1.0, float(data.get("glow_intensity", 0.45))))
        blur = max(0, min(48, int(data.get("glow_blur_radius", 22))))
        return cls(
            id=str(data.get("id") or new_id("theme")),
            name=str(data.get("name") or "Custom Theme"),
            is_builtin=bool(data.get("is_builtin", False)),
            bg_window=str(data.get("bg_window") or "#16181D"),
            bg_sidebar=str(data.get("bg_sidebar") or "#1D2028"),
            bg_card=str(data.get("bg_card") or "#232732"),
            bg_card_hover=str(data.get("bg_card_hover") or "#2A2F3D"),
            bg_input=str(data.get("bg_input") or "#1A1D24"),
            border_color=str(data.get("border_color") or "#323846"),
            text_primary=str(data.get("text_primary") or "#E6E9F0"),
            text_secondary=str(data.get("text_secondary") or "#949DAE"),
            accent=str(data.get("accent") or "#6C8CFF"),
            status_running=str(data.get("status_running") or "#34D399"),
            status_stopped=str(data.get("status_stopped") or "#6B7280"),
            status_error=str(data.get("status_error") or "#F87171"),
            status_pending=str(data.get("status_pending") or "#FBBF24"),
            border_radius=radius,
            glow_intensity=glow,
            glow_blur_radius=blur,
        )
