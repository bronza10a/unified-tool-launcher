"""Windows Autostart Manager: HKCU/HKLM Run, Startup folders, Scheduled Tasks, Services with rollback."""

from __future__ import annotations

import csv
import io
import os
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import psutil

from src.action_journal import get_action_journal
from src.paths import get_backups_dir
from src.storage import atomic_write_json, read_json_safe
from src.task_runner import run_subprocess_safe
from src.win_utils import is_admin, is_windows, run_elevated, run_elevated_powershell

_DISABLED_STORE = "startup_disabled.json"


@dataclass
class StartupItem:
    id: str
    name: str
    source: str  # "HKCU Run" | "HKLM Run" | "HKLM Run (32)" | "Startup (User)" | "Startup (All)" | "Task" | "Service"
    command: str
    enabled: bool
    requires_admin: bool
    meta: dict[str, Any]


def _disabled_store_path() -> Path:
    return get_backups_dir() / _DISABLED_STORE


def _load_disabled_backup() -> dict[str, dict[str, Any]]:
    raw = read_json_safe(_disabled_store_path(), {})
    return raw if isinstance(raw, dict) else {}


def _save_disabled_backup(data: dict[str, dict[str, Any]]) -> None:
    atomic_write_json(_disabled_store_path(), data)


def _startup_files_backup_dir() -> Path:
    d = get_backups_dir() / "startup_files"
    d.mkdir(parents=True, exist_ok=True)
    return d


def list_startup_items(*, include_system_tasks: bool = False, include_services: bool = True) -> list[StartupItem]:
    items: list[StartupItem] = []
    if not is_windows():
        return items

    import winreg

    disabled_map = _load_disabled_backup()

    # 1. Registry Run keys (HKCU + HKLM + WOW6432Node)
    reg_specs = [
        ("HKCU Run", winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", False, "HKCU"),
        ("HKLM Run", winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run", True, "HKLM"),
        ("HKLM Run (32)", winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run", True, "HKLM"),
    ]
    seen_ids: set[str] = set()
    for src_label, root_hive, subkey, need_admin, hive_name in reg_specs:
        try:
            with winreg.OpenKey(root_hive, subkey, 0, winreg.KEY_READ) as key:
                idx = 0
                while True:
                    try:
                        val_name, val_data, _ = winreg.EnumValue(key, idx)
                        idx += 1
                    except OSError:
                        break
                    item_id = f"reg:{hive_name}:{subkey}:{val_name}"
                    seen_ids.add(item_id)
                    items.append(
                        StartupItem(
                            id=item_id,
                            name=str(val_name),
                            source=src_label,
                            command=str(val_data),
                            enabled=True,
                            requires_admin=need_admin,
                            meta={"kind": "reg", "hive": hive_name, "subkey": subkey, "value_name": str(val_name), "command": str(val_data)},
                        )
                    )
        except OSError:
            pass

    # Add disabled registry items from backup so user can re-enable them
    for item_id, meta in disabled_map.items():
        if item_id in seen_ids or meta.get("kind") != "reg":
            continue
        hive_name = str(meta.get("hive") or "HKCU")
        src_label = "HKCU Run" if hive_name == "HKCU" else ("HKLM Run (32)" if "WOW6432" in str(meta.get("subkey")) else "HKLM Run")
        items.append(
            StartupItem(
                id=item_id,
                name=str(meta.get("value_name") or item_id),
                source=src_label,
                command=str(meta.get("command") or ""),
                enabled=False,
                requires_admin=(hive_name == "HKLM"),
                meta=dict(meta),
            )
        )

    # 2. Startup folders
    folder_specs = [
        ("Startup (User)", Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup", False),
        ("Startup (All)", Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs\Startup", True),
    ]
    for src_label, folder, need_admin in folder_specs:
        if folder.is_dir():
            for entry in folder.iterdir():
                if not entry.is_file() or entry.name.lower() == "desktop.ini":
                    continue
                item_id = f"file:{entry}"
                seen_ids.add(item_id)
                items.append(
                    StartupItem(
                        id=item_id,
                        name=entry.stem,
                        source=src_label,
                        command=str(entry),
                        enabled=True,
                        requires_admin=need_admin,
                        meta={"kind": "file", "orig_path": str(entry), "source": src_label, "requires_admin": need_admin},
                    )
                )

    for item_id, meta in disabled_map.items():
        if item_id in seen_ids or meta.get("kind") != "file":
            continue
        bak_path = Path(str(meta.get("backup_path") or ""))
        if bak_path.exists():
            items.append(
                StartupItem(
                    id=item_id,
                    name=Path(str(meta.get("orig_path") or bak_path)).stem,
                    source=str(meta.get("source") or "Startup"),
                    command=str(meta.get("orig_path") or ""),
                    enabled=False,
                    requires_admin=bool(meta.get("requires_admin", False)),
                    meta=dict(meta),
                )
            )

    # 3. Scheduled Tasks (non-blocking subprocess with timeout)
    try:
        res = run_subprocess_safe(["schtasks", "/Query", "/FO", "CSV", "/NH"], timeout=12.0, encoding="cp866")
        if res.returncode == 0 and res.stdout:
            reader = csv.reader(io.StringIO(res.stdout))
            for row in reader:
                if len(row) < 3:
                    continue
                tn = row[0].strip()
                status = row[2].strip().lower()
                if not tn:
                    continue
                if not include_system_tasks and tn.lower().startswith("\\microsoft\\windows\\"):
                    continue
                enabled = "disabled" not in status and "отключ" not in status
                items.append(
                    StartupItem(
                        id=f"task:{tn}",
                        name=tn.split("\\")[-1],
                        source="Планировщик",
                        command=tn,
                        enabled=enabled,
                        requires_admin=True,
                        meta={"kind": "task", "task_name": tn},
                    )
                )
    except Exception:
        pass

    # 4. Auto-start Windows services (third-party / non-system subset)
    if include_services:
        try:
            for svc in psutil.win_service_iter():
                try:
                    info = svc.as_dict()
                    st = str(info.get("start_type") or "").lower()
                    if st not in ("automatic", "manual"):
                        continue
                    binpath = str(info.get("binpath") or "")
                    if "windows\\system32" in binpath.lower() and not include_system_tasks:
                        continue
                    if st == "automatic" or include_system_tasks:
                        items.append(
                            StartupItem(
                                id=f"svc:{info.get('name')}",
                                name=str(info.get("display_name") or info.get("name")),
                                source="Служба",
                                command=str(info.get("name") or ""),
                                enabled=(st == "automatic"),
                                requires_admin=True,
                                meta={"kind": "service", "service_name": str(info.get("name") or "")},
                            )
                        )
                except Exception:
                    continue
        except Exception:
            pass

    items.sort(key=lambda it: (it.source, it.name.lower()))
    return items


def set_startup_enabled(item: StartupItem, enable: bool, *, log_action: bool = True) -> tuple[bool, str]:
    if not is_windows():
        return False, "Поддерживается только в Windows."
    kind = str(item.meta.get("kind") or "")
    disabled_map = _load_disabled_backup()

    ok = False
    msg = ""

    if kind == "reg":
        import winreg

        hive_name = str(item.meta.get("hive") or "HKCU")
        subkey = str(item.meta.get("subkey") or r"Software\Microsoft\Windows\CurrentVersion\Run")
        val_name = str(item.meta.get("value_name") or item.name)
        cmd = str(item.meta.get("command") or item.command)
        try:
            if hive_name == "HKCU" or is_admin():
                root_hive = winreg.HKEY_CURRENT_USER if hive_name == "HKCU" else winreg.HKEY_LOCAL_MACHINE
                with winreg.CreateKeyEx(root_hive, subkey, 0, winreg.KEY_SET_VALUE) as key:
                    if enable:
                        winreg.SetValueEx(key, val_name, 0, winreg.REG_SZ, cmd)
                    else:
                        try:
                            winreg.DeleteValue(key, val_name)
                        except FileNotFoundError:
                            pass
                ok = True
                msg = f"{'Включено' if enable else 'Отключено'}: {val_name}"
            else:
                esc_sub = subkey.replace("'", "''")
                esc_name = val_name.replace("'", "''")
                esc_cmd = cmd.replace("'", "''")
                if enable:
                    ps = f"New-ItemProperty -Path 'HKLM:\\{esc_sub}' -Name '{esc_name}' -Value '{esc_cmd}' -PropertyType String -Force | Out-Null"
                else:
                    ps = f"Remove-ItemProperty -Path 'HKLM:\\{esc_sub}' -Name '{esc_name}' -ErrorAction SilentlyContinue"
                ok, msg = run_elevated_powershell(ps, timeout=20.0)
        except OSError as exc:
            ok, msg = False, str(exc)

        if ok:
            if enable:
                disabled_map.pop(item.id, None)
            else:
                disabled_map[item.id] = dict(item.meta)
            _save_disabled_backup(disabled_map)

    elif kind == "file":
        orig = Path(str(item.meta.get("orig_path") or item.command))
        bak_dir = _startup_files_backup_dir()
        bak_path = Path(str(item.meta.get("backup_path") or (bak_dir / orig.name)))
        try:
            if enable:
                if bak_path.exists():
                    orig.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(bak_path), str(orig))
                    disabled_map.pop(item.id, None)
                    _save_disabled_backup(disabled_map)
                    ok, msg = True, f"Восстановлен ярлык {orig.name}"
                else:
                    ok, msg = False, "Резервная копия файла не найдена."
            else:
                if orig.exists():
                    shutil.move(str(orig), str(bak_path))
                    meta_copy = dict(item.meta)
                    meta_copy["backup_path"] = str(bak_path)
                    disabled_map[item.id] = meta_copy
                    _save_disabled_backup(disabled_map)
                    ok, msg = True, f"Отключён ярлык {orig.name}"
                else:
                    ok, msg = False, "Файл не найден."
        except OSError as exc:
            ok, msg = False, f"Ошибка доступа (возможно нужен UAC): {exc}"

    elif kind == "task":
        tn = str(item.meta.get("task_name") or item.command)
        flag = "/ENABLE" if enable else "/DISABLE"
        params = f'/Change /TN "{tn}" {flag}'
        if is_admin():
            res = run_subprocess_safe(["schtasks", "/Change", "/TN", tn, flag], timeout=12.0, encoding="cp866")
            ok = res.returncode == 0
            msg = res.stderr.strip() or res.stdout.strip() or ("Готово" if ok else "Ошибка")
        else:
            ok, _code, msg = run_elevated("schtasks.exe", params, show_window=False, wait=True, timeout=20.0)

    elif kind == "service":
        svc = str(item.meta.get("service_name") or item.command).replace("'", "''")
        target = "Automatic" if enable else "Manual"
        ps = f"Set-Service -Name '{svc}' -StartupType {target}"
        ok, msg = run_elevated_powershell(ps, timeout=20.0)
    else:
        return False, "Неизвестный тип элемента автозагрузки."

    if ok and log_action:
        get_action_journal().log(
            "startup_toggle",
            f"Автозагрузка ({'вкл' if enable else 'выкл'}): {item.name}",
            f"Источник: {item.source}",
            undo_kind="startup_toggle",
            undo_payload={"item": asdict(item), "restore_enabled": not enable},
        )
    return ok, msg
