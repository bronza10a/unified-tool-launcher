"""Safety center: Windows System Restore Point creation and full data\\ ZIP export/import."""

from __future__ import annotations

import json
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from src.action_journal import get_action_journal
from src.paths import get_backups_dir, get_data_dir
from src.win_utils import is_windows, run_elevated_powershell

_EXPORT_EXCLUDE_DIRS = {"quarantine", "temp", "apps"}


def create_system_restore_point(description: str = "Unified Tool Launcher Backup") -> tuple[bool, str]:
    """Create a Windows System Restore Point via elevated PowerShell [UAC]."""
    if not is_windows():
        return False, "Точки восстановления поддерживаются только в Windows."
    safe_desc = description.replace("'", "").strip()[:60] or "Unified Tool Launcher"
    ps = (
        f"Checkpoint-Computer -Description '{safe_desc}' -RestorePointType MODIFY_SETTINGS; "
        "Write-Output 'OK'"
    )
    ok, output = run_elevated_powershell(ps, timeout=90.0)
    get_action_journal().log(
        "restore_point",
        f"Точка восстановления: {safe_desc}",
        output or ("Создана" if ok else "Ошибка"),
        status="ok" if ok else "error",
    )
    if ok:
        return True, f"Точка восстановления «{safe_desc}» создана."
    low = (output or "").lower()
    if "1058" in low or "disabled" in low or "отключен" in low:
        return False, f"Защита системы отключена для системного диска.\n{output}"
    return False, f"Не удалось создать точку восстановления:\n{output}"


def export_data_zip(dest_zip: Path, data_dir: Path | None = None) -> tuple[bool, str, int]:
    """Export configuration, profiles, themes, rules, and logs inside data\\ into one ZIP archive."""
    src_root = Path(data_dir) if data_dir is not None else get_data_dir()
    out_zip = Path(dest_zip)
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    try:
        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in src_root.rglob("*"):
                if not item.is_file():
                    continue
                rel = item.relative_to(src_root)
                if any(part.lower() in _EXPORT_EXCLUDE_DIRS for part in rel.parts):
                    continue
                if item.name.endswith(".tmp"):
                    continue
                zf.write(item, arcname=str(rel).replace("\\", "/"))
                count += 1
        get_action_journal().log(
            "data_export",
            "Экспорт data\\ в ZIP",
            f"{out_zip.name} ({count} файлов)",
        )
        return True, f"Экспортировано файлов: {count}\n{out_zip}", count
    except Exception as exc:
        return False, f"Ошибка экспорта: {exc}", 0


def import_data_zip(src_zip: Path, data_dir: Path | None = None) -> tuple[bool, str]:
    """Validate and import a data\\ backup ZIP, saving a pre-import backup automatically."""
    zip_p = Path(src_zip)
    if not zip_p.exists() or not zipfile.is_zipfile(zip_p):
        return False, "Выбранный файл не является корректным ZIP-архивом."

    target_root = Path(data_dir) if data_dir is not None else get_data_dir()
    backups_dir = get_backups_dir(target_root)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    pre_backup = backups_dir / f"pre_import_{ts}.zip"

    # Backup current data\ before touching anything
    export_data_zip(pre_backup, data_dir=target_root)

    with tempfile.TemporaryDirectory(prefix="utl_import_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        try:
            with zipfile.ZipFile(zip_p, "r") as zf:
                for info in zf.infolist():
                    norm = info.filename.replace("\\", "/")
                    if norm.startswith("/") or ".." in norm.split("/"):
                        return False, "Архив содержит небезопасный путь."
                    if info.is_dir():
                        continue
                    dest = tmp_root / norm
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src_f, open(dest, "wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)

            # Validate core JSON files inside archive before applying
            for name in ("settings.json", "tools.json", "profiles.json"):
                cand = tmp_root / name
                if cand.exists():
                    json.loads(cand.read_text(encoding="utf-8"))

            restored = 0
            for item in tmp_root.rglob("*"):
                if not item.is_file():
                    continue
                rel = item.relative_to(tmp_root)
                if any(part.lower() in _EXPORT_EXCLUDE_DIRS for part in rel.parts):
                    continue
                dest = target_root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, dest)
                restored += 1

            get_action_journal().log(
                "data_import",
                "Импорт data\\ из ZIP",
                f"Импортировано файлов: {restored} из {zip_p.name} (бэкап: {pre_backup.name})",
            )
            return True, f"Импортировано файлов: {restored}.\nРезервная копия сохранена: {pre_backup.name}\nПерезапустите лаунчер для полного применения."
        except json.JSONDecodeError as exc:
            return False, f"Один из JSON-файлов в архиве повреждён: {exc}"
        except Exception as exc:
            return False, f"Ошибка импорта: {exc}"
