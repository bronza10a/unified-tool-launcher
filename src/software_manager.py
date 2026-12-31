"""Installed Software Manager: Registry Uninstall enumeration, leftover scan (to DiskSweep quarantine), optional winget."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from src.action_journal import get_action_journal
from src.disk_sweep.quarantine import QuarantineManager
from src.disk_sweep.safety import SafetyGuard
from src.disk_sweep.storage import DiskSweepStorage
from src.task_runner import run_subprocess_safe
from src.win_utils import clean_child_env, is_windows


@dataclass
class InstalledProgram:
    name: str
    version: str
    publisher: str
    install_date: str
    size_kb: int
    install_location: str
    uninstall_string: str
    scope: str  # "HKLM" | "HKLM (32)" | "HKCU"

    @property
    def formatted_size(self) -> str:
        if self.size_kb <= 0:
            return "—"
        if self.size_kb >= 1024 * 1024:
            return f"{self.size_kb / (1024 * 1024):.1f} ГБ"
        if self.size_kb >= 1024:
            return f"{self.size_kb / 1024:.1f} МБ"
        return f"{self.size_kb} КБ"


def list_installed_programs() -> list[InstalledProgram]:
    if not is_windows():
        return []
    import winreg

    specs = [
        ("HKLM", winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        ("HKLM (32)", winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        ("HKCU", winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    programs: list[InstalledProgram] = []
    seen: set[tuple[str, str]] = set()

    for scope, root_hive, subkey in specs:
        try:
            with winreg.OpenKey(root_hive, subkey, 0, winreg.KEY_READ) as key:
                idx = 0
                while True:
                    try:
                        child_name = winreg.EnumKey(key, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(key, child_name, 0, winreg.KEY_READ) as sub:
                            def _val(vname: str) -> str:
                                try:
                                    v, _ = winreg.QueryValueEx(sub, vname)
                                    return str(v).strip()
                                except OSError:
                                    return ""

                            name = _val("DisplayName")
                            if not name:
                                continue
                            # Skip system components/updates unless they have an uninstall string
                            sys_comp = _val("SystemComponent")
                            uninstall = _val("UninstallString")
                            if sys_comp == "1" or not uninstall:
                                continue
                            version = _val("DisplayVersion")
                            key_pair = (name.lower(), version.lower())
                            if key_pair in seen:
                                continue
                            seen.add(key_pair)
                            size_raw = _val("EstimatedSize")
                            try:
                                size_kb = int(size_raw) if size_raw else 0
                            except ValueError:
                                size_kb = 0
                            programs.append(
                                InstalledProgram(
                                    name=name,
                                    version=version,
                                    publisher=_val("Publisher"),
                                    install_date=_val("InstallDate"),
                                    size_kb=size_kb,
                                    install_location=_val("InstallLocation"),
                                    uninstall_string=uninstall,
                                    scope=scope,
                                )
                            )
                    except OSError:
                        continue
        except OSError:
            continue

    programs.sort(key=lambda p: p.name.lower())
    return programs


def launch_uninstaller(program: InstalledProgram) -> tuple[bool, str]:
    cmd = (program.uninstall_string or "").strip()
    if not cmd:
        return False, "Строка удаления не указана."
    try:
        subprocess.Popen(
            cmd,
            shell=True,
            cwd=str(Path.home()),
            env=clean_child_env(),
            close_fds=True,
        )
        get_action_journal().log(
            "software_uninstall",
            f"Запущено удаление: {program.name}",
            f"{program.version} ({program.publisher})",
        )
        return True, f"Запущен штатный деинсталлятор «{program.name}»."
    except Exception as exc:
        return False, str(exc)


def _norm_token(text: str) -> str:
    return re.sub(r"[^a-z0-9а-яё]+", "", text.lower())


def find_leftover_folders(query_name: str, *, active_names: set[str] | None = None) -> list[dict[str, object]]:
    """Search AppData/LocalAppData/ProgramData/Program Files for leftover folders matching query_name."""
    token = _norm_token(query_name)
    if len(token) < 3:
        return []

    roots = [
        os.environ.get("APPDATA", ""),
        os.environ.get("LOCALAPPDATA", ""),
        os.environ.get("PROGRAMDATA", ""),
        os.environ.get("PROGRAMFILES", ""),
        os.environ.get("PROGRAMFILES(X86)", ""),
    ]
    protected_tokens = {"microsoft", "windows", "system", "commonfiles", "google", "packages", "temp", "cache"}
    if token in protected_tokens:
        return []

    storage = DiskSweepStorage()
    safety = SafetyGuard(storage.base_dir)
    found: list[dict[str, object]] = []
    seen_paths: set[str] = set()

    active_tokens = {_norm_token(n) for n in (active_names or set()) if _norm_token(n)}

    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        try:
            with os.scandir(root) as it:
                for entry in it:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    etok = _norm_token(entry.name)
                    if len(etok) < 3 or etok in protected_tokens:
                        continue
                    if token not in etok and etok not in token:
                        continue
                    # Skip if matching another currently installed program
                    if any(at == etok and at != token for at in active_tokens):
                        continue
                    low = entry.path.lower()
                    if low in seen_paths:
                        continue
                    check = safety.evaluate(entry.path, allow_elevated_system_subpaths=False)
                    if check.is_blocked:
                        continue
                    seen_paths.add(low)
                    size = 0
                    count = 0
                    stack = [entry.path]
                    while stack and count < 4000:
                        cur = stack.pop()
                        try:
                            with os.scandir(cur) as sub:
                                for s in sub:
                                    if s.is_file(follow_symlinks=False):
                                        size += s.stat(follow_symlinks=False).st_size
                                        count += 1
                                    elif s.is_dir(follow_symlinks=False):
                                        stack.append(s.path)
                        except OSError:
                            continue
                    found.append({"path": entry.path, "size_bytes": size, "files": count})
        except OSError:
            continue

    found.sort(key=lambda x: int(x["size_bytes"]), reverse=True)
    return found


def quarantine_leftovers(paths: list[str]) -> tuple[int, str, str]:
    """Move leftover folders strictly into DiskSweep quarantine (recoverable!)."""
    storage = DiskSweepStorage()
    safety = SafetyGuard(storage.base_dir)
    qm = QuarantineManager(storage.quarantine_dir, safety)
    from src.disk_sweep.models import ScanItem

    items = [ScanItem(path=p, is_directory=os.path.isdir(p), size_bytes=0) for p in paths if os.path.exists(p)]
    if not items:
        return 0, "", "Нет существующих папок для карантина."
    session = qm.create_session("software-leftovers")
    moved = 0
    errors: list[str] = []
    for it in items:
        res = qm.move_item_to_quarantine(session, it)
        if res.success:
            moved += 1
        else:
            errors.append(res.message)
    qm.finalize_session(session)
    if moved > 0:
        get_action_journal().log(
            "quarantine_leftovers",
            f"Остатки программ перемещены в карантин ({moved})",
            f"Сессия: {session.session_id}",
            undo_kind="quarantine_session",
            undo_payload={"session_id": session.session_id},
        )
    msg = f"Перемещено в карантин: {moved}."
    if errors:
        msg += "\nОшибки: " + "; ".join(errors[:4])
    return moved, session.session_id, msg


def is_winget_available() -> bool:
    return shutil.which("winget") is not None


def winget_upgrade_all(cancel_event=None) -> tuple[bool, str]:
    if not is_winget_available():
        return False, "winget не установлен в системе."
    res = run_subprocess_safe(
        [
            "winget", "upgrade", "--all", "--silent", "--disable-interactivity",
            "--accept-source-agreements", "--accept-package-agreements",
        ],
        timeout=300.0,
        cancel_event=cancel_event,
        encoding="utf-8",
    )
    combined = (res.stdout or res.stderr or "").strip()
    low = combined.lower()
    no_upgrade = (
        res.returncode == -1978335189  # 0x8A15002B APPINSTALLER_CLI_ERROR_NO_APPLICABLE_INSTALLER / no upgrade
        or "no applicable upgrade" in low
        or "no installed package found matching" in low
        or "не найдено доступных обновлений" in low
        or "обновления не найдены" in low
    )
    ok = res.returncode == 0 or no_upgrade
    msg = "Все установленные пакеты актуальны." if (no_upgrade and res.returncode != 0) else combined[-1500:]
    get_action_journal().log(
        "winget_upgrade_all",
        "winget upgrade --all",
        msg[:300],
        status="ok" if ok else "error",
    )
    return ok, msg


def winget_install_batch(package_ids: list[str], cancel_event=None) -> tuple[bool, str]:
    if not is_winget_available():
        return False, "winget не установлен в системе."
    clean = [p.strip() for p in package_ids if p.strip()]
    if not clean:
        return False, "Не указаны ID пакетов."
    logs: list[str] = []
    all_ok = True
    for pid in clean:
        res = run_subprocess_safe(
            [
                "winget", "install", "--id", pid, "-e", "--silent", "--disable-interactivity",
                "--accept-source-agreements", "--accept-package-agreements",
            ],
            timeout=180.0,
            cancel_event=cancel_event,
            encoding="utf-8",
        )
        ok = res.returncode == 0
        all_ok = all_ok and ok
        logs.append(f"{pid}: {'OK' if ok else 'ERR'}")
    get_action_journal().log("winget_install", f"Установка через winget ({len(clean)})", ", ".join(logs))
    return all_ok, "\n".join(logs)
