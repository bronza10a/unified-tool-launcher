"""RU/EN localization dictionary and problem report ZIP generator."""

from __future__ import annotations

import json
import os
import platform
from datetime import datetime
from pathlib import Path
from typing import Any

from src.paths import (
    get_actions_journal_path,
    get_app_log_path,
    get_errors_log_path,
    get_settings_path,
)
from src.version import APP_DISPLAY_NAME, APP_VERSION

_CURRENT_LANG = "ru"

TRANSLATIONS: dict[str, dict[str, str]] = {
    "ru": {
        "nav.all": "Все",
        "nav.profiles": "Профили",
        "nav.disks": "Диски",
        "nav.system_hub": "Система",
        "nav.monitor": "Мониторинг",
        "nav.startup": "Автозагрузка",
        "nav.software": "Программы",
        "nav.disk_health": "Здоровье дисков",
        "nav.net_diag": "Сеть",
        "nav.disk_sweep": "Очистка диска",
        "nav.scheduler": "Планировщик",
        "nav.journal": "Журнал действий",
        "nav.settings": "Темы и настройки",
        "sidebar.categories": "КАТЕГОРИИ",
        "sidebar.management": "УПРАВЛЕНИЕ",
        "sidebar.active": "Активно: {count}",
        "sidebar.section_disable": "Отключить «{name}»",
        "sidebar.sections_enable_all": "Включить все функции",
        "sidebar.sections_disable_all": "Отключить все функции",
        "sidebar.sections_open_settings": "Настроить разделы...",
        "sidebar.manage_sections_tip": "Включение и отключение функций меню «Управление»",
        "page.all.title": "Все инструменты",
        "page.all.subtitle": "Клик по карточке — быстрый запуск/остановка, стрелка v — действия",
        "header.command_palette": "Команды (Ctrl+K)",
        "header.check_launcher_update": "↻ Обновление",
        "add.file": "Добавить файл / .exe (или ярлык / скрипт)...",
        "add.custom": "Своя команда / скрипт (с аргументами)...",
        "add.apps": "Выбрать из приложений (Рабочий стол / Пуск)...",
        "add.folder": "Добавить папку (автосканер скриптов)...",
        "status.stopped": "Остановлено",
        "status.starting": "Запуск...",
        "status.running": "Работает",
        "status.stopping": "Остановка...",
        "status.error": "Ошибка",
        "settings.title": "Темы и настройки",
        "settings.tab.appearance": "Оформление",
        "settings.tab.system": "Система",
        "settings.tab.sections": "Разделы меню",
        "settings.tab.scheduler": "Планировщик",
        "settings.tab.updates": "Обновления",
        "settings.tab.data_safety": "Данные и защита",
        "settings.check_launcher_update": "Проверить обновления",
        "sec_desc.profiles": "Сценарии последовательного запуска и остановки нескольких инструментов",
        "sec_desc.disks": "Очистка диска, карантин, здоровье дисков и SMART",
        "sec_desc.system_hub": "Мониторинг CPU/RAM/сети, автозагрузка и установленные программы",
        "sec_desc.sys_monitor": "Графики CPU/RAM/диска/сети и управление активными процессами",
        "sec_desc.startup": "Управление программами в автозагрузке Windows",
        "sec_desc.software": "Список установленных программ, поиск и удаление",
        "sec_desc.disk_health": "Состояние накопителей, свободное место и SMART-данные",
        "sec_desc.net_diag": "Аудит сети, DNS, Wi-Fi, советы и тест скорости",
        "sec_desc.disk_sweep": "Поиск и безопасная очистка временных файлов с карантином",
        "sec_desc.scheduler": "Фоновые периодические проверки диска, сети и автоочистка",
        "sec_desc.journal": "История действий внутри лаунчера с поддержкой отмены (Undo)",
        "settings.language": "Язык интерфейса:",
        "settings.log_level": "Уровень логирования:",
        "settings.hotkey": "Глобальная горячая клавиша:",
        "settings.problem_report": "Отчёт о проблеме (.zip на рабочий стол)",
        "settings.restore_point": "Создать точку восстановления [UAC]",
        "settings.export_data": "Экспорт data\\ (.zip)",
        "settings.import_data": "Импорт data\\ (.zip)",
        "settings.update_from_file": "Обновить из файла (.exe)...",
        "settings.rollback_bak": "Откатить из .bak",
        "common.cancel": "Отмена",
        "common.refresh": "Обновить",
        "common.close": "Закрыть",
        "common.undo": "Отменить",
    },
    "en": {
        "nav.all": "All",
        "nav.profiles": "Profiles",
        "nav.disks": "Disks",
        "nav.system_hub": "System",
        "nav.monitor": "System Monitor",
        "nav.startup": "Startup Manager",
        "nav.software": "Software",
        "nav.disk_health": "Disk Health",
        "nav.net_diag": "Network",
        "nav.disk_sweep": "Disk Cleanup",
        "nav.scheduler": "Scheduler",
        "nav.journal": "Action Journal",
        "nav.settings": "Themes & Settings",
        "sidebar.categories": "CATEGORIES",
        "sidebar.management": "MANAGEMENT",
        "sidebar.active": "Active: {count}",
        "sidebar.section_disable": "Disable \"{name}\"",
        "sidebar.sections_enable_all": "Enable all functions",
        "sidebar.sections_disable_all": "Disable all functions",
        "sidebar.sections_open_settings": "Configure sections...",
        "sidebar.manage_sections_tip": "Enable or disable Management menu functions",
        "page.all.title": "All Tools",
        "page.all.subtitle": "Click card to toggle run/stop, arrow v for actions",
        "header.command_palette": "Commands (Ctrl+K)",
        "header.check_launcher_update": "↻ Update",
        "add.file": "Add file / .exe (or shortcut / script)...",
        "add.custom": "Custom command / script (with arguments)...",
        "add.apps": "Pick from installed apps (Desktop / Start Menu)...",
        "add.folder": "Add folder (auto script scanner)...",
        "status.stopped": "Stopped",
        "status.starting": "Starting...",
        "status.running": "Running",
        "status.stopping": "Stopping...",
        "status.error": "Error",
        "settings.title": "Themes & Settings",
        "settings.tab.appearance": "Appearance",
        "settings.tab.system": "System",
        "settings.tab.sections": "Menu Sections",
        "settings.tab.scheduler": "Scheduler",
        "settings.tab.updates": "Updates",
        "settings.tab.data_safety": "Data & Safety",
        "settings.check_launcher_update": "Check for updates",
        "sec_desc.profiles": "Sequential launch/stop workflows for multiple tools",
        "sec_desc.disks": "Disk cleanup, quarantine, drive health, and SMART",
        "sec_desc.system_hub": "Live CPU/RAM/network monitor, startup manager, and installed software",
        "sec_desc.sys_monitor": "Live CPU/RAM/disk/network charts and process manager",
        "sec_desc.startup": "Manage Windows startup programs",
        "sec_desc.software": "Installed applications list, search, and uninstall",
        "sec_desc.disk_health": "Drive health, free space, and SMART status",
        "sec_desc.net_diag": "Network audit, DNS, Wi-Fi advisor, and speedtest",
        "sec_desc.disk_sweep": "Safe temp-file cleanup with quarantine and rollback",
        "sec_desc.scheduler": "Periodic background checks for disk, network, and cleanup",
        "sec_desc.journal": "Launcher action history with Undo support",
        "settings.language": "Interface language:",
        "settings.log_level": "Log level:",
        "settings.hotkey": "Global hotkey:",
        "settings.problem_report": "Problem report (.zip to Desktop)",
        "settings.restore_point": "Create System Restore Point [UAC]",
        "settings.export_data": "Export data\\ (.zip)",
        "settings.import_data": "Import data\\ (.zip)",
        "settings.update_from_file": "Update from file (.exe)...",
        "settings.rollback_bak": "Rollback from .bak",
        "common.cancel": "Cancel",
        "common.refresh": "Refresh",
        "common.close": "Close",
        "common.undo": "Undo",
    },
}


def set_language(lang: str) -> None:
    global _CURRENT_LANG
    code = str(lang or "ru").lower()
    _CURRENT_LANG = code if code in TRANSLATIONS else "ru"


def get_language() -> str:
    return _CURRENT_LANG


def tr(key: str, lang: str | None = None, **kwargs: Any) -> str:
    code = str(lang or _CURRENT_LANG).lower()
    table = TRANSLATIONS.get(code, TRANSLATIONS["ru"])
    text = table.get(key) or TRANSLATIONS["ru"].get(key) or key
    if kwargs:
        try:
            return text.format(**kwargs)
        except Exception:
            return text
    return text


def collect_system_summary() -> dict[str, Any]:
    import psutil

    mem = psutil.virtual_memory()
    disks = []
    for part in psutil.disk_partitions(all=False):
        try:
            usage = psutil.disk_usage(part.mountpoint)
            disks.append(
                {
                    "device": part.device,
                    "fstype": part.fstype,
                    "total_gb": round(usage.total / (1024**3), 1),
                    "free_gb": round(usage.free / (1024**3), 1),
                    "percent": usage.percent,
                }
            )
        except OSError:
            continue
    return {
        "app": APP_DISPLAY_NAME,
        "version": APP_VERSION,
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "os": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "cpu_count_logical": psutil.cpu_count(logical=True),
        "cpu_count_physical": psutil.cpu_count(logical=False),
        "ram_total_gb": round(mem.total / (1024**3), 1),
        "ram_available_gb": round(mem.available / (1024**3), 1),
        "disks": disks,
    }


def _desktop_dir() -> Path:
    candidates = [
        Path.home() / "Desktop",
        Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop",
    ]
    for c in candidates:
        if c.is_dir():
            return c
    return Path.home()


def build_problem_report_zip(dest_dir: Path | None = None) -> Path:
    """Create a diagnostic ZIP containing logs, action journal, version, and system info."""
    import zipfile

    out_dir = Path(dest_dir) if dest_dir is not None else _desktop_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_path = out_dir / f"UnifiedToolLauncher_Report_{ts}.zip"

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "system_info.json",
            json.dumps(collect_system_summary(), ensure_ascii=False, indent=2),
        )
        for p in (get_app_log_path(), get_errors_log_path(), get_actions_journal_path()):
            if p.exists():
                try:
                    zf.write(p, arcname=f"logs/{p.name}")
                except OSError:
                    pass
        settings_p = get_settings_path()
        if settings_p.exists():
            try:
                data = json.loads(settings_p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.pop("recent_files", None)
                zf.writestr("config/settings.json", json.dumps(data, ensure_ascii=False, indent=2))
            except Exception:
                pass
    return zip_path
