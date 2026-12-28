"""Atomic JSON storage with .bak backups, corruption recovery, and default recreation."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any

from src.logger import get_logger
from src.models import AppSettings, ProfileItem, ThemeConfig, ToolItem
from src.paths import (
    get_profiles_path,
    get_settings_path,
    get_themes_dir,
    get_tools_path,
)

_log = get_logger("storage")


def _backup_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.bak")


def _is_valid_json_file(path: Path) -> bool:
    try:
        json.loads(path.read_text(encoding="utf-8"))
        return True
    except (OSError, json.JSONDecodeError, ValueError):
        return False


def atomic_write_json(path: Path, payload: Any, make_backup: bool = True) -> None:
    """Atomically write JSON via temp file + os.replace, preserving last valid file as .bak."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if make_backup and path.exists() and _is_valid_json_file(path):
        bak = _backup_path(path)
        try:
            shutil.copy2(path, bak)
        except OSError:
            pass

    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.stem}_", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def read_json_safe(
    path: Path,
    default: Any,
    repair_on_corrupt: bool = False,
) -> Any:
    """Read JSON safely.

    If the primary file is corrupt, tries restoring from <file>.bak.
    When repair_on_corrupt=True and no valid backup exists, recreates the default file.
    """
    if not path.exists():
        if repair_on_corrupt and default is not None:
            try:
                atomic_write_json(path, default, make_backup=False)
            except OSError:
                pass
        return default
    try:
        text = path.read_text(encoding="utf-8")
        return json.loads(text)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        _log.warning("Corrupted JSON at %s (%s); attempting recovery.", path, exc)
        bak = _backup_path(path)
        if bak.exists():
            try:
                bak_text = bak.read_text(encoding="utf-8")
                data = json.loads(bak_text)
                if repair_on_corrupt:
                    try:
                        atomic_write_json(path, data, make_backup=False)
                        _log.info("Recovered %s from backup %s", path, bak)
                    except OSError:
                        pass
                return data
            except (OSError, json.JSONDecodeError, ValueError):
                _log.warning("Backup %s is also corrupted.", bak)
        if repair_on_corrupt and default is not None:
            try:
                atomic_write_json(path, default, make_backup=False)
                _log.info("Recreated default JSON at %s", path)
            except OSError:
                pass
        return default


def load_tools(path: Path | None = None) -> list[ToolItem]:
    target = path if path is not None else get_tools_path()
    raw = read_json_safe(target, [], repair_on_corrupt=False)
    if not isinstance(raw, list):
        return []
    tools: list[ToolItem] = []
    for entry in raw:
        if isinstance(entry, dict):
            try:
                tools.append(ToolItem.from_dict(entry))
            except Exception:
                continue
    return tools


def save_tools(tools: list[ToolItem], path: Path | None = None) -> None:
    target = path if path is not None else get_tools_path()
    atomic_write_json(target, [t.to_dict() for t in tools])


def load_profiles(path: Path | None = None) -> list[ProfileItem]:
    target = path if path is not None else get_profiles_path()
    raw = read_json_safe(target, [], repair_on_corrupt=False)
    if not isinstance(raw, list):
        return []
    profiles: list[ProfileItem] = []
    for entry in raw:
        if isinstance(entry, dict):
            try:
                profiles.append(ProfileItem.from_dict(entry))
            except Exception:
                continue
    return profiles


def save_profiles(profiles: list[ProfileItem], path: Path | None = None) -> None:
    target = path if path is not None else get_profiles_path()
    atomic_write_json(target, [p.to_dict() for p in profiles])


def load_settings(path: Path | None = None) -> AppSettings:
    target = path if path is not None else get_settings_path()
    raw = read_json_safe(target, {}, repair_on_corrupt=False)
    if not isinstance(raw, dict):
        return AppSettings()
    try:
        return AppSettings.from_dict(raw)
    except Exception:
        return AppSettings()


def save_settings(settings: AppSettings, path: Path | None = None) -> None:
    target = path if path is not None else get_settings_path()
    atomic_write_json(target, settings.to_dict())


def ensure_default_configs() -> None:
    """Create valid default tools.json, profiles.json, and settings.json if missing or broken."""
    tools_p = get_tools_path()
    if not tools_p.exists() or not isinstance(read_json_safe(tools_p, None), list):
        recovered = read_json_safe(tools_p, [], repair_on_corrupt=True)
        if not isinstance(recovered, list):
            atomic_write_json(tools_p, [], make_backup=False)

    prof_p = get_profiles_path()
    if not prof_p.exists() or not isinstance(read_json_safe(prof_p, None), list):
        recovered = read_json_safe(prof_p, [], repair_on_corrupt=True)
        if not isinstance(recovered, list):
            atomic_write_json(prof_p, [], make_backup=False)

    set_p = get_settings_path()
    if not set_p.exists() or not isinstance(read_json_safe(set_p, None), dict):
        recovered = read_json_safe(set_p, AppSettings().to_dict(), repair_on_corrupt=True)
        if not isinstance(recovered, dict):
            atomic_write_json(set_p, AppSettings().to_dict(), make_backup=False)


def save_theme_file(theme: ThemeConfig, themes_dir: Path | None = None) -> Path:
    folder = themes_dir if themes_dir is not None else get_themes_dir()
    safe_id = "".join(c for c in theme.id if c.isalnum() or c in ("_", "-")) or "custom"
    target = folder / f"{safe_id}.json"
    atomic_write_json(target, theme.to_dict())
    return target


def load_theme_files(themes_dir: Path | None = None) -> list[ThemeConfig]:
    folder = themes_dir if themes_dir is not None else get_themes_dir()
    themes: list[ThemeConfig] = []
    if not folder.exists():
        return themes
    for item in sorted(folder.glob("*.json")):
        raw = read_json_safe(item, None, repair_on_corrupt=False)
        if isinstance(raw, dict):
            try:
                themes.append(ThemeConfig.from_dict(raw))
            except Exception as exc:
                _log.warning("Skipping invalid theme file %s: %s", item, exc)
                continue
    return themes
