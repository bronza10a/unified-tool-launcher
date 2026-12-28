"""Rules engine and improved default cleanup rules for DiskSweep."""

from __future__ import annotations

import fnmatch
import os
import re
import time
from typing import Iterable

from .drives import get_known_user_folders, is_path_on_allowed_drives, list_drives, normalize_drive_set
from .models import CleanupRule, DriveKind, RiskLevel, ScanItem, ScanProfile, ScanProfileKind
from .safety import is_same_or_subpath, normalize_path

_KNOWN_DOWNLOADS_TOKEN = "{KNOWN_DOWNLOADS}"
_DRIVE_ROOT_TOKEN = "{DRIVE_ROOT}"


def _compile_glob(pattern: str) -> re.Pattern[str]:
    return re.compile(fnmatch.translate(pattern.strip()), re.IGNORECASE)


def create_default_rules() -> list[CleanupRule]:
    """Improved default rules (fixes blocked Steam Program Files rule and overly broad VS rule)."""
    return [
        CleanupRule(
            id="user-temp",
            name="Временные файлы пользователя",
            category="Временные файлы",
            description="Временные файлы программ из %TEMP% старше 1 дня.",
            risk_description="Низкий риск: активные файлы автоматически пропускаются как заблокированные.",
            recreation_cost="Не требуется (создаются заново при необходимости).",
            risk_level=RiskLevel.SAFE,
            target_paths=["%TEMP%"],
            include_patterns=["*"],
            exclude_patterns=["*.lock", "*.lck"],
            min_age_days=1,
            min_size_bytes=1024,
        ),
        CleanupRule(
            id="chrome-cache",
            name="Кэш Google Chrome",
            category="Кэши браузеров",
            description="Кэшированные страницы, изображения и скрипты Chrome.",
            risk_description="Низкий риск: история, закладки и пароли не затрагиваются.",
            recreation_cost="Мгновенно (перезагружается с сайтов).",
            risk_level=RiskLevel.SAFE,
            target_paths=[
                r"%LOCALAPPDATA%\Google\Chrome\User Data\Default\Cache",
                r"%LOCALAPPDATA%\Google\Chrome\User Data\Default\Code Cache",
                r"%LOCALAPPDATA%\Google\Chrome\User Data\Default\GPUCache",
            ],
            include_patterns=["*"],
            min_age_days=0,
            min_size_bytes=1024,
        ),
        CleanupRule(
            id="edge-cache",
            name="Кэш Microsoft Edge",
            category="Кэши браузеров",
            description="Кэш веб-страниц и графики браузера Edge.",
            risk_description="Низкий риск: профили, куки и пароли сохраняются.",
            recreation_cost="Мгновенно.",
            risk_level=RiskLevel.SAFE,
            target_paths=[
                r"%LOCALAPPDATA%\Microsoft\Edge\User Data\Default\Cache",
                r"%LOCALAPPDATA%\Microsoft\Edge\User Data\Default\Code Cache",
                r"%LOCALAPPDATA%\Microsoft\Edge\User Data\Default\GPUCache",
            ],
            include_patterns=["*"],
            min_age_days=0,
            min_size_bytes=1024,
        ),
        CleanupRule(
            id="firefox-cache",
            name="Кэш Mozilla Firefox",
            category="Кэши браузеров",
            description="Кэш браузера Firefox в локальном профиле.",
            risk_description="Низкий риск: закладки, расширения и сессии сохраняются.",
            recreation_cost="Мгновенно.",
            risk_level=RiskLevel.SAFE,
            target_paths=[r"%LOCALAPPDATA%\Mozilla\Firefox\Profiles"],
            include_patterns=[r"*\cache2\*", r"*\startupCache\*"],
            min_age_days=0,
            min_size_bytes=1024,
        ),
        CleanupRule(
            id="yandex-opera-cache",
            name="Кэш Яндекс.Браузера и Opera",
            category="Кэши браузеров",
            description="Кэшированные страницы и медиафайлы Яндекс.Браузера и Opera.",
            risk_description="Низкий риск: история, закладки и пароли не затрагиваются.",
            recreation_cost="Мгновенно.",
            risk_level=RiskLevel.SAFE,
            target_paths=[
                r"%LOCALAPPDATA%\Yandex\YandexBrowser\User Data\Default\Cache",
                r"%LOCALAPPDATA%\Yandex\YandexBrowser\User Data\Default\Code Cache",
                r"%LOCALAPPDATA%\Opera Software\Opera Stable\Cache",
                r"%APPDATA%\Opera Software\Opera Stable\Cache",
            ],
            include_patterns=["*"],
            min_age_days=0,
            min_size_bytes=1024,
        ),
        CleanupRule(
            id="discord-cache",
            name="Кэш Discord",
            category="Мессенджеры и игры",
            description="Временные изображения, видео и файлы интерфейса Discord.",
            risk_description="Низкий риск: переписка и настройки аккаунта хранятся на сервере.",
            recreation_cost="Секунды.",
            risk_level=RiskLevel.SAFE,
            target_paths=[
                r"%APPDATA%\discord\Cache",
                r"%APPDATA%\discord\Code Cache",
                r"%APPDATA%\discord\GPUCache",
            ],
            include_patterns=["*"],
            min_age_days=0,
            min_size_bytes=4096,
        ),
        CleanupRule(
            id="telegram-cache",
            name="Кэш Telegram Desktop",
            category="Мессенджеры и игры",
            description="Локальный кэш медиафайлов из Telegram старше 7 дней.",
            risk_description="Средний риск: просмотренные фото и видео скачаются заново.",
            recreation_cost="Средняя (повторная загрузка из облака).",
            risk_level=RiskLevel.REVIEW,
            target_paths=[r"%APPDATA%\Telegram Desktop\tdata\user_data\cache"],
            include_patterns=["*"],
            min_age_days=7,
            min_size_bytes=16 * 1024,
        ),
        CleanupRule(
            id="steam-cache",
            name="Кэш Steam",
            category="Мессенджеры и игры",
            description="HTML-кэш магазина и HTTP-кэш Steam в профиле пользователя.",
            risk_description="Низкий риск: установленные игры и сохранения не затрагиваются.",
            recreation_cost="Низкая (обновится при запуске Steam).",
            risk_level=RiskLevel.SAFE,
            # Fixed: removed %ProgramFiles(x86)%\Steam\appcache\httpcache (blocked by hard blocklist)
            target_paths=[
                r"%LOCALAPPDATA%\Steam\htmlcache",
                r"%LOCALAPPDATA%\Steam\appcache\httpcache",
            ],
            include_patterns=["*"],
            min_age_days=3,
            min_size_bytes=4096,
        ),
        CleanupRule(
            id="npm-cache",
            name="Кэш пакетов npm",
            category="Кэши разработчика",
            description="Скачанные архивы npm-пакетов в AppData.",
            risk_description="Низкий риск: node_modules проектов не удаляются.",
            recreation_cost="Средняя (перезагрузится при npm install).",
            risk_level=RiskLevel.SAFE,
            target_paths=[r"%LOCALAPPDATA%\npm-cache", r"%APPDATA%\npm-cache"],
            include_patterns=["*"],
            min_age_days=7,
            min_size_bytes=4096,
        ),
        CleanupRule(
            id="pip-cache",
            name="Кэш пакетов pip",
            category="Кэши разработчика",
            description="Кэш wheel-файлов и HTTP-загрузок Python pip.",
            risk_description="Низкий риск: установленные окружения Python не затрагиваются.",
            recreation_cost="Средняя (повторное скачивание при pip install).",
            risk_level=RiskLevel.SAFE,
            target_paths=[r"%LOCALAPPDATA%\pip\cache"],
            include_patterns=["*"],
            min_age_days=7,
            min_size_bytes=4096,
        ),
        CleanupRule(
            id="nuget-cache",
            name="Кэш NuGet (HTTP)",
            category="Кэши разработчика",
            description="Временный HTTP-кэш загрузок NuGet старше 14 дней.",
            risk_description="Средний риск: при следующей сборке потребуется интернет.",
            recreation_cost="Средняя (dotnet restore перезагрузит кэш).",
            risk_level=RiskLevel.REVIEW,
            target_paths=[r"%LOCALAPPDATA%\NuGet\v3-cache"],
            include_patterns=["*"],
            min_age_days=14,
            min_size_bytes=4096,
        ),
        CleanupRule(
            id="vs-cache",
            name="Кэш VS Code",
            category="Кэши разработчика",
            description="Безопасные кэши и скачанные пакеты расширений VS Code.",
            risk_description="Средний риск: первый запуск редактора может быть чуть медленнее.",
            recreation_cost="Низкая (пересоздаётся при запуске VS Code).",
            risk_level=RiskLevel.REVIEW,
            # Fixed: removed VisualStudio\Packages\_Instances and redundant patterns
            target_paths=[
                r"%APPDATA%\Code\Cache",
                r"%APPDATA%\Code\CachedData",
                r"%APPDATA%\Code\GPUCache",
                r"%APPDATA%\Code\CachedExtensionVSIXs",
            ],
            include_patterns=["*"],
            min_age_days=7,
            min_size_bytes=4096,
        ),
        CleanupRule(
            id="windows-thumbnails",
            name="Кэш миниатюр Проводника",
            category="Временные файлы",
            description="Файлы кэша эскизов изображений и видео (thumbcache_*.db).",
            risk_description="Низкий риск: открытые файлы Проводника пропускаются автоматически.",
            recreation_cost="Мгновенно.",
            risk_level=RiskLevel.SAFE,
            target_paths=[r"%LOCALAPPDATA%\Microsoft\Windows\Explorer"],
            include_patterns=["thumbcache_*.db"],
            min_age_days=0,
            min_size_bytes=4096,
        ),
        CleanupRule(
            id="crash-dumps-wer",
            name="Дампы сбоев и отчёты WER",
            category="Временные файлы",
            description="Старые аварийные дампы программ и отчёты об ошибках Windows.",
            risk_description="Низкий риск: нужны только для отладки сбоев.",
            recreation_cost="Не требуется.",
            risk_level=RiskLevel.SAFE,
            target_paths=[
                r"%LOCALAPPDATA%\CrashDumps",
                r"%LOCALAPPDATA%\Microsoft\Windows\WER",
            ],
            include_patterns=["*"],
            min_age_days=3,
            min_size_bytes=4096,
        ),
        CleanupRule(
            id="gpu-shader-cache",
            name="Кэш шейдеров DirectX / NVIDIA / AMD",
            category="Игры и графика",
            description="Скомпилированные шейдеры игр и графических приложений старше 14 дней.",
            risk_description="Средний риск: при первом запуске игр возможны короткие фризы компиляции.",
            recreation_cost="Средняя (пересоздаётся драйвером GPU).",
            risk_level=RiskLevel.REVIEW,
            target_paths=[
                r"%LOCALAPPDATA%\D3DSCache",
                r"%LOCALAPPDATA%\NVIDIA\DXCache",
                r"%LOCALAPPDATA%\AMD\DxCache",
            ],
            include_patterns=["*"],
            min_age_days=14,
            min_size_bytes=16 * 1024,
        ),
        CleanupRule(
            id="steam-library-cache",
            name="Кэш загрузок и шейдеров SteamLibrary",
            category="Мессенджеры и игры",
            description="Недокачанные обновления и кэш шейдеров в библиотеках Steam на выбранных дисках.",
            risk_description="Низкий риск: установленные игры и сохранения не затрагиваются.",
            recreation_cost="Низкая (обновится при запуске Steam).",
            risk_level=RiskLevel.SAFE,
            target_paths=[
                r"{DRIVE_ROOT}\SteamLibrary\steamapps\downloading",
                r"{DRIVE_ROOT}\SteamLibrary\steamapps\shadercache",
                r"{DRIVE_ROOT}\Games\Steam\steamapps\downloading",
                r"{DRIVE_ROOT}\Games\Steam\steamapps\shadercache",
            ],
            include_patterns=["*"],
            min_age_days=3,
            min_size_bytes=4096,
        ),
        CleanupRule(
            id="drive-temp-folders",
            name="Временные папки на дисках (Temp/tmp)",
            category="Временные файлы",
            description="Файлы в корневых папках Temp и tmp на выбранных дисках старше 3 дней.",
            risk_description="Средний риск: проверьте список файлов перед удалением.",
            recreation_cost="Низкая.",
            risk_level=RiskLevel.REVIEW,
            target_paths=[
                r"{DRIVE_ROOT}\Temp",
                r"{DRIVE_ROOT}\tmp",
            ],
            include_patterns=["*"],
            exclude_patterns=["*.lock", "*.lck"],
            min_age_days=3,
            min_size_bytes=4096,
        ),
        CleanupRule(
            id="downloads-installers",
            name="Старые установщики в «Загрузках»",
            category="Пользовательские файлы",
            description="Файлы .exe и .msi в папке Загрузки (включая перенесённую на другой диск) старше 30 дней.",
            risk_description="Средний риск: могут быть нужные портативные программы.",
            recreation_cost="Средняя (повторное скачивание).",
            risk_level=RiskLevel.REVIEW,
            is_enabled=False,
            target_paths=[_KNOWN_DOWNLOADS_TOKEN, r"%USERPROFILE%\Downloads"],
            include_patterns=["*.exe", "*.msi"],
            min_age_days=30,
            min_size_bytes=512 * 1024,
        ),
        CleanupRule(
            id="windows-temp",
            name="Системная папка Windows Temp (UAC)",
            category="Системные категории (UAC)",
            description="Временные файлы в C:\\Windows\\Temp старше 3 дней.",
            risk_description="Средний риск: требуются права администратора (UAC).",
            recreation_cost="Низкая.",
            risk_level=RiskLevel.REVIEW,
            requires_elevation=True,
            is_enabled=False,
            target_paths=[r"%SystemRoot%\Temp"],
            include_patterns=["*"],
            min_age_days=3,
            min_size_bytes=1024,
        ),
        CleanupRule(
            id="windows-update-cache",
            name="Кэш загрузок Windows Update (UAC)",
            category="Системные категории (UAC)",
            description="Скачанные пакеты обновлений в SoftwareDistribution\\Download.",
            risk_description="Средний риск: незавершённые обновления скачаются заново.",
            recreation_cost="Высокая.",
            risk_level=RiskLevel.REVIEW,
            requires_elevation=True,
            is_enabled=False,
            target_paths=[r"%SystemRoot%\SoftwareDistribution\Download"],
            include_patterns=["*"],
            min_age_days=14,
            min_size_bytes=16 * 1024,
        ),
    ]


def create_default_profiles() -> list[ScanProfile]:
    return [
        ScanProfile(
            id="quick-clean",
            name="Быстрая уборка",
            description="Проверка временных файлов, кэшей браузеров, мессенджеров и разработчика.",
            kind=ScanProfileKind.QUICK_CLEAN,
            use_rules=True,
            build_directory_tree=False,
            find_duplicates=False,
        ),
        ScanProfile(
            id="deep-audit",
            name="Глубокий аудит",
            description="Дерево размеров папок, топ тяжёлых файлов, дубликаты и артефакты разработки.",
            kind=ScanProfileKind.DEEP_AUDIT,
            use_rules=True,
            build_directory_tree=True,
            find_duplicates=True,
            min_duplicate_bytes=5 * 1024 * 1024,
            find_dev_artifacts=True,
        ),
        ScanProfile(
            id="duplicates",
            name="Поиск дубликатов",
            description="3-этапный поиск точных копий файлов (размер → частичный SHA-256 → полный SHA-256).",
            kind=ScanProfileKind.DUPLICATE_FINDER,
            use_rules=False,
            build_directory_tree=False,
            find_duplicates=True,
            min_duplicate_bytes=1024 * 1024,
        ),
        ScanProfile(
            id="dev-artifacts",
            name="Артефакты разработки",
            description="Поиск старых папок node_modules, .venv, __pycache__, target, .gradle, build/dist одной строкой на папку.",
            kind=ScanProfileKind.DEV_ARTIFACTS,
            use_rules=False,
            build_directory_tree=False,
            find_duplicates=False,
            find_dev_artifacts=True,
        ),
    ]


class RulesEngine:
    def __init__(self, rules: Iterable[CleanupRule] | None = None) -> None:
        self._rules: list[CleanupRule] = list(rules) if rules is not None else create_default_rules()
        self._roots_cache: dict[str, list[str]] = {}
        self._inc_cache: dict[str, list[re.Pattern[str]]] = {}
        self._exc_cache: dict[str, list[re.Pattern[str]]] = {}
        self._rebuild_cache()

    @property
    def rules(self) -> list[CleanupRule]:
        return self._rules

    def update_rules(self, rules: Iterable[CleanupRule]) -> None:
        self._rules = list(rules)
        self._rebuild_cache()

    def _expand_rule_targets(
        self,
        raw_paths: Iterable[str],
        allowed_drives: Iterable[str] | None = None,
    ) -> list[str]:
        norm_allowed = normalize_drive_set(allowed_drives)
        known_downloads = ""
        drive_roots: list[str] | None = None

        out: list[str] = []
        seen: set[str] = set()
        for raw in raw_paths:
            token = raw.strip()
            if not token:
                continue
            candidates: list[str] = []
            if _KNOWN_DOWNLOADS_TOKEN in token:
                if not known_downloads:
                    known_downloads = get_known_user_folders().get("Downloads") or ""
                if known_downloads:
                    candidates.append(token.replace(_KNOWN_DOWNLOADS_TOKEN, known_downloads))
            elif _DRIVE_ROOT_TOKEN in token:
                if drive_roots is None:
                    if norm_allowed is not None:
                        drive_roots = sorted(norm_allowed)
                    else:
                        drive_roots = [
                            d.letter
                            for d in list_drives(include_recycle_bin=False)
                            if d.kind in (DriveKind.FIXED, DriveKind.REMOVABLE)
                        ]
                for drv in drive_roots:
                    candidates.append(token.replace(_DRIVE_ROOT_TOKEN, drv))
            else:
                candidates.append(token)

            for cand in candidates:
                try:
                    norm = normalize_path(cand)
                except Exception:
                    continue
                if norm_allowed is not None and not is_path_on_allowed_drives(norm, norm_allowed):
                    continue
                low = norm.lower()
                if low not in seen:
                    seen.add(low)
                    out.append(norm)
        return out

    def _rebuild_cache(self) -> None:
        self._roots_cache.clear()
        self._inc_cache.clear()
        self._exc_cache.clear()
        for rule in self._rules:
            self._roots_cache[rule.id] = self._expand_rule_targets(rule.target_paths)
            pats = rule.include_patterns or ["*"]
            self._inc_cache[rule.id] = [_compile_glob(p) for p in pats if p.strip()] or [_compile_glob("*")]
            self._exc_cache[rule.id] = [_compile_glob(p) for p in rule.exclude_patterns if p.strip()]

    def get_active_rule_roots(
        self,
        include_elevated: bool = False,
        allowed_drives: Iterable[str] | None = None,
    ) -> list[tuple[CleanupRule, str]]:
        norm_allowed = normalize_drive_set(allowed_drives)
        out: list[tuple[CleanupRule, str]] = []
        for rule in self._rules:
            if not rule.is_enabled:
                continue
            if rule.requires_elevation and not include_elevated:
                continue
            roots = (
                self._expand_rule_targets(rule.target_paths, allowed_drives=norm_allowed)
                if any(_DRIVE_ROOT_TOKEN in p or _KNOWN_DOWNLOADS_TOKEN in p for p in rule.target_paths)
                else self._roots_cache.get(rule.id, [])
            )
            for root in roots:
                if norm_allowed is not None and not is_path_on_allowed_drives(root, norm_allowed):
                    continue
                out.append((rule, root))
        return out

    def matches_rule(
        self,
        rule: CleanupRule,
        file_path: str,
        size_bytes: int,
        last_write_ts: float,
        now_ts: float | None = None,
    ) -> bool:
        if not rule.is_enabled:
            return False
        if size_bytes < rule.min_size_bytes:
            return False
        now = time.time() if now_ts is None else now_ts
        if rule.min_age_days > 0 and (now - last_write_ts) < rule.min_age_days * 86400.0:
            return False
        try:
            norm = normalize_path(file_path)
        except Exception:
            return False
        roots = self._roots_cache.get(rule.id, [])
        if not roots or not any(is_same_or_subpath(norm, r) for r in roots):
            return False
        fname = os.path.basename(norm)
        incs = self._inc_cache.get(rule.id, [])
        if incs and not any(rx.match(fname) or rx.match(norm) for rx in incs):
            return False
        excs = self._exc_cache.get(rule.id, [])
        if excs and any(rx.match(fname) or rx.match(norm) for rx in excs):
            return False
        return True

    def match_file(
        self,
        file_path: str,
        size_bytes: int,
        last_write_ts: float,
        include_elevated: bool = False,
        now_ts: float | None = None,
    ) -> CleanupRule | None:
        now = time.time() if now_ts is None else now_ts
        for rule in self._rules:
            if not rule.is_enabled:
                continue
            if rule.requires_elevation and not include_elevated:
                continue
            if self.matches_rule(rule, file_path, size_bytes, last_write_ts, now_ts=now):
                return rule
        return None

    @staticmethod
    def apply_rule_metadata(item: ScanItem, rule: CleanupRule) -> ScanItem:
        item.rule_id = rule.id
        item.category = rule.category
        item.description = rule.description
        item.risk_description = rule.risk_description
        item.recreation_cost = rule.recreation_cost
        item.risk_level = rule.risk_level
        item.requires_elevation = rule.requires_elevation
        return item
