"""Path helpers for portable data\\ mode (next to .exe) with UTL_DATA_DIR override and PyInstaller support."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

from src.version import APP_NAME

_CACHED_DATA_DIR: Path | None = None
_PORTABLE_EXISTED_AT_STARTUP: bool | None = None
_DATA_SUBDIRS = ("themes", "logs", "backups", "scripts", "cache", "disk_sweep", "net_doctor")
_CUSTOM_PATH_FILENAME = "utl_data_path.txt"


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_app_dir() -> Path:
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_portable_data_dir() -> Path:
    return get_app_dir() / "data"


def get_appdata_data_dir() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home())
    return Path(appdata) / APP_NAME


def get_local_appdata_dir() -> Path:
    local_appdata = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    return Path(local_appdata) / APP_NAME


def get_updates_dir() -> Path:
    updates_dir = get_local_appdata_dir() / "updates"
    updates_dir.mkdir(parents=True, exist_ok=True)
    return updates_dir


def get_update_logs_dir() -> Path:
    logs_dir = get_local_appdata_dir() / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    return logs_dir


def _win_known_folder(folder_id: str) -> Path | None:
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        guid = _GUID()
        if ole32.CLSIDFromString(folder_id, ctypes.byref(guid)) != 0:
            return None
        psz_path = ctypes.c_wchar_p()
        if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(psz_path)) != 0:
            return None
        try:
            if psz_path.value:
                return Path(psz_path.value)
        finally:
            ole32.CoTaskMemFree(psz_path)
    except Exception:
        return None
    return None


def _is_same_or_under(path: Path, root: Path) -> bool:
    try:
        p = path.resolve()
        r = root.resolve()
    except OSError:
        p = Path(os.path.normcase(os.path.abspath(str(path))))
        r = Path(os.path.normcase(os.path.abspath(str(root))))
    try:
        p.relative_to(r)
        return True
    except ValueError:
        return False


def _is_non_portable_location(app_dir: Path) -> bool:
    """Return True for Desktop, Downloads, Program Files, or Windows directories.

    Prevents silently creating a data\\ folder on the Desktop, in Downloads, or inside
    protected OS directories when running the portable executable there.
    """
    candidates_exact: list[Path] = []
    candidates_under: list[Path] = []

    userprofile = os.environ.get("USERPROFILE", "").strip()
    if userprofile:
        up = Path(userprofile)
        candidates_exact.extend([up / "Desktop", up / "Downloads"])
    for env_key in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        od = os.environ.get(env_key, "").strip()
        if od:
            candidates_exact.append(Path(od) / "Desktop")
    home = Path.home()
    candidates_exact.extend([home / "Desktop", home / "Downloads"])

    for fid in (
        "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",  # FOLDERID_Desktop
        "{374DE290-123F-4565-9164-39C4925E467B}",  # FOLDERID_Downloads
    ):
        kf = _win_known_folder(fid)
        if kf is not None:
            candidates_exact.append(kf)

    try:
        resolved_app = app_dir.resolve()
    except OSError:
        resolved_app = Path(os.path.normcase(os.path.abspath(str(app_dir))))

    for root in candidates_exact:
        try:
            if resolved_app == root.resolve():
                return True
        except OSError:
            if os.path.normcase(str(resolved_app)) == os.path.normcase(str(root)):
                return True

    for env_key in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "SystemRoot", "WINDIR"):
        val = os.environ.get(env_key, "").strip()
        if val:
            candidates_under.append(Path(val))
    for root in candidates_under:
        if _is_same_or_under(resolved_app, root):
            return True

    return False


def _pointer_candidates() -> list[Path]:
    return [
        get_app_dir() / _CUSTOM_PATH_FILENAME,
        get_appdata_data_dir() / _CUSTOM_PATH_FILENAME,
    ]


def read_custom_data_dir() -> Path | None:
    """Read a user-selected custom data directory path from utl_data_path.txt if configured."""
    for pointer in _pointer_candidates():
        try:
            if pointer.is_file():
                raw = pointer.read_text(encoding="utf-8", errors="ignore").strip().strip('"')
                if raw:
                    p = Path(raw)
                    if p.is_absolute():
                        return p
        except OSError:
            continue
    return None


def set_custom_data_dir(target: Path | str | None) -> tuple[bool, str]:
    """Persist (or clear when None) a custom data directory path and reset the cache."""
    global _CACHED_DATA_DIR
    if target is None or not str(target).strip():
        for pointer in _pointer_candidates():
            try:
                pointer.unlink(missing_ok=True)
            except OSError:
                pass
        _CACHED_DATA_DIR = None
        return True, "Пользовательский путь сброшен."

    dest = Path(target).expanduser().resolve()
    if not _is_writable_dir(dest):
        return False, f"Папка недоступна для записи:\n{dest}"
    for sub in _DATA_SUBDIRS:
        (dest / sub).mkdir(parents=True, exist_ok=True)

    saved = False
    for pointer in _pointer_candidates():
        try:
            pointer.parent.mkdir(parents=True, exist_ok=True)
            pointer.write_text(str(dest), encoding="utf-8")
            saved = True
            break
        except OSError:
            continue
    if not saved:
        return False, "Не удалось сохранить файл указателя пути данных."
    _CACHED_DATA_DIR = dest
    return True, f"Папка данных установлена:\n{dest}"


def record_startup_portable_state() -> bool:
    """Snapshot whether portable data\\ existed next to the launcher before initialization."""
    global _PORTABLE_EXISTED_AT_STARTUP
    if _PORTABLE_EXISTED_AT_STARTUP is None:
        _PORTABLE_EXISTED_AT_STARTUP = get_portable_data_dir().is_dir()
    return _PORTABLE_EXISTED_AT_STARTUP


def reset_data_dir_cache() -> None:
    global _CACHED_DATA_DIR
    _CACHED_DATA_DIR = None


def get_resource_path(relative: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", get_app_dir()))
    return base / relative


def _is_writable_dir(path: Path) -> bool:
    try:
        if path.is_dir():
            probe = path / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return True
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _can_create_in_dir(parent: Path) -> bool:
    try:
        if not parent.is_dir():
            return False
        probe = parent / ".utl_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def get_data_dir() -> Path:
    """Return active data directory (UTL_DATA_DIR -> custom path -> portable data\\ -> %APPDATA%).

    Automatically creates portable data\\ (with all required subdirs) next to the executable
    when located in a regular writable folder. Skips auto-creation on the Desktop, in Downloads,
    or inside protected OS folders (Program Files / Windows), falling back to %APPDATA% instead.
    """
    override = os.environ.get("UTL_DATA_DIR", "").strip()
    if override:
        data_dir = Path(override)
        for sub in _DATA_SUBDIRS:
            (data_dir / sub).mkdir(parents=True, exist_ok=True)
        return data_dir

    global _CACHED_DATA_DIR
    if _CACHED_DATA_DIR is not None:
        return _CACHED_DATA_DIR

    record_startup_portable_state()

    custom_dir = read_custom_data_dir()
    if custom_dir is not None and _is_writable_dir(custom_dir):
        data_dir = custom_dir
    else:
        app_dir = get_app_dir()
        portable_dir = get_portable_data_dir()
        if portable_dir.is_dir() and _is_writable_dir(portable_dir):
            data_dir = portable_dir
        elif not is_frozen() and _is_writable_dir(portable_dir):
            data_dir = portable_dir
        elif not _is_non_portable_location(app_dir) and _is_writable_dir(portable_dir):
            data_dir = portable_dir
        else:
            data_dir = get_appdata_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)

    for sub in _DATA_SUBDIRS:
        (data_dir / sub).mkdir(parents=True, exist_ok=True)
    _CACHED_DATA_DIR = data_dir
    return data_dir


def ensure_startup_dirs(data_dir: Path | None = None) -> Path:
    """Ensure active data\\ subdirectories and LocalAppData updates/logs directories exist."""
    base = data_dir if data_dir is not None else get_data_dir()
    for sub in _DATA_SUBDIRS:
        (base / sub).mkdir(parents=True, exist_ok=True)
    try:
        get_updates_dir()
        get_update_logs_dir()
    except OSError:
        pass
    return base


def copy_user_data(src_dir: Path, dst_dir: Path) -> int:
    """Copy configs and themes from src_dir to dst_dir without overwriting newer existing files."""
    if not src_dir.is_dir() or src_dir.resolve() == dst_dir.resolve():
        return 0
    copied = 0
    for fname in ("tools.json", "settings.json", "profiles.json", "scheduler.json"):
        src_f = src_dir / fname
        dst_f = dst_dir / fname
        if src_f.is_file() and not dst_f.exists():
            try:
                dst_f.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_f, dst_f)
                copied += 1
            except OSError:
                pass
    src_themes = src_dir / "themes"
    dst_themes = dst_dir / "themes"
    if src_themes.is_dir():
        dst_themes.mkdir(parents=True, exist_ok=True)
        for tf in src_themes.glob("*.json"):
            dst_tf = dst_themes / tf.name
            if not dst_tf.exists():
                try:
                    shutil.copy2(tf, dst_tf)
                    copied += 1
                except OSError:
                    pass
    return copied


def create_portable_data_dir(*, migrate_from: Path | None = None) -> tuple[bool, str, Path]:
    """Create portable data\\ next to the launcher, clear custom pointer, and optionally copy configs."""
    global _CACHED_DATA_DIR
    portable = get_portable_data_dir()
    if not _is_writable_dir(portable):
        return False, f"Не удалось создать папку data\\ (нет прав на запись в {get_app_dir()}).", portable
    for sub in _DATA_SUBDIRS:
        (portable / sub).mkdir(parents=True, exist_ok=True)
    for pointer in _pointer_candidates():
        try:
            pointer.unlink(missing_ok=True)
        except OSError:
            pass
    copied = 0
    if migrate_from is not None:
        copied = copy_user_data(migrate_from, portable)
    _CACHED_DATA_DIR = portable
    extra = f" (перенесено файлов: {copied})" if copied > 0 else ""
    return True, f"Портативная папка data\\ создана рядом с лаунчером{extra}:\n{portable}", portable


def get_data_dir_info() -> dict[str, Any]:
    """Return structured status of current, portable, custom, and AppData directories."""
    cur = get_data_dir()
    portable = get_portable_data_dir()
    appdata = get_appdata_data_dir()
    custom = read_custom_data_dir()
    env_override = os.environ.get("UTL_DATA_DIR", "").strip()
    if env_override:
        mode = "env"
    elif custom is not None and cur.resolve() == custom.resolve():
        mode = "custom"
    elif cur.resolve() == portable.resolve():
        mode = "portable"
    else:
        mode = "appdata"
    return {
        "current_dir": cur,
        "portable_dir": portable,
        "appdata_dir": appdata,
        "custom_dir": custom,
        "portable_exists": portable.is_dir(),
        "portable_existed_at_startup": bool(_PORTABLE_EXISTED_AT_STARTUP),
        "portable_writable": _can_create_in_dir(get_app_dir()),
        "mode": mode,
    }


def get_themes_dir(data_dir: Path | None = None) -> Path:
    base = data_dir if data_dir is not None else get_data_dir()
    themes_dir = base / "themes"
    themes_dir.mkdir(parents=True, exist_ok=True)
    return themes_dir


def get_logs_dir(data_dir: Path | None = None) -> Path:
    base = data_dir if data_dir is not None else get_data_dir()
    logs_dir = base / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    return logs_dir


def get_backups_dir(data_dir: Path | None = None) -> Path:
    base = data_dir if data_dir is not None else get_data_dir()
    backups_dir = base / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    return backups_dir


def get_scripts_dir(data_dir: Path | None = None) -> Path:
    base = data_dir if data_dir is not None else get_data_dir()
    scripts_dir = base / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    return scripts_dir


def get_temp_dir(data_dir: Path | None = None) -> Path:
    base = data_dir if data_dir is not None else get_data_dir()
    tmp_dir = base / "temp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    return tmp_dir


def get_apps_dir(data_dir: Path | None = None) -> Path:
    base = data_dir if data_dir is not None else get_data_dir()
    apps_dir = base / "apps"
    apps_dir.mkdir(parents=True, exist_ok=True)
    return apps_dir


def get_cache_dir(data_dir: Path | None = None) -> Path:
    base = data_dir if data_dir is not None else get_data_dir()
    cache_dir = base / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def get_tools_path(data_dir: Path | None = None) -> Path:
    return (data_dir if data_dir is not None else get_data_dir()) / "tools.json"


def get_profiles_path(data_dir: Path | None = None) -> Path:
    return (data_dir if data_dir is not None else get_data_dir()) / "profiles.json"


def get_settings_path(data_dir: Path | None = None) -> Path:
    return (data_dir if data_dir is not None else get_data_dir()) / "settings.json"


def get_scheduler_path(data_dir: Path | None = None) -> Path:
    return (data_dir if data_dir is not None else get_data_dir()) / "scheduler.json"


def get_actions_journal_path(data_dir: Path | None = None) -> Path:
    return get_logs_dir(data_dir) / "actions.jsonl"


def get_app_log_path(data_dir: Path | None = None) -> Path:
    return get_logs_dir(data_dir) / "app.log"


def get_errors_log_path(data_dir: Path | None = None) -> Path:
    return get_logs_dir(data_dir) / "errors.log"
