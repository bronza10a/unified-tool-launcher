"""Offline self-updater for the single-file .exe with SHA-256 verification and .bak rollback."""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import threading
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from src.action_journal import get_action_journal
from src.paths import get_data_dir, is_frozen
from src.version import APP_VERSION
from src.win_utils import clean_child_env

LAUNCHER_GITHUB_OWNER = "bronza10a"
LAUNCHER_GITHUB_REPO = "unified-tool-launcher"
LAUNCHER_GITHUB_REPO_URL = f"https://github.com/{LAUNCHER_GITHUB_OWNER}/{LAUNCHER_GITHUB_REPO}"
LAUNCHER_EXE_ASSET_NAME = "UnifiedToolLauncher.exe"
LAUNCHER_SUMS_ASSET_NAME = "SHA256SUMS.txt"


@dataclass
class LauncherUpdateCheckResult:
    update_available: bool
    current_version: str
    latest_version: str = ""
    release: Any = None
    exe_asset: Any = None
    expected_sha256: str = ""
    etag: str = ""
    not_modified: bool = False
    error: str = ""


def _split_version_tag(version_str: str) -> tuple[str, bool]:
    raw = str(version_str or "").strip()
    if raw.startswith(("v", "V")):
        raw = raw[1:].strip()
    core = raw.split("+", 1)[0]
    has_prerelease = "-" in core
    if has_prerelease:
        core = core.split("-", 1)[0]
    return core, has_prerelease


def _core_version_tuple(core: str) -> tuple[int, ...]:
    nums = [int(n) for n in re.findall(r"\d+", core)]
    if not nums:
        return (0, 0, 0, 0)
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums[:4])


def is_newer_launcher_version(remote_tag: str, current_version: str = APP_VERSION) -> bool:
    """Return True only when remote_tag represents a strictly newer launcher version."""
    remote_core, remote_pre = _split_version_tag(remote_tag)
    if not re.search(r"\d", remote_core):
        return False
    cur_core, cur_pre = _split_version_tag(current_version)
    r_tup = _core_version_tuple(remote_core)
    c_tup = _core_version_tuple(cur_core)
    if r_tup != c_tup:
        return r_tup > c_tup
    return bool(cur_pre and not remote_pre)


def pick_launcher_exe_asset(release: Any) -> Any:
    """Select UnifiedToolLauncher.exe (or fallback first .exe asset) from a GitHubRelease."""
    assets = list(getattr(release, "assets", None) or [])
    if not assets:
        return None
    for asset in assets:
        if getattr(asset, "is_source_zipball", False):
            continue
        if str(getattr(asset, "name", "") or "").lower() == LAUNCHER_EXE_ASSET_NAME.lower():
            return asset
    for asset in assets:
        if getattr(asset, "is_source_zipball", False):
            continue
        if str(getattr(asset, "name", "") or "").lower().endswith(".exe"):
            return asset
    return None


def _parse_sha256_for_asset(text: str, asset_name: str) -> str:
    if not text:
        return ""
    target = re.escape(asset_name) if asset_name else r"UnifiedToolLauncher\.exe"
    m = re.search(rf"([0-9a-fA-F]{{64}})\s+\*?`?{target}", text, flags=re.IGNORECASE)
    if m:
        return m.group(1).lower()
    if asset_name:
        return ""
    return ""


def extract_launcher_expected_sha256(release: Any, exe_asset: Any, client: Any = None) -> str:
    """Resolve expected SHA-256 for the launcher binary from asset digest, release notes, or SHA256SUMS.txt."""
    if release is None:
        return ""
    asset_name = str(getattr(exe_asset, "name", "") or LAUNCHER_EXE_ASSET_NAME)
    asset_sha = str(getattr(exe_asset, "sha256", "") or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{64}", asset_sha):
        return asset_sha

    body = str(getattr(release, "body", "") or "")
    from_body = _parse_sha256_for_asset(body, asset_name)
    if from_body:
        return from_body

    if client is None:
        return ""

    sums_asset = next(
        (
            a
            for a in (getattr(release, "assets", None) or [])
            if not getattr(a, "is_source_zipball", False)
            and str(getattr(a, "name", "") or "").lower() == LAUNCHER_SUMS_ASSET_NAME.lower()
            and int(getattr(a, "size", 0) or 0) <= 65536
        ),
        None,
    )
    if sums_asset is None:
        return ""

    try:
        with tempfile.TemporaryDirectory(prefix="utl_sums_") as tmp:
            sums_path = Path(tmp) / LAUNCHER_SUMS_ASSET_NAME
            client.download_file(
                sums_asset.download_url,
                sums_path,
                expected_size=int(getattr(sums_asset, "size", 0) or 0),
                expected_sha256=str(getattr(sums_asset, "sha256", "") or ""),
            )
            content = sums_path.read_text(encoding="utf-8", errors="replace")
            found = _parse_sha256_for_asset(content, asset_name)
            if found:
                return found
            lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
            if len(lines) == 1:
                m = re.match(r"^([0-9a-fA-F]{64})(?:\s|$)", lines[0])
                if m:
                    return m.group(1).lower()
    except Exception:
        return ""
    return ""


def check_launcher_github_update(
    client: Any,
    current_version: str = APP_VERSION,
    etag: str = "",
) -> LauncherUpdateCheckResult:
    """Check GitHub Releases of bronza10a/unified-tool-launcher for a newer stable launcher build."""
    try:
        releases, new_etag, not_modified = client.fetch_releases(
            LAUNCHER_GITHUB_OWNER,
            LAUNCHER_GITHUB_REPO,
            etag=etag,
        )
        if not_modified:
            return LauncherUpdateCheckResult(
                update_available=False,
                current_version=current_version,
                etag=new_etag,
                not_modified=True,
            )
        eligible = [
            r
            for r in (releases or [])
            if not getattr(r, "prerelease", False) and not getattr(r, "is_tag_fallback", False)
        ]
        if not eligible:
            return LauncherUpdateCheckResult(
                update_available=False,
                current_version=current_version,
                etag=new_etag,
            )
        latest = eligible[0]
        latest_tag = str(getattr(latest, "tag_name", "") or "").strip()
        newer = is_newer_launcher_version(latest_tag, current_version)
        exe_asset = pick_launcher_exe_asset(latest)
        sha = extract_launcher_expected_sha256(latest, exe_asset, client=None)
        return LauncherUpdateCheckResult(
            update_available=newer,
            current_version=current_version,
            latest_version=latest_tag,
            release=latest,
            exe_asset=exe_asset,
            expected_sha256=sha,
            etag=new_etag,
        )
    except Exception as exc:
        return LauncherUpdateCheckResult(
            update_available=False,
            current_version=current_version,
            etag=etag,
            error=str(exc),
        )


def download_launcher_github_update(
    release: Any,
    exe_asset: Any,
    client: Any,
    dest_dir: Path | None = None,
    expected_sha256: str = "",
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[bool, Path | None, UpdateBinaryInfo | None, str]:
    """Download a launcher release .exe from GitHub and verify SHA-256 and PE integrity."""
    if release is None or exe_asset is None:
        return False, None, None, "В релизе не найден файл UnifiedToolLauncher.exe."

    sha = (expected_sha256 or "").strip().lower()
    if not sha:
        sha = extract_launcher_expected_sha256(release, exe_asset, client=client)

    target_dir = Path(dest_dir) if dest_dir is not None else (get_data_dir() / "updates")
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        target_dir = Path(tempfile.gettempdir()) / "utl_updates"
        target_dir.mkdir(parents=True, exist_ok=True)

    raw_tag = str(getattr(release, "tag_name", "") or "latest")
    safe_tag = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_tag).strip("._") or "latest"
    dest_path = target_dir / f"UnifiedToolLauncher_{safe_tag}.exe"

    try:
        client.download_file(
            exe_asset.download_url,
            dest_path,
            expected_size=int(getattr(exe_asset, "size", 0) or 0),
            expected_sha256=sha,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
    except Exception as exc:
        dest_path.unlink(missing_ok=True)
        return False, None, None, str(exc)

    info = inspect_update_binary(dest_path)
    if not info.pe_valid:
        dest_path.unlink(missing_ok=True)
        return False, None, info, info.error or "Некорректный PE-файл."
    if sha and info.sha256.lower() != sha.lower():
        dest_path.unlink(missing_ok=True)
        return False, None, info, "Проверка целостности SHA-256 не пройдена."
    return True, dest_path, info, ""


@dataclass
class UpdateBinaryInfo:
    path: Path
    size_bytes: int
    sha256: str
    pe_valid: bool
    file_version: str
    error: str = ""


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def read_pe_file_version(path: Path) -> str:
    """Read VS_FIXEDFILEINFO FileVersion using WinAPI version.dll (no external packages)."""
    if sys.platform != "win32" or not path.exists():
        return ""
    try:
        version_dll = ctypes.windll.version
        version_dll.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        version_dll.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        version_dll.GetFileVersionInfoW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        version_dll.GetFileVersionInfoW.restype = wintypes.BOOL
        version_dll.VerQueryValueW.argtypes = [
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(wintypes.UINT),
        ]
        version_dll.VerQueryValueW.restype = wintypes.BOOL

        dummy = wintypes.DWORD(0)
        size = int(version_dll.GetFileVersionInfoSizeW(str(path), ctypes.byref(dummy)))
        if size <= 0:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not version_dll.GetFileVersionInfoW(str(path), 0, size, buf):
            return ""
        lp_buf = ctypes.c_void_p()
        cb_len = wintypes.UINT(0)
        if not version_dll.VerQueryValueW(buf, "\\", ctypes.byref(lp_buf), ctypes.byref(cb_len)):
            return ""
        if cb_len.value < 52 or not lp_buf.value:
            return ""

        class _VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", wintypes.DWORD),
                ("dwStrucVersion", wintypes.DWORD),
                ("dwFileVersionMS", wintypes.DWORD),
                ("dwFileVersionLS", wintypes.DWORD),
            ]

        info = _VS_FIXEDFILEINFO.from_address(lp_buf.value)
        if info.dwSignature != 0xFEEF04BD:
            return ""
        major = (info.dwFileVersionMS >> 16) & 0xFFFF
        minor = info.dwFileVersionMS & 0xFFFF
        build = (info.dwFileVersionLS >> 16) & 0xFFFF
        rev = info.dwFileVersionLS & 0xFFFF
        return f"{major}.{minor}.{build}.{rev}"
    except Exception:
        return ""


def inspect_update_binary(exe_path: Path | str) -> UpdateBinaryInfo:
    p = Path(exe_path)
    if not p.exists() or not p.is_file():
        return UpdateBinaryInfo(p, 0, "", False, "", error="Файл не найден.")
    try:
        size = p.stat().st_size
        with open(p, "rb") as fh:
            header = fh.read(2)
        pe_valid = header == b"MZ" and size > 1024
        if not pe_valid:
            return UpdateBinaryInfo(p, size, "", False, "", error="Файл не является корректным Windows PE (.exe).")
        sha = compute_file_sha256(p)
        ver = read_pe_file_version(p)
        return UpdateBinaryInfo(p, size, sha, True, ver)
    except OSError as exc:
        return UpdateBinaryInfo(p, 0, "", False, "", error=str(exc))


def get_current_exe_backup_path() -> Path | None:
    if not is_frozen():
        return None
    cur = Path(sys.executable).resolve()
    bak = cur.with_name(f"{cur.name}.bak")
    return bak if bak.exists() else None


def launch_offline_self_update(new_exe_path: Path | str, *, is_rollback: bool = False) -> tuple[bool, str]:
    """Schedule replacement of the running .exe via temp .cmd after this process exits."""
    if not is_frozen():
        return (
            False,
            "Подмена исполняемого файла доступна только в собранном UnifiedToolLauncher.exe (сейчас запуск из исходников).",
        )
    src = Path(new_exe_path).resolve()
    dst = Path(sys.executable).resolve()
    bak = dst.with_name(f"{dst.name}.bak")
    if not src.exists():
        return False, "Файл обновления не найден."

    pid = os.getpid()
    fd, cmd_path_str = tempfile.mkstemp(prefix="utl_self_update_", suffix=".cmd")
    os.close(fd)
    cmd_path = Path(cmd_path_str)

    if is_rollback:
        script = f"""@echo off
chcp 65001 >nul
:waitloop
tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul
if not errorlevel 1 (
    timeout /t 1 /nobreak >nul
    goto waitloop
)
copy /Y "{src}" "{dst}.new" >nul
if errorlevel 1 exit /b 1
move /Y "{dst}.new" "{dst}" >nul
set "_PYI_APPLICATION_HOME_DIR="
set "_PYI_ARCHIVE_FILE="
set "_PYI_PARENT_PROCESS_LEVEL="
set "_PYI_SPLASH_IPC="
set "QT_PLUGIN_PATH="
start "" "{dst}"
del "%~f0" >nul 2>&1
"""
    else:
        script = f"""@echo off
chcp 65001 >nul
:waitloop
tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul
if not errorlevel 1 (
    timeout /t 1 /nobreak >nul
    goto waitloop
)
copy /Y "{dst}" "{bak}" >nul
copy /Y "{src}" "{dst}.new" >nul
if errorlevel 1 (
    del "{dst}.new" >nul 2>&1
    exit /b 1
)
move /Y "{dst}.new" "{dst}" >nul
set "_PYI_APPLICATION_HOME_DIR="
set "_PYI_ARCHIVE_FILE="
set "_PYI_PARENT_PROCESS_LEVEL="
set "_PYI_SPLASH_IPC="
set "QT_PLUGIN_PATH="
start "" "{dst}"
del "%~f0" >nul 2>&1
"""

    try:
        cmd_path.write_text(script, encoding="utf-8")
        get_action_journal().log(
            "self_update_rollback" if is_rollback else "self_update",
            "Откат лаунчера из .bak" if is_rollback else f"Офлайн-обновление лаунчера (из {APP_VERSION})",
            f"Источник: {src.name}",
            undo_kind="" if is_rollback else "self_update_bak",
            undo_payload={} if is_rollback else {"bak_path": str(bak)},
        )
        subprocess.Popen(
            ["cmd.exe", "/c", str(cmd_path)],
            env=clean_child_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        return True, "Обновление запущено. Приложение сейчас перезапустится."
    except Exception as exc:
        cmd_path.unlink(missing_ok=True)
        return False, f"Ошибка запуска обновления: {exc}"
