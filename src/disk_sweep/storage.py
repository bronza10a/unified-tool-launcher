"""Persistent storage for DiskSweep config, rules, whitelist, history, and exports."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Iterable

from src.paths import get_data_dir
from src.storage import atomic_write_json, read_json_safe

from .models import (
    CleanupRule,
    DiskSweepSettings,
    RunHistoryEntry,
    ScanItem,
    WhitelistConfig,
)
from .rules import create_default_rules

MAX_HISTORY = 100


class DiskSweepStorage:
    def __init__(self, base_dir: Path | None = None) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else (get_data_dir() / "disk_sweep")
        self.config_dir = self.base_dir / "config"
        self.quarantine_dir = self.base_dir / "quarantine"
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)

        self.rules_path = self.config_dir / "rules.json"
        self.whitelist_path = self.config_dir / "whitelist.json"
        self.settings_path = self.config_dir / "settings.json"
        self.history_path = self.config_dir / "history.json"

    def load_rules(self) -> list[CleanupRule]:
        raw = read_json_safe(self.rules_path, None)
        if not isinstance(raw, list) or not raw:
            defaults = create_default_rules()
            self.save_rules(defaults)
            return defaults
        out: list[CleanupRule] = []
        for entry in raw:
            if isinstance(entry, dict):
                try:
                    out.append(CleanupRule.from_dict(entry))
                except Exception:
                    continue
        if not out:
            return create_default_rules()

        # Gentle migration: add new multi-drive default rules if user has the built-in rule set
        existing_ids = {r.id for r in out}
        if "steam-cache" in existing_ids:
            defaults_map = {r.id: r for r in create_default_rules()}
            migrated = False
            for new_id in ("steam-library-cache", "drive-temp-folders"):
                if new_id not in existing_ids and new_id in defaults_map:
                    out.append(defaults_map[new_id])
                    migrated = True
            if migrated:
                self.save_rules(out)
        return out

    def save_rules(self, rules: Iterable[CleanupRule]) -> None:
        atomic_write_json(self.rules_path, [r.to_dict() for r in rules])

    def load_whitelist(self) -> WhitelistConfig:
        raw = read_json_safe(self.whitelist_path, None)
        if not isinstance(raw, dict):
            return WhitelistConfig()
        try:
            return WhitelistConfig.from_dict(raw)
        except Exception:
            return WhitelistConfig()

    def save_whitelist(self, wl: WhitelistConfig) -> None:
        atomic_write_json(self.whitelist_path, wl.to_dict())

    def load_settings(self) -> DiskSweepSettings:
        raw = read_json_safe(self.settings_path, None)
        if not isinstance(raw, dict):
            return DiskSweepSettings()
        try:
            return DiskSweepSettings.from_dict(raw)
        except Exception:
            return DiskSweepSettings()

    def save_settings(self, settings: DiskSweepSettings) -> None:
        atomic_write_json(self.settings_path, settings.to_dict())

    def load_history(self) -> list[RunHistoryEntry]:
        raw = read_json_safe(self.history_path, [])
        if not isinstance(raw, list):
            return []
        out: list[RunHistoryEntry] = []
        for x in raw:
            if isinstance(x, dict):
                try:
                    out.append(RunHistoryEntry.from_dict(x))
                except Exception:
                    continue
        return out[:MAX_HISTORY]

    def append_history(self, entry: RunHistoryEntry) -> list[RunHistoryEntry]:
        items = self.load_history()
        items.insert(0, entry)
        items = items[:MAX_HISTORY]
        atomic_write_json(self.history_path, [i.to_dict() for i in items])
        return items

    @staticmethod
    def export_findings_csv(items: Iterable[ScanItem], dest_path: str | Path) -> None:
        with open(dest_path, "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh, delimiter=";")
            writer.writerow(["Путь", "Размер (байт)", "Размер", "Категория", "Риск", "Правило", "Статус"])
            for it in items:
                writer.writerow([
                    it.path,
                    it.size_bytes,
                    it.formatted_size,
                    it.category,
                    it.risk_badge,
                    it.rule_id,
                    it.status_reason,
                ])

    @staticmethod
    def export_findings_json(items: Iterable[ScanItem], dest_path: str | Path) -> None:
        payload = [
            {
                "path": it.path,
                "size_bytes": it.size_bytes,
                "formatted_size": it.formatted_size,
                "category": it.category,
                "risk": it.risk_badge,
                "rule_id": it.rule_id,
                "description": it.description,
                "status_reason": it.status_reason,
                "sha256": it.sha256,
            }
            for it in items
        ]
        Path(dest_path).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
