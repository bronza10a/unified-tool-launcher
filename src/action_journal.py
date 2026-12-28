"""Append-only action journal (data\\logs\\actions.jsonl) with reversible undo support."""

from __future__ import annotations

import json
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from src.logger import get_logger
from src.paths import get_actions_journal_path

_log = get_logger("action_journal")

UndoHandler = Callable[[dict[str, Any]], tuple[bool, str]]


@dataclass
class JournalEntry:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    timestamp: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    action_type: str = "info"
    title: str = ""
    details: str = ""
    status: str = "ok"  # "ok" | "error" | "undone"
    reversible: bool = False
    undone: bool = False
    undo_kind: str = ""
    undo_payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> JournalEntry:
        payload = data.get("undo_payload")
        if not isinstance(payload, dict):
            payload = {}
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:12]),
            timestamp=str(data.get("timestamp") or ""),
            action_type=str(data.get("action_type") or "info"),
            title=str(data.get("title") or ""),
            details=str(data.get("details") or ""),
            status=str(data.get("status") or "ok"),
            reversible=bool(data.get("reversible", False)),
            undone=bool(data.get("undone", False)),
            undo_kind=str(data.get("undo_kind") or ""),
            undo_payload=payload,
        )


class ActionJournal:
    """Thread-safe JSONL journal tracking mutating actions and their undo handlers."""

    def __init__(self, path: Path | None = None, max_entries: int = 2000) -> None:
        self._path = Path(path) if path is not None else get_actions_journal_path()
        self._max_entries = max(100, int(max_entries))
        self._lock = threading.Lock()
        self._undo_handlers: dict[str, UndoHandler] = {}

    @property
    def path(self) -> Path:
        return self._path

    def register_undo_handler(self, undo_kind: str, handler: UndoHandler) -> None:
        with self._lock:
            self._undo_handlers[undo_kind] = handler

    def log(
        self,
        action_type: str,
        title: str,
        details: str = "",
        *,
        status: str = "ok",
        undo_kind: str = "",
        undo_payload: dict[str, Any] | None = None,
    ) -> JournalEntry:
        reversible = bool(undo_kind)
        entry = JournalEntry(
            action_type=action_type,
            title=title,
            details=details,
            status=status,
            reversible=reversible,
            undone=False,
            undo_kind=undo_kind,
            undo_payload=dict(undo_payload or {}),
        )
        with self._lock:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with open(self._path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n")
            except OSError as exc:
                _log.warning("Failed to append journal entry: %s", exc)
        return entry

    def load_entries(self, limit: int = 1000) -> list[JournalEntry]:
        with self._lock:
            if not self._path.exists():
                return []
            entries: list[JournalEntry] = []
            try:
                with open(self._path, "r", encoding="utf-8") as fh:
                    for raw_line in fh:
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                            if isinstance(data, dict):
                                entries.append(JournalEntry.from_dict(data))
                        except json.JSONDecodeError:
                            continue
            except OSError:
                return []
        entries.reverse()  # newest first
        return entries[: max(1, int(limit))]

    def _rewrite_entries(self, entries_newest_first: list[JournalEntry]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        chronological = list(reversed(entries_newest_first[: self._max_entries]))
        tmp = self._path.with_suffix(".jsonl.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            for item in chronological:
                fh.write(json.dumps(item.to_dict(), ensure_ascii=False) + "\n")
        os.replace(tmp, self._path)

    def can_undo(self, entry: JournalEntry) -> bool:
        if not entry.reversible or entry.undone or not entry.undo_kind:
            return False
        with self._lock:
            return entry.undo_kind in self._undo_handlers

    def undo(self, entry_id: str) -> tuple[bool, str]:
        with self._lock:
            if not self._path.exists():
                return False, "Журнал пуст."
            raw_entries: list[JournalEntry] = []
            try:
                with open(self._path, "r", encoding="utf-8") as fh:
                    for raw_line in fh:
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            data = json.loads(line)
                            if isinstance(data, dict):
                                raw_entries.append(JournalEntry.from_dict(data))
                        except json.JSONDecodeError:
                            continue
            except OSError as exc:
                return False, str(exc)

            raw_entries.reverse()
            target = next((e for e in raw_entries if e.id == entry_id), None)
            if target is None:
                return False, "Запись не найдена."
            if target.undone:
                return False, "Действие уже было отменено."
            if not target.reversible or not target.undo_kind:
                return False, "Это действие нельзя отменить автоматически."
            handler = self._undo_handlers.get(target.undo_kind)
            if handler is None:
                return False, f"Обработчик отката «{target.undo_kind}» не зарегистрирован."
            payload = dict(target.undo_payload)

        ok, msg = handler(payload)
        if ok:
            with self._lock:
                target.undone = True
                target.status = "undone"
                try:
                    self._rewrite_entries(raw_entries)
                except OSError as exc:
                    _log.warning("Failed to mark entry undone: %s", exc)
            self.log("undo", f"Откат: {target.title}", msg, status="ok")
        return ok, msg


_GLOBAL_JOURNAL: ActionJournal | None = None


def get_action_journal() -> ActionJournal:
    global _GLOBAL_JOURNAL
    if _GLOBAL_JOURNAL is None:
        _GLOBAL_JOURNAL = ActionJournal()
    return _GLOBAL_JOURNAL
