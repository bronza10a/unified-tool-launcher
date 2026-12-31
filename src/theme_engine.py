"""Theme engine with 5 built-in presets, JSON import/export, and dynamic QSS generation."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

from src.models import ThemeConfig
from src.paths import get_themes_dir
from src.storage import atomic_write_json, load_theme_files, read_json_safe, save_theme_file

BUILTIN_THEMES: list[ThemeConfig] = [
    ThemeConfig(
        id="precision_dark",
        name="Precision Dark",
        is_builtin=True,
        bg_window="#0D1016",
        bg_sidebar="#090B10",
        bg_card="#141821",
        bg_card_hover="#1A1F2B",
        bg_input="#0C0F14",
        border_color="#202634",
        text_primary="#F3F5F9",
        text_secondary="#8A94A6",
        accent="#6E8BFF",
        status_running="#34D399",
        status_stopped="#525B6E",
        status_error="#F87171",
        status_pending="#FBBF24",
        border_radius=12,
        glow_intensity=0.28,
        glow_blur_radius=16,
    ),
    ThemeConfig(
        id="soft_dark",
        name="Soft Dark",
        is_builtin=True,
        bg_window="#16181D",
        bg_sidebar="#1D2028",
        bg_card="#232732",
        bg_card_hover="#2A2F3D",
        bg_input="#1A1D24",
        border_color="#323846",
        text_primary="#E6E9F0",
        text_secondary="#949DAE",
        accent="#6C8CFF",
        status_running="#34D399",
        status_stopped="#6B7280",
        status_error="#F87171",
        status_pending="#FBBF24",
        border_radius=14,
        glow_intensity=0.45,
        glow_blur_radius=22,
    ),
    ThemeConfig(
        id="light_minimal",
        name="Light Minimal",
        is_builtin=True,
        bg_window="#F3F5F8",
        bg_sidebar="#E9EDF2",
        bg_card="#FFFFFF",
        bg_card_hover="#F7F9FC",
        bg_input="#F1F4F8",
        border_color="#D3DAE5",
        text_primary="#1E2430",
        text_secondary="#5D6778",
        accent="#3B6EF5",
        status_running="#16A34A",
        status_stopped="#94A3B8",
        status_error="#DC2626",
        status_pending="#D97706",
        border_radius=14,
        glow_intensity=0.28,
        glow_blur_radius=18,
    ),
    ThemeConfig(
        id="neon_cyberpunk",
        name="Neon / Cyberpunk",
        is_builtin=True,
        bg_window="#0B0E17",
        bg_sidebar="#101526",
        bg_card="#151C33",
        bg_card_hover="#1D2645",
        bg_input="#0D1220",
        border_color="#28355E",
        text_primary="#EDF2FF",
        text_secondary="#8FA3C8",
        accent="#00E5FF",
        status_running="#00F5D4",
        status_stopped="#5C6B8A",
        status_error="#FF2E63",
        status_pending="#FFB703",
        border_radius=12,
        glow_intensity=0.85,
        glow_blur_radius=32,
    ),
    ThemeConfig(
        id="pastel_cozy",
        name="Pastel / Cozy",
        is_builtin=True,
        bg_window="#252130",
        bg_sidebar="#2C273A",
        bg_card="#352F44",
        bg_card_hover="#3E3750",
        bg_input="#282334",
        border_color="#4B435F",
        text_primary="#F4EEF8",
        text_secondary="#BDB2CC",
        accent="#C4B5FD",
        status_running="#99E2C8",
        status_stopped="#9C92AD",
        status_error="#F9B4AB",
        status_pending="#FDE2A7",
        border_radius=18,
        glow_intensity=0.38,
        glow_blur_radius=24,
    ),
    ThemeConfig(
        id="high_contrast",
        name="High Contrast",
        is_builtin=True,
        bg_window="#000000",
        bg_sidebar="#0A0A0A",
        bg_card="#111111",
        bg_card_hover="#1F1F1F",
        bg_input="#000000",
        border_color="#FFFFFF",
        text_primary="#FFFFFF",
        text_secondary="#E5E7EB",
        accent="#FFFF00",
        status_running="#00FF66",
        status_stopped="#A3A3A3",
        status_error="#FF3333",
        status_pending="#FFD600",
        border_radius=6,
        glow_intensity=0.55,
        glow_blur_radius=16,
    ),
]


def _hex_to_rgba(hex_color: str, alpha: float) -> str:
    h = hex_color.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) != 6:
        return f"rgba(108, 140, 255, {alpha:.2f})"
    r = int(h[0:2], 16)
    g = int(h[2:4], 16)
    b = int(h[4:6], 16)
    return f"rgba({r}, {g}, {b}, {alpha:.2f})"


def _is_light(hex_color: str) -> bool:
    h = hex_color.strip().lstrip("#")
    if len(h) != 6:
        return False
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return (0.299 * r + 0.587 * g + 0.114 * b) > 155


def ensure_builtin_themes(themes_dir: Path | None = None) -> None:
    folder = themes_dir if themes_dir is not None else get_themes_dir()
    for preset in BUILTIN_THEMES:
        target = folder / f"{preset.id}.json"
        if not target.exists():
            save_theme_file(preset, folder)


class ThemeEngine:
    def __init__(self, themes_dir: Path | None = None) -> None:
        self.themes_dir = themes_dir if themes_dir is not None else get_themes_dir()
        ensure_builtin_themes(self.themes_dir)
        self._themes: dict[str, ThemeConfig] = {}
        self.reload()

    def reload(self) -> None:
        self._themes = {t.id: deepcopy(t) for t in BUILTIN_THEMES}
        for loaded in load_theme_files(self.themes_dir):
            if loaded.id in self._themes and self._themes[loaded.id].is_builtin:
                # Keep built-in metadata stable while allowing preset file reads
                loaded.is_builtin = True
            self._themes[loaded.id] = loaded

    def list_themes(self) -> list[ThemeConfig]:
        builtin_order = {t.id: i for i, t in enumerate(BUILTIN_THEMES)}
        items = list(self._themes.values())
        items.sort(key=lambda t: (0 if t.is_builtin else 1, builtin_order.get(t.id, 99), t.name.lower()))
        return items

    def get_theme(self, theme_id: str) -> ThemeConfig:
        if theme_id in self._themes:
            return deepcopy(self._themes[theme_id])
        return deepcopy(BUILTIN_THEMES[0])

    def apply_overrides(self, base: ThemeConfig, overrides: dict[str, Any]) -> ThemeConfig:
        data = base.to_dict()
        for key, value in overrides.items():
            if key in data and key not in ("id", "is_builtin") and value is not None:
                data[key] = value
        return ThemeConfig.from_dict(data)

    def save_custom_theme(self, theme: ThemeConfig) -> Path:
        theme.is_builtin = False
        path = save_theme_file(theme, self.themes_dir)
        self._themes[theme.id] = deepcopy(theme)
        return path

    def delete_custom_theme(self, theme_id: str) -> bool:
        builtin_ids = {t.id for t in BUILTIN_THEMES}
        theme = self._themes.get(theme_id)
        if theme is None or theme.is_builtin or theme_id in builtin_ids:
            return False

        safe_id = "".join(c for c in theme_id if c.isalnum() or c in ("_", "-")) or "custom"
        direct_path = self.themes_dir / f"{safe_id}.json"
        if direct_path.exists():
            try:
                direct_path.unlink(missing_ok=True)
            except OSError:
                pass

        if self.themes_dir.exists():
            for item in self.themes_dir.glob("*.json"):
                raw = read_json_safe(item, None)
                if isinstance(raw, dict) and str(raw.get("id") or "") == theme_id:
                    try:
                        item.unlink(missing_ok=True)
                    except OSError:
                        pass

        self._themes.pop(theme_id, None)
        return True

    def export_theme(self, theme: ThemeConfig, dest_path: str | Path) -> None:
        data = theme.to_dict()
        data["is_builtin"] = False
        atomic_write_json(Path(dest_path), data)

    def import_theme(self, src_path: str | Path) -> ThemeConfig:
        raw = read_json_safe(Path(src_path), None)
        if not isinstance(raw, dict):
            raise ValueError("Файл темы должен содержать корректный JSON-объект.")
        theme = ThemeConfig.from_dict(raw)
        theme.is_builtin = False
        if theme.id in {t.id for t in BUILTIN_THEMES}:
            theme.id = f"{theme.id}_imported"
        self.save_custom_theme(theme)
        return theme


def generate_qss(
    theme: ThemeConfig,
    glass_enabled: bool = False,
    glass_opacity: float = 0.78,
) -> str:
    r = theme.border_radius
    r_sm = max(4, min(r, 10))
    r_btn = max(4, min(r - 2, 12))
    r_card = r
    r_win = max(6, min(r + 2, 18))

    op = max(0.35, min(0.98, float(glass_opacity)))
    if glass_enabled:
        win_bg = _hex_to_rgba(theme.bg_window, op)
        side_bg = _hex_to_rgba(theme.bg_sidebar, min(0.98, op + 0.06))
        card_bg = _hex_to_rgba(theme.bg_card, min(0.96, op + 0.10))
        card_hover_bg = _hex_to_rgba(theme.bg_card_hover, min(0.98, op + 0.14))
        input_bg = _hex_to_rgba(theme.bg_input, min(0.95, op + 0.08))
        is_light_win = _is_light(theme.bg_window)
        menu_bg = _hex_to_rgba(theme.bg_card, min(0.98, max(0.94, op + 0.18)))
        menu_border = _hex_to_rgba("#000000", 0.22) if is_light_win else _hex_to_rgba("#FFFFFF", 0.26)
        popover_bg = menu_bg
        win_border = _hex_to_rgba("#000000", 0.16) if is_light_win else _hex_to_rgba("#FFFFFF", 0.22)
        card_border = _hex_to_rgba("#000000", 0.12) if is_light_win else _hex_to_rgba("#FFFFFF", 0.14)
        border_soft = _hex_to_rgba("#000000", 0.08) if is_light_win else _hex_to_rgba("#FFFFFF", 0.11)
    else:
        win_bg = theme.bg_window
        side_bg = theme.bg_sidebar
        card_bg = theme.bg_card
        card_hover_bg = theme.bg_card_hover
        input_bg = theme.bg_input
        menu_bg = theme.bg_sidebar
        menu_border = theme.border_color
        popover_bg = theme.bg_sidebar
        win_border = theme.border_color
        card_border = theme.border_color
        border_soft = _hex_to_rgba(theme.border_color, 0.7)

    accent_text = "#0B0E17" if _is_light(theme.accent) else "#FFFFFF"
    accent_soft = _hex_to_rgba(theme.accent, 0.16)
    accent_hover = _hex_to_rgba(theme.accent, 0.25)
    error_soft = _hex_to_rgba(theme.status_error, 0.16)
    running_soft = _hex_to_rgba(theme.status_running, 0.16)
    scrollbar_bg = _hex_to_rgba(theme.text_secondary, 0.28)
    scrollbar_hover = _hex_to_rgba(theme.text_secondary, 0.52)

    card_surface = card_bg

    return f"""
/* Base */
QWidget {{
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 13px;
    color: {theme.text_primary};
}}

/* Tooltips */
QToolTip {{
    background-color: {menu_bg};
    color: {theme.text_primary};
    border: 1px solid {menu_border};
    border-radius: 6px;
    padding: 5px 9px;
    font-size: 12px;
}}

/* Outer frameless container */
QFrame#WindowContainer {{
    background-color: {win_bg};
    border: 1px solid {win_border};
    border-radius: {r_win}px;
}}
QFrame#WindowContainer[win_maximized="true"] {{
    border-radius: 0px;
    border: none;
}}

QFrame#TitleBar {{
    background-color: {side_bg};
    border-top-left-radius: {r_win}px;
    border-top-right-radius: {r_win}px;
    border-bottom: 1px solid {border_soft};
}}
QFrame#TitleBar[win_maximized="true"] {{
    border-top-left-radius: 0px;
    border-top-right-radius: 0px;
}}

QLabel#AppTitle {{
    font-size: 13px;
    font-weight: 600;
    color: {theme.text_primary};
}}

QLabel#AdminBadge {{
    background-color: {_hex_to_rgba(theme.accent, 0.18)};
    color: {theme.accent};
    border: 1px solid {_hex_to_rgba(theme.accent, 0.45)};
    border-radius: 6px;
    padding: 2px 7px;
    font-size: 10px;
    font-weight: 700;
}}

QLabel#UpdateBadge {{
    background-color: {_hex_to_rgba(theme.accent, 0.14)};
    color: {theme.accent};
    border: 1px solid {_hex_to_rgba(theme.accent, 0.35)};
    border-radius: 6px;
    padding: 2px 6px;
    font-size: 10px;
    font-weight: 600;
}}
QLabel#UpdateBadge[gh_state="checking"], QLabel#UpdateBadge[gh_state="updating"] {{
    background-color: {_hex_to_rgba(theme.status_pending, 0.22)};
    color: {theme.status_pending};
    border: 1px solid {_hex_to_rgba(theme.status_pending, 0.55)};
    font-weight: 700;
}}
QLabel#UpdateBadge[gh_state="up_to_date"] {{
    background-color: {_hex_to_rgba(theme.status_running, 0.18)};
    color: {theme.status_running};
    border: 1px solid {_hex_to_rgba(theme.status_running, 0.50)};
    font-weight: 700;
}}
QLabel#UpdateBadge[gh_state="update_available"] {{
    background-color: {_hex_to_rgba(theme.status_pending, 0.26)};
    color: {theme.status_pending};
    border: 1px solid {theme.status_pending};
    font-weight: 700;
}}
QLabel#UpdateBadge[gh_state="error"] {{
    background-color: {_hex_to_rgba(theme.status_error, 0.20)};
    color: {theme.status_error};
    border: 1px solid {_hex_to_rgba(theme.status_error, 0.60)};
    font-weight: 700;
}}

QPushButton#WinControlBtn {{
    background-color: transparent;
    border: none;
    border-radius: 6px;
    color: {theme.text_secondary};
    font-size: 14px;
    min-width: 34px;
    min-height: 28px;
}}
QPushButton#WinControlBtn:hover {{
    background-color: {theme.bg_card_hover};
    color: {theme.text_primary};
}}
QPushButton#WinCloseBtn {{
    background-color: transparent;
    border: none;
    border-radius: 6px;
    color: {theme.text_secondary};
    font-size: 14px;
    min-width: 34px;
    min-height: 28px;
}}
QPushButton#WinCloseBtn:hover {{
    background-color: {theme.status_error};
    color: #FFFFFF;
}}

/* Sidebar */
QFrame#Sidebar {{
    background-color: {side_bg};
    border-right: 1px solid {border_soft};
    border-bottom-left-radius: {r_win}px;
}}
QFrame#WindowContainer[win_maximized="true"] QFrame#Sidebar {{
    border-bottom-left-radius: 0px;
}}

QPushButton#SidebarNavBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    padding: 7px 10px;
    text-align: left;
    color: {theme.text_secondary};
    font-size: 12.5px;
    font-weight: 500;
}}
QPushButton#SidebarNavBtn:hover {{
    background-color: {_hex_to_rgba(theme.text_primary, 0.05)};
    color: {theme.text_primary};
}}
QPushButton#SidebarNavBtn[active="true"] {{
    background-color: {accent_soft};
    border: 1px solid {_hex_to_rgba(theme.accent, 0.30)};
    color: {theme.text_primary};
    font-weight: 600;
}}

QPushButton#SidebarHeaderBtn {{
    background-color: transparent;
    border: none;
    border-radius: 6px;
    color: {theme.text_secondary};
    font-size: 13px;
    font-weight: 600;
    min-width: 24px;
    max-width: 24px;
    min-height: 24px;
    max-height: 24px;
    padding: 0px;
}}
QPushButton#SidebarHeaderBtn:hover {{
    background-color: {theme.bg_card_hover};
    color: {theme.text_primary};
}}

QFrame#SidebarDivider {{
    background-color: {border_soft};
    max-height: 1px;
    border: none;
}}

/* Content pages */
QWidget#ContentArea, QWidget#CardsScrollContent, QScrollArea, QStackedWidget {{
    background-color: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background-color: transparent;
}}

QLabel#PageTitle {{
    font-family: "Segoe UI Variable Display", "Bahnschrift", "Segoe UI", sans-serif;
    font-size: 24px;
    font-weight: 700;
    letter-spacing: -0.4px;
    color: {theme.text_primary};
}}

QLabel#PageSubtitle {{
    font-size: 12.5px;
    color: {theme.text_secondary};
}}

QLabel#SectionTitle {{
    font-family: "Segoe UI Variable Display", "Segoe UI", sans-serif;
    font-size: 14px;
    font-weight: 600;
    color: {theme.text_primary};
}}

QPushButton#HeaderGhostBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 5px 9px;
    min-height: 20px;
    font-size: 11.5px;
    font-weight: 500;
    color: {theme.text_secondary};
}}
QPushButton#HeaderGhostBtn:hover {{
    background-color: {_hex_to_rgba(theme.text_primary, 0.06)};
    border-color: {border_soft};
    color: {theme.text_primary};
}}
QPushButton#HeaderGhostBtn:disabled {{
    background-color: transparent;
    border-color: transparent;
    color: {_hex_to_rgba(theme.status_running, 0.85)};
}}

/* Generic panels / cards */
QFrame#PanelCard {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: {r_card}px;
}}

/* Tool Card */
QFrame#ToolCard {{
    background: {card_surface};
    border: 1px solid {card_border};
    border-radius: {r_card}px;
}}
QFrame#ToolCard[hovered="true"] {{
    background-color: {card_hover_bg};
    border: 1px solid {_hex_to_rgba(theme.text_primary, 0.16)};
}}
QFrame#ToolCard[status="running"] {{
    border: 1px solid {_hex_to_rgba(theme.status_running, 0.42)};
}}
QFrame#ToolCard[status="error"] {{
    border: 1px solid {_hex_to_rgba(theme.status_error, 0.48)};
}}
QFrame#ToolCard[status="starting"], QFrame#ToolCard[status="stopping"] {{
    border: 1px solid {_hex_to_rgba(theme.status_pending, 0.48)};
}}

QFrame#ToolIconBox {{
    background-color: transparent;
    border: none;
    border-radius: 10px;
}}

QLabel#ToolCatChip {{
    background-color: {_hex_to_rgba(theme.text_primary, 0.04)};
    border: 1px solid {border_soft};
    border-radius: 5px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 600;
    color: {theme.text_secondary};
}}

QFrame#ToolCardFooter {{
    background-color: transparent;
    border-top: 1px solid {border_soft};
    border-bottom-left-radius: {max(0, r_card - 1)}px;
    border-bottom-right-radius: {max(0, r_card - 1)}px;
}}

/* Tool List Row (List View) */
QFrame#ToolListRow {{
    background-color: {card_bg};
    border: 1px solid {card_border};
    border-radius: {r_sm}px;
}}
QFrame#ToolListRow[hovered="true"] {{
    background-color: {card_hover_bg};
    border: 1px solid {_hex_to_rgba(theme.text_primary, 0.16)};
}}
QFrame#ToolListRow[status="running"] {{
    border: 1px solid {_hex_to_rgba(theme.status_running, 0.50)};
}}
QFrame#ToolListRow[status="error"] {{
    border: 1px solid {_hex_to_rgba(theme.status_error, 0.55)};
}}
QFrame#ToolListRow[status="starting"], QFrame#ToolListRow[status="stopping"] {{
    border: 1px solid {_hex_to_rgba(theme.status_pending, 0.55)};
}}

QPushButton#CardExpandBtn {{
    background-color: transparent;
    border: none;
    border-radius: 6px;
    color: {theme.text_secondary};
    font-size: 12px;
    font-weight: 700;
    min-width: 28px;
    min-height: 24px;
}}
QPushButton#CardExpandBtn:hover {{
    background-color: {theme.bg_card_hover};
    color: {theme.text_primary};
}}

QPushButton#CardUpdateBtn {{
    background-color: {_hex_to_rgba(theme.accent, 0.14)};
    border: 1px solid {_hex_to_rgba(theme.accent, 0.40)};
    border-radius: 7px;
    color: {theme.accent};
    font-size: 11px;
    font-weight: 600;
    padding: 1px 8px;
    min-height: 24px;
    max-height: 26px;
}}
QPushButton#CardUpdateBtn:hover {{
    background-color: {_hex_to_rgba(theme.accent, 0.26)};
    border-color: {theme.accent};
    color: {theme.text_primary};
}}
QPushButton#CardUpdateBtn:disabled {{
    background-color: {_hex_to_rgba(theme.status_pending, 0.14)};
    border-color: {_hex_to_rgba(theme.status_pending, 0.35)};
    color: {theme.status_pending};
}}
QPushButton#CardUpdateBtn[gh_state="checking"], QPushButton#CardUpdateBtn[gh_state="updating"] {{
    background-color: {_hex_to_rgba(theme.status_pending, 0.20)};
    border-color: {_hex_to_rgba(theme.status_pending, 0.55)};
    color: {theme.status_pending};
}}
QPushButton#CardUpdateBtn[gh_state="up_to_date"] {{
    background-color: {_hex_to_rgba(theme.status_running, 0.16)};
    border-color: {_hex_to_rgba(theme.status_running, 0.50)};
    color: {theme.status_running};
}}
QPushButton#CardUpdateBtn[gh_state="up_to_date"]:hover {{
    background-color: {_hex_to_rgba(theme.status_running, 0.28)};
}}
QPushButton#CardUpdateBtn[gh_state="update_available"] {{
    background-color: {_hex_to_rgba(theme.status_pending, 0.26)};
    border-color: {theme.status_pending};
    color: {theme.status_pending};
    font-weight: 700;
}}
QPushButton#CardUpdateBtn[gh_state="update_available"]:hover {{
    background-color: {_hex_to_rgba(theme.status_pending, 0.38)};
}}
QPushButton#CardUpdateBtn[gh_state="error"] {{
    background-color: {_hex_to_rgba(theme.status_error, 0.18)};
    border-color: {_hex_to_rgba(theme.status_error, 0.55)};
    color: {theme.status_error};
}}
QPushButton#CardUpdateBtn[gh_state="error"]:hover {{
    background-color: {_hex_to_rgba(theme.status_error, 0.30)};
}}

QLabel#ToolName {{
    font-family: "Segoe UI Variable Display", "Segoe UI", sans-serif;
    font-size: 14px;
    font-weight: 600;
    color: {theme.text_primary};
}}

QLabel#ToolMeta {{
    font-family: "Cascadia Mono", "Cascadia Code", "Consolas", monospace;
    font-size: 11px;
    color: {theme.text_secondary};
}}

QLabel#ToolStatusText {{
    font-family: "Cascadia Mono", "Cascadia Code", "Consolas", monospace;
    font-size: 11px;
    font-weight: 500;
    color: {theme.text_secondary};
}}

/* Add Tool Card */
QFrame#AddToolCard {{
    background-color: {card_bg};
    border: 2px dashed {card_border};
    border-radius: {r_card}px;
}}
QFrame#AddToolCard:hover {{
    background-color: {card_hover_bg};
    border-color: {theme.accent};
}}

/* Popover dropdown */
QFrame#CardPopover {{
    background-color: {menu_bg};
    border: 1px solid {menu_border};
    border-radius: {r_card}px;
}}

QPushButton#PopoverActionBtn {{
    background-color: transparent;
    border: none;
    border-radius: {r_sm}px;
    padding: 7px 10px;
    text-align: left;
    color: {theme.text_primary};
    font-size: 12px;
    font-weight: 500;
}}
QPushButton#PopoverActionBtn:hover {{
    background-color: {theme.bg_card_hover};
}}
QPushButton#PopoverDangerBtn {{
    background-color: transparent;
    border: none;
    border-radius: {r_sm}px;
    padding: 7px 10px;
    text-align: left;
    color: {theme.status_error};
    font-size: 12px;
    font-weight: 500;
}}
QPushButton#PopoverDangerBtn:hover {{
    background-color: {error_soft};
}}
QPushButton#PopoverPrimaryBtn {{
    background-color: {running_soft};
    border: 1px solid {_hex_to_rgba(theme.status_running, 0.4)};
    border-radius: {r_sm}px;
    padding: 7px 10px;
    text-align: left;
    color: {theme.status_running};
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#PopoverPrimaryBtn:hover {{
    background-color: {_hex_to_rgba(theme.status_running, 0.26)};
}}

/* Buttons */
QPushButton {{
    background-color: {theme.bg_card};
    border: 1px solid {theme.border_color};
    border-radius: {r_btn}px;
    padding: 7px 14px;
    min-height: 20px;
    color: {theme.text_primary};
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {theme.bg_card_hover};
    border-color: {theme.accent};
}}
QPushButton:pressed {{
    background-color: {_hex_to_rgba(theme.accent, 0.22)};
    border-color: {theme.accent};
}}
QPushButton:checked {{
    background-color: {accent_soft};
    border-color: {theme.accent};
    color: {theme.text_primary};
    font-weight: 600;
}}
QPushButton:disabled {{
    background-color: {_hex_to_rgba(theme.bg_card, 0.55)};
    border-color: {_hex_to_rgba(theme.border_color, 0.5)};
    color: {_hex_to_rgba(theme.text_secondary, 0.65)};
}}
QPushButton#AccentBtn {{
    background-color: {theme.accent};
    border: 1px solid {theme.accent};
    color: {accent_text};
    font-weight: 600;
}}
QPushButton#AccentBtn:hover {{
    background-color: {accent_hover};
    color: {theme.text_primary};
    border-color: {theme.accent};
}}
QPushButton#AccentBtn:pressed {{
    background-color: {_hex_to_rgba(theme.accent, 0.72)};
    color: {accent_text};
}}
QPushButton#AccentBtn:disabled {{
    background-color: {_hex_to_rgba(theme.accent, 0.28)};
    border: 1px solid {_hex_to_rgba(theme.accent, 0.35)};
    color: {_hex_to_rgba(theme.text_primary, 0.55)};
}}
QPushButton#DangerBtn {{
    background-color: {error_soft};
    border: 1px solid {_hex_to_rgba(theme.status_error, 0.5)};
    color: {theme.status_error};
    font-weight: 600;
}}
QPushButton#DangerBtn:hover {{
    background-color: {theme.status_error};
    color: #FFFFFF;
}}
QPushButton#DangerBtn:disabled {{
    background-color: {_hex_to_rgba(theme.status_error, 0.08)};
    border: 1px solid {_hex_to_rgba(theme.status_error, 0.25)};
    color: {_hex_to_rgba(theme.status_error, 0.5)};
}}
QPushButton#SuccessBtn {{
    background-color: {running_soft};
    border: 1px solid {_hex_to_rgba(theme.status_running, 0.5)};
    color: {theme.status_running};
    font-weight: 600;
}}
QPushButton#SuccessBtn:hover {{
    background-color: {theme.status_running};
    color: #0B0E17;
}}
QPushButton#SuccessBtn:disabled {{
    background-color: {_hex_to_rgba(theme.status_running, 0.08)};
    border: 1px solid {_hex_to_rgba(theme.status_running, 0.25)};
    color: {_hex_to_rgba(theme.status_running, 0.5)};
}}

/* Inputs */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QComboBox {{
    background-color: {theme.bg_input};
    border: 1px solid {theme.border_color};
    border-radius: {r_sm}px;
    padding: 6px 10px;
    min-height: 22px;
    color: {theme.text_primary};
    selection-background-color: {theme.accent};
    selection-color: {accent_text};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QComboBox:focus {{
    border: 1px solid {theme.accent};
}}
QComboBox {{
    padding: 6px 30px 6px 10px;
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox::down-arrow {{
    image: none;
    width: 0px;
    height: 0px;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid {theme.text_secondary};
}}
QComboBox::down-arrow:hover {{
    border-top-color: {theme.text_primary};
}}
QSpinBox {{
    min-width: 108px;
    padding: 6px 28px 6px 10px;
}}
QSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 22px;
    background-color: {card_bg};
    border-left: 1px solid {card_border};
    border-bottom: 1px solid {border_soft};
    border-top-right-radius: {r_sm}px;
}}
QSpinBox::up-button:hover {{
    background-color: {card_hover_bg};
}}
QSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 22px;
    background-color: {card_bg};
    border-left: 1px solid {card_border};
    border-bottom-right-radius: {r_sm}px;
}}
QSpinBox::down-button:hover {{
    background-color: {card_hover_bg};
}}
QSpinBox::up-arrow {{
    image: none;
    width: 0px;
    height: 0px;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-bottom: 5px solid {theme.text_primary};
}}
QSpinBox::up-arrow:disabled {{
    border-bottom-color: {_hex_to_rgba(theme.text_secondary, 0.5)};
}}
QSpinBox::down-arrow {{
    image: none;
    width: 0px;
    height: 0px;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid {theme.text_primary};
}}
QSpinBox::down-arrow:disabled {{
    border-top-color: {_hex_to_rgba(theme.text_secondary, 0.5)};
}}
QComboBox QAbstractItemView {{
    background-color: {menu_bg};
    border: 1px solid {menu_border};
    color: {theme.text_primary};
    selection-background-color: {accent_soft};
    selection-color: {theme.text_primary};
    outline: none;
}}
QComboBox QAbstractItemView::item {{
    padding: 6px 10px;
    min-height: 22px;
}}

/* CheckBox */
QCheckBox {{
    spacing: 8px;
    color: {theme.text_primary};
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid {theme.border_color};
    background-color: {theme.bg_input};
}}
QCheckBox::indicator:checked {{
    background-color: {theme.accent};
    border-color: {theme.accent};
}}

/* Sliders */
QSlider {{
    min-height: 24px;
}}
QSlider::groove:horizontal {{
    height: 6px;
    background-color: {input_bg};
    border: 1px solid {card_border};
    border-radius: 3px;
}}
QSlider::sub-page:horizontal {{
    background-color: {theme.accent};
    border-radius: 3px;
}}
QSlider::handle:horizontal {{
    background-color: #FFFFFF;
    border: 2px solid {theme.accent};
    width: 16px;
    height: 16px;
    margin: -6px 0;
    border-radius: 9px;
}}
QSlider::handle:horizontal:hover {{
    background-color: {theme.accent};
    border: 2px solid #FFFFFF;
}}
QSlider::handle:horizontal:disabled {{
    background-color: {theme.text_secondary};
    border: 2px solid {theme.border_color};
}}
QSlider::sub-page:horizontal:disabled {{
    background-color: {_hex_to_rgba(theme.text_secondary, 0.4)};
}}

/* Dialogs */
QDialog, QMessageBox {{
    background-color: {theme.bg_window};
    color: {theme.text_primary};
}}

/* ListWidget */
QListWidget {{
    background-color: {theme.bg_input};
    border: 1px solid {theme.border_color};
    border-radius: {r_sm}px;
    padding: 4px;
    outline: none;
}}
QListWidget::item {{
    padding: 6px 8px;
    border-radius: 6px;
}}
QListWidget::item:selected {{
    background-color: {accent_soft};
    color: {theme.text_primary};
}}
QListWidget::item:hover {{
    background-color: {theme.bg_card_hover};
}}

/* TableWidget & TableView */
QTableWidget, QTableView {{
    background-color: {theme.bg_input};
    color: {theme.text_primary};
    alternate-background-color: {_hex_to_rgba(theme.bg_card, 0.55)};
    border: 1px solid {theme.border_color};
    border-radius: {r_sm}px;
    gridline-color: {border_soft};
    outline: none;
    selection-background-color: {accent_soft};
    selection-color: {theme.text_primary};
}}
QTableWidget::item, QTableView::item {{
    padding: 5px 8px;
}}
QTableWidget::item:selected, QTableView::item:selected {{
    background-color: {accent_soft};
    color: {theme.text_primary};
}}
QTableWidget::item:hover, QTableView::item:hover {{
    background-color: {theme.bg_card_hover};
}}
QTableCornerButton::section {{
    background-color: {theme.bg_card};
    border: none;
}}
QHeaderView::section {{
    background-color: {theme.bg_card};
    color: {theme.text_secondary};
    border: none;
    border-bottom: 1px solid {theme.border_color};
    border-right: 1px solid {border_soft};
    padding: 6px 8px;
    font-weight: 600;
}}

/* TreeWidget */
QTreeWidget {{
    background-color: {theme.bg_input};
    border: 1px solid {theme.border_color};
    border-radius: {r_sm}px;
    outline: none;
    selection-background-color: {accent_soft};
    selection-color: {theme.text_primary};
}}
QTreeWidget::item {{
    padding: 4px 6px;
    border-radius: 4px;
}}
QTreeWidget::item:selected {{
    background-color: {accent_soft};
    color: {theme.text_primary};
}}
QTreeWidget::item:hover {{
    background-color: {theme.bg_card_hover};
}}

/* Menu */
QMenu {{
    background-color: {menu_bg};
    border: 1px solid {menu_border};
    border-radius: {r_sm}px;
    padding: 5px;
}}
QMenu::item {{
    padding: 7px 16px;
    border-radius: 6px;
    color: {theme.text_primary};
}}
QMenu::item:selected {{
    background-color: {accent_soft};
    color: {theme.text_primary};
}}
QMenu::separator {{
    height: 1px;
    background-color: {border_soft};
    margin: 5px 8px;
}}
QMenu#StyledPopupMenu {{
    background-color: transparent;
    border: none;
    padding: 6px;
}}

/* Scrollbars */
QScrollBar:vertical {{
    background-color: transparent;
    width: 8px;
    margin: 4px 2px;
}}
QScrollBar::handle:vertical {{
    background-color: {scrollbar_bg};
    border-radius: 4px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background-color: {scrollbar_hover};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}
QScrollBar:horizontal {{
    background-color: transparent;
    height: 8px;
    margin: 2px 4px;
}}
QScrollBar::handle:horizontal {{
    background-color: {scrollbar_bg};
    border-radius: 4px;
    min-width: 28px;
}}
QScrollBar::handle:horizontal:hover {{
    background-color: {scrollbar_hover};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: none;
    width: 0px;
}}

/* Theme preset card */
QFrame#ThemePresetCard {{
    background-color: {card_bg};
    border: 2px solid {card_border};
    border-radius: {r_card}px;
}}
QFrame#ThemePresetCard[selected="true"] {{
    border: 2px solid {theme.accent};
}}
QFrame#ThemePresetCard:hover {{
    background-color: {card_hover_bg};
}}
QPushButton#ThemePresetDeleteBtn {{
    background-color: transparent;
    border: none;
    border-radius: 6px;
    color: {theme.text_secondary};
    font-size: 11px;
    font-weight: 700;
    min-width: 20px;
    max-width: 20px;
    min-height: 20px;
    max-height: 20px;
    padding: 0px;
}}
QPushButton#ThemePresetDeleteBtn:hover {{
    background-color: {error_soft};
    color: {theme.status_error};
}}

/* Settings top section switcher */
QFrame#SettingsTabBar {{
    background-color: {side_bg};
    border: 1px solid {card_border};
    border-radius: {r_card}px;
}}
QPushButton#SettingsSectionBtn {{
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: {r_btn}px;
    padding: 7px 14px;
    color: {theme.text_secondary};
    font-size: 13px;
    font-weight: 500;
}}
QPushButton#SettingsSectionBtn:hover {{
    background-color: {theme.bg_card_hover};
    color: {theme.text_primary};
}}
QPushButton#SettingsSectionBtn[active="true"] {{
    background-color: {accent_soft};
    border: 1px solid {theme.accent};
    color: {theme.text_primary};
    font-weight: 600;
}}

/* Tabs */
QTabWidget::pane {{
    background-color: transparent;
    border: none;
    margin-top: 6px;
}}
QTabBar::tab {{
    background-color: {theme.bg_card};
    color: {theme.text_secondary};
    border: 1px solid {theme.border_color};
    border-radius: {r_sm}px;
    padding: 7px 12px;
    margin-right: 6px;
    margin-bottom: 4px;
    font-size: 12px;
    font-weight: 500;
}}
QTabBar::tab:hover {{
    background-color: {theme.bg_card_hover};
    color: {theme.text_primary};
}}
QTabBar::tab:selected {{
    background-color: {accent_soft};
    border: 1px solid {theme.accent};
    color: {theme.text_primary};
    font-weight: 600;
}}
QTabBar QToolButton {{
    background-color: {theme.bg_card};
    color: {theme.text_primary};
    border: 1px solid {theme.border_color};
    border-radius: 6px;
    padding: 2px 4px;
}}
QTabBar QToolButton:hover {{
    background-color: {theme.bg_card_hover};
    border-color: {theme.accent};
}}

/* ProgressBar */
QProgressBar {{
    background-color: {theme.bg_input};
    border: 1px solid {theme.border_color};
    border-radius: 6px;
    text-align: center;
    color: {theme.text_primary};
    font-size: 11px;
    font-weight: 600;
    min-height: 18px;
    max-height: 20px;
}}
QProgressBar::chunk {{
    background-color: {theme.accent};
    border-radius: 5px;
}}

/* Splitter handles */
QSplitter::handle {{
    background-color: transparent;
}}
QSplitter::handle:vertical {{
    height: 6px;
    margin: 1px 16px;
    border-radius: 3px;
}}
QSplitter::handle:horizontal {{
    width: 6px;
    margin: 16px 1px;
    border-radius: 3px;
}}
QSplitter::handle:hover {{
    background-color: {accent_soft};
}}
QSplitter#SidebarSplitter::handle:vertical {{
    height: 8px;
    margin: 3px 10px;
    background-color: {border_soft};
    border-radius: 2px;
}}
QSplitter#SidebarSplitter::handle:vertical:hover {{
    background-color: {theme.accent};
}}

/* Precision Dark redesign elements */
QLabel#TelemetryPill {{
    font-family: "Cascadia Mono", "Cascadia Code", "Consolas", monospace;
    background-color: {_hex_to_rgba(theme.text_primary, 0.05)};
    border: 1px solid {border_soft};
    border-radius: 999px;
    padding: 3px 9px;
    font-size: 11px;
    font-weight: 600;
    color: {theme.text_secondary};
}}
QLabel#TelemetryPill[active="true"] {{
    background-color: {_hex_to_rgba(theme.status_running, 0.14)};
    border: 1px solid {_hex_to_rgba(theme.status_running, 0.36)};
    color: {theme.status_running};
}}

QFrame#SidebarStatusCard {{
    background-color: transparent;
    border: none;
    border-top: 1px solid {border_soft};
    border-radius: 0px;
}}

QPushButton#SidebarStopAllBtn {{
    background-color: {error_soft};
    border: 1px solid {_hex_to_rgba(theme.status_error, 0.35)};
    border-radius: 6px;
    color: {theme.status_error};
    font-size: 11px;
    font-weight: 600;
    padding: 3px 8px;
    min-height: 18px;
}}
QPushButton#SidebarStopAllBtn:hover {{
    background-color: {_hex_to_rgba(theme.status_error, 0.28)};
    border-color: {theme.status_error};
}}

QPushButton#SidebarMoreBtn {{
    background-color: transparent;
    border: none;
    border-radius: {r_sm}px;
    padding: 6px 14px;
    text-align: left;
    color: {theme.text_secondary};
    font-size: 12px;
    font-weight: 500;
}}
QPushButton#SidebarMoreBtn:hover {{
    background-color: {theme.bg_card_hover};
    color: {theme.text_primary};
}}

QFrame#SegmentedControl {{
    background-color: transparent;
    border: 1px solid {border_soft};
    border-radius: {r_sm}px;
}}
QPushButton#SegmentedBtn {{
    background-color: transparent;
    border: none;
    border-radius: {max(4, r_sm - 3)}px;
    padding: 4px 10px;
    min-height: 20px;
    font-size: 12px;
    font-weight: 500;
    color: {theme.text_secondary};
}}
QPushButton#SegmentedBtn:hover {{
    color: {theme.text_primary};
}}
QPushButton#SegmentedBtn[active="true"] {{
    background-color: {card_hover_bg};
    color: {theme.text_primary};
    font-weight: 600;
}}

QPushButton#FilterPillBtn {{
    background-color: transparent;
    border: 1px solid {border_soft};
    border-radius: {r_sm}px;
    padding: 5px 11px;
    min-height: 20px;
    font-size: 12px;
    font-weight: 500;
    color: {theme.text_secondary};
}}
QPushButton#FilterPillBtn:hover {{
    border-color: {theme.border_color};
    color: {theme.text_primary};
}}
QPushButton#FilterPillBtn:checked {{
    background-color: {running_soft};
    border: 1px solid {_hex_to_rgba(theme.status_running, 0.45)};
    color: {theme.status_running};
    font-weight: 600;
}}

QFrame#EmptyStateCard {{
    background-color: transparent;
    border: 1.5px dashed {card_border};
    border-radius: {r_card}px;
}}

QLabel#PopoverTitle {{
    font-family: "Segoe UI Variable Display", "Segoe UI", sans-serif;
    font-size: 13.5px;
    font-weight: 600;
    color: {theme.text_primary};
}}
QLabel#PopoverSubtitle {{
    font-family: "Cascadia Mono", "Cascadia Code", "Consolas", monospace;
    font-size: 11px;
    color: {theme.text_secondary};
}}
"""
