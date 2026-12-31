"""Background process monitoring, start/stop/restart with tree kill, log capture, and profiles."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

import psutil
from PyQt6.QtCore import QObject, QThread, pyqtSignal

from src.models import ProfileItem, ToolItem, ToolStatus
from src.win_utils import clean_child_env, is_admin, is_windows, launch_deelevated, run_elevated

PROTECTED_SYSTEM_PROCESSES = {
    "system",
    "system idle process",
    "idle",
    "registry",
    "memory compression",
    "smss.exe",
    "csrss.exe",
    "wininit.exe",
    "services.exe",
    "lsass.exe",
    "winlogon.exe",
}


def _decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8", "cp866", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _timestamp() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _fast_ppid_map() -> dict[int, int]:
    """Fetch PID->PPID snapshot once per poll instead of calling ppid_map() per process on Windows."""
    try:
        fn = getattr(getattr(psutil, "_psplatform", None), "ppid_map", None)
        if callable(fn):
            return {int(k): int(v) for k, v in fn().items()}
    except Exception:
        pass
    return {}


class _MonitorThread(QThread):
    snapshot_ready = pyqtSignal(dict)  # {tool_id: (ToolStatus, detail_str)}

    def __init__(self, manager: ProcessManager) -> None:
        super().__init__(manager)
        self._manager = manager
        self._running = True

    def stop(self) -> None:
        self._running = False

    def run(self) -> None:
        while self._running:
            try:
                results = self._manager._poll_all_statuses()
                if self._running:
                    self.snapshot_ready.emit(results)
            except Exception:
                pass
            base_s = max(0.5, self._manager.poll_interval_ms / 1000.0)
            interval_s = base_s * 3.0 if self._manager.is_background_mode() else base_s
            slept = 0.0
            while self._running and slept < interval_s:
                time.sleep(0.1)
                slept += 0.1


class ProcessManager(QObject):
    status_changed = pyqtSignal(str, str, str)  # tool_id, status_value, detail
    log_emitted = pyqtSignal(str, str, str)     # tool_id, level, formatted_line
    profile_finished = pyqtSignal(str, bool, str)

    def __init__(self, poll_interval_ms: int = 1500, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.poll_interval_ms = max(500, int(poll_interval_ms))
        self._lock = threading.Lock()
        self._tools: dict[str, ToolItem] = {}
        self._statuses: dict[str, ToolStatus] = {}
        self._details: dict[str, str] = {}
        self._process_counts: dict[str, int] = {}
        self._tracked_pids: dict[str, set[int]] = {}
        self._busy_tools: set[str] = set()
        self._popen_handles: list[subprocess.Popen] = []
        self._tool_logs: dict[str, deque[str]] = {}
        self._global_logs: deque[tuple[str, str, str]] = deque(maxlen=2000)
        self._background_mode = False

        self._monitor: _MonitorThread | None = None

    def set_background_mode(self, enabled: bool) -> None:
        """Throttle polling when window is minimized or hidden to tray."""
        self._background_mode = bool(enabled)

    def is_background_mode(self) -> bool:
        return self._background_mode

    # ---- lifecycle ----
    def set_tools(self, tools: list[ToolItem]) -> None:
        with self._lock:
            new_map = {t.id: t for t in tools}
            self._tools = new_map
            for tid in list(self._statuses.keys()):
                if tid not in new_map:
                    self._statuses.pop(tid, None)
                    self._details.pop(tid, None)
                    self._process_counts.pop(tid, None)
                    self._tracked_pids.pop(tid, None)
            for tid in new_map:
                self._statuses.setdefault(tid, ToolStatus.STOPPED)
                self._details.setdefault(tid, "")
                self._process_counts.setdefault(tid, 0)
                self._tracked_pids.setdefault(tid, set())
                self._tool_logs.setdefault(tid, deque(maxlen=500))

    def start_monitoring(self) -> None:
        if self._monitor is not None and self._monitor.isRunning():
            return
        self._monitor = _MonitorThread(self)
        self._monitor.snapshot_ready.connect(self._on_snapshot)
        self._monitor.start()

    def _track_popen(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._popen_handles.append(proc)

    def _reap_finished_popens(self) -> None:
        with self._lock:
            if not self._popen_handles:
                return
            alive: list[subprocess.Popen] = []
            for proc in self._popen_handles:
                try:
                    if proc.poll() is None:
                        alive.append(proc)
                except Exception:
                    continue
            self._popen_handles = alive

    def stop_monitoring(self) -> None:
        if self._monitor is not None:
            self._monitor.stop()
            self._monitor.wait(1500)
            self._monitor = None
        self._reap_finished_popens()
        with self._lock:
            for proc in self._popen_handles:
                for stream in (proc.stdout, proc.stderr, proc.stdin):
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
            self._popen_handles.clear()

    def set_poll_interval(self, interval_ms: int) -> None:
        self.poll_interval_ms = max(500, min(15000, int(interval_ms)))

    # ---- queries ----
    def get_status(self, tool_id: str) -> ToolStatus:
        with self._lock:
            return self._statuses.get(tool_id, ToolStatus.STOPPED)

    def get_detail(self, tool_id: str) -> str:
        with self._lock:
            return self._details.get(tool_id, "")

    def get_process_count(self, tool_id: str) -> int:
        with self._lock:
            return self._process_counts.get(tool_id, 0)

    def get_tool_logs(self, tool_id: str) -> list[str]:
        with self._lock:
            buf = self._tool_logs.get(tool_id)
            return list(buf) if buf else []

    def get_all_logs(self) -> list[tuple[str, str, str]]:
        with self._lock:
            return list(self._global_logs)

    def get_tool_processes(self, tool: ToolItem) -> list[dict[str, object]]:
        with self._lock:
            tracked_roots = set(self._tracked_pids.get(tool.id, set()))

        target_names = {p.strip().lower() for p in tool.process_names if p.strip()}
        if not tracked_roots and not target_names:
            return []

        proc_map: dict[int, dict[str, object]] = {}
        children_map: dict[int, set[int]] = {}
        ppid_map = _fast_ppid_map()

        for proc in psutil.process_iter(["pid", "name", "memory_info", "exe"]):
            try:
                info = proc.info
                pid = int(info["pid"])
                name = str(info.get("name") or "")
                ppid = ppid_map.get(pid, 0)
                mem = info.get("memory_info")
                rss = float(getattr(mem, "rss", 0) or 0)
                exe_path = str(info.get("exe") or "")
                proc_map[pid] = {
                    "pid": pid,
                    "name": name,
                    "memory_mb": round(rss / (1024 * 1024), 1),
                    "exe": exe_path,
                }
                if ppid:
                    children_map.setdefault(ppid, set()).add(pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

        tracked_tree_pids: set[int] = set()
        stack = [pid for pid in tracked_roots if pid in proc_map]
        while stack:
            cur = stack.pop()
            if cur in tracked_tree_pids:
                continue
            tracked_tree_pids.add(cur)
            for child in children_map.get(cur, ()):
                if child in proc_map and child not in tracked_tree_pids:
                    stack.append(child)

        results: list[dict[str, object]] = []
        for pid, info in proc_map.items():
            name = str(info["name"])
            in_tracked = pid in tracked_tree_pids
            in_names = bool(name) and name.lower() in target_names
            if not (in_tracked or in_names):
                continue
            if in_tracked and in_names:
                source = "Запущен + по имени"
            elif in_tracked:
                source = "Запущен лаунчером"
            else:
                source = "По имени"
            results.append(
                {
                    "pid": pid,
                    "name": name,
                    "memory_mb": info["memory_mb"],
                    "source": source,
                    "exe": info["exe"],
                }
            )

        results.sort(key=lambda item: (str(item["name"]).lower(), int(item["pid"])))
        return results

    def kill_pid(self, pid: int, tree: bool = False) -> tuple[bool, str]:
        try:
            pid = int(pid)
            if pid <= 0:
                return (False, f"Некорректный PID: {pid}")
            if pid == 4 or pid == os.getpid():
                return (False, f"Защищённый PID: {pid}")
            try:
                proc_check = psutil.Process(pid)
                proc_name = (proc_check.name() or "").strip().lower()
            except psutil.NoSuchProcess:
                return (True, "")
            except psutil.AccessDenied:
                return (False, "Нет доступа к защищённому процессу")
            if proc_name in PROTECTED_SYSTEM_PROCESSES:
                return (False, f"Защищённый системный процесс: {proc_name}")
            if is_windows() and tree:
                creation_flags = subprocess.CREATE_NO_WINDOW
                res = subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    timeout=10,
                    creationflags=creation_flags,
                )
                if res.returncode == 0 or not psutil.pid_exists(pid):
                    return (True, "")
                err = _decode_bytes(res.stderr or res.stdout).strip()
                return (False, err or f"taskkill вернул код {res.returncode}")

            proc = psutil.Process(pid)
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except psutil.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
            except psutil.NoSuchProcess:
                pass
            return (True, "")
        except psutil.NoSuchProcess:
            return (True, "")
        except Exception as exc:
            return (False, str(exc))

    def clear_logs(self, tool_id: str | None = None) -> None:
        with self._lock:
            if tool_id is None:
                self._global_logs.clear()
                for buf in self._tool_logs.values():
                    buf.clear()
            else:
                if tool_id in self._tool_logs:
                    self._tool_logs[tool_id].clear()

    # ---- logging & status helpers ----
    def _emit_log(self, tool_id: str, level: str, message: str) -> None:
        line = f"[{_timestamp()}] [{level}] {message}"
        with self._lock:
            buf = self._tool_logs.setdefault(tool_id, deque(maxlen=500))
            buf.append(line)
            self._global_logs.append((tool_id, level, line))
        self.log_emitted.emit(tool_id, level, line)

    def _set_status(self, tool_id: str, status: ToolStatus, detail: str = "") -> None:
        changed = False
        with self._lock:
            old_s = self._statuses.get(tool_id)
            old_d = self._details.get(tool_id, "")
            if old_s != status or old_d != detail:
                self._statuses[tool_id] = status
                self._details[tool_id] = detail
                changed = True
        if changed:
            self.status_changed.emit(tool_id, status.value, detail)

    # ---- polling ----
    def _poll_all_statuses(self) -> dict[str, tuple[ToolStatus, str]]:
        self._reap_finished_popens()
        with self._lock:
            tools_snapshot = list(self._tools.values())
            busy_snapshot = set(self._busy_tools)
            current_statuses = dict(self._statuses)
            tracked_copy = {tid: set(pids) for tid, pids in self._tracked_pids.items()}

        has_any_targets = any(
            tracked_copy.get(t.id) or any(p.strip() for p in t.process_names)
            for t in tools_snapshot
            if t.id not in busy_snapshot
        )
        if not has_any_targets:
            updates: dict[str, tuple[ToolStatus, str]] = {}
            for tool in tools_snapshot:
                if tool.id in busy_snapshot:
                    continue
                with self._lock:
                    self._process_counts[tool.id] = 0
                cur = current_statuses.get(tool.id, ToolStatus.STOPPED)
                if cur == ToolStatus.ERROR:
                    updates[tool.id] = (ToolStatus.ERROR, self._details.get(tool.id, "Ошибка"))
                else:
                    updates[tool.id] = (ToolStatus.STOPPED, "")
            return updates

        proc_by_pid: dict[int, str] = {}
        pids_by_name: dict[str, set[int]] = {}
        children_map: dict[int, set[int]] = {}
        ppid_map = _fast_ppid_map()

        for proc in psutil.process_iter(["pid", "name"]):
            try:
                pid = int(proc.info["pid"])
                name = str(proc.info["name"] or "").lower()
                ppid = ppid_map.get(pid, 0)
                proc_by_pid[pid] = name
                if name:
                    pids_by_name.setdefault(name, set()).add(pid)
                if ppid:
                    children_map.setdefault(ppid, set()).add(pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue

        updates: dict[str, tuple[ToolStatus, str]] = {}
        for tool in tools_snapshot:
            if tool.id in busy_snapshot:
                continue

            alive_tracked = {p for p in tracked_copy.get(tool.id, set()) if p in proc_by_pid}
            with self._lock:
                self._tracked_pids[tool.id] = alive_tracked

            matched_pids: set[int] = set()
            stack = list(alive_tracked)
            while stack:
                cur = stack.pop()
                if cur in matched_pids:
                    continue
                matched_pids.add(cur)
                for child in children_map.get(cur, ()):
                    if child in proc_by_pid and child not in matched_pids:
                        stack.append(child)

            for pname in tool.process_names:
                key = pname.strip().lower()
                if key and key in pids_by_name:
                    matched_pids.update(pids_by_name[key])

            with self._lock:
                self._process_counts[tool.id] = len(matched_pids)

            if matched_pids:
                detail = f"PID: {min(matched_pids)}" if len(matched_pids) == 1 else f"{len(matched_pids)} проц."
                updates[tool.id] = (ToolStatus.RUNNING, detail)
            else:
                cur = current_statuses.get(tool.id, ToolStatus.STOPPED)
                if cur == ToolStatus.ERROR:
                    updates[tool.id] = (ToolStatus.ERROR, self._details.get(tool.id, "Ошибка"))
                else:
                    updates[tool.id] = (ToolStatus.STOPPED, "")
        return updates

    def _on_snapshot(self, updates: dict) -> None:
        for tid, (status, detail) in updates.items():
            self._set_status(tid, status, detail)

    # ---- public actions ----
    def start_tool(self, tool: ToolItem, force_console: bool = False) -> None:
        threading.Thread(
            target=self._start_tool_sync,
            args=(tool, force_console),
            daemon=True,
        ).start()

    def stop_tool(self, tool: ToolItem) -> None:
        threading.Thread(
            target=self._stop_tool_sync,
            args=(tool,),
            daemon=True,
        ).start()

    def restart_tool(self, tool: ToolItem) -> None:
        def _worker() -> None:
            self._stop_tool_sync(tool)
            time.sleep(0.5)
            self._start_tool_sync(tool, False)

        threading.Thread(target=_worker, daemon=True).start()

    def stop_all_tools(self, tools: list[ToolItem] | None = None, on_done=None) -> None:
        def _worker() -> None:
            with self._lock:
                targets = list(tools) if tools is not None else list(self._tools.values())
            threads: list[threading.Thread] = []
            for t in targets:
                if self.get_status(t.id) in (ToolStatus.RUNNING, ToolStatus.STARTING):
                    th = threading.Thread(target=self._stop_tool_sync, args=(t,), daemon=True)
                    th.start()
                    threads.append(th)
            for th in threads:
                th.join(timeout=15)
            if callable(on_done):
                on_done()

        threading.Thread(target=_worker, daemon=True).start()

    def run_profile(self, profile: ProfileItem, tools_map: dict[str, ToolItem]) -> None:
        def _worker() -> None:
            self._emit_log("system", "INFO", f"Запуск профиля «{profile.name}» ({len(profile.actions)} шагов)")
            ok = True
            for idx, step in enumerate(profile.actions, start=1):
                if step.delay_ms > 0:
                    time.sleep(step.delay_ms / 1000.0)
                tool = tools_map.get(step.tool_id)
                if not tool:
                    self._emit_log("system", "WARN", f"Профиль «{profile.name}», шаг {idx}: инструмент не найден ({step.tool_id})")
                    ok = False
                    continue
                if step.action == "start":
                    self._start_tool_sync(tool, False)
                elif step.action == "stop":
                    self._stop_tool_sync(tool)
            msg = f"Профиль «{profile.name}» выполнен" if ok else f"Профиль «{profile.name}» выполнен с предупреждениями"
            self._emit_log("system", "INFO" if ok else "WARN", msg)
            self.profile_finished.emit(profile.id, ok, msg)

        threading.Thread(target=_worker, daemon=True).start()

    # ---- synchronous internals ----
    def _pipe_reader(self, tool_id: str, pipe) -> None:
        try:
            for raw_line in iter(pipe.readline, b""):
                text = _decode_bytes(raw_line).rstrip("\r\n")
                if text:
                    self._emit_log(tool_id, "OUT", text)
        except Exception:
            pass
        finally:
            try:
                pipe.close()
            except Exception:
                pass

    def _start_tool_sync(self, tool: ToolItem, force_console: bool = False) -> None:
        with self._lock:
            self._busy_tools.add(tool.id)
        try:
            entry = Path(tool.entry_path) if tool.entry_path else None
            if entry is None or not entry.exists():
                msg = f"Файл не найден: {tool.entry_path}"
                self._emit_log(tool.id, "ERROR", msg)
                self._set_status(tool.id, ToolStatus.ERROR, "Файл не найден")
                return

            cwd = tool.working_dir.strip() if tool.working_dir else str(entry.parent)
            if not os.path.isdir(cwd):
                cwd = str(entry.parent)

            self._set_status(tool.id, ToolStatus.STARTING, "Запуск...")
            show_con = bool(tool.show_console or force_console)
            ext = entry.suffix.lower()
            extra_args: list[str] = []
            raw_args = (tool.arguments or "").strip()
            if raw_args:
                try:
                    extra_args = shlex.split(raw_args, posix=not is_windows())
                except ValueError:
                    extra_args = raw_args.split()

            pid: int | None = None
            if ext in (".lnk", ".url"):
                if is_windows():
                    if not tool.run_as_admin and is_admin():
                        _, deelevated = launch_deelevated(
                            ["cmd.exe", "/c", "start", "", str(entry)],
                            cwd=cwd,
                            show_console=False,
                        )
                        mode_txt = "обычные права" if deelevated else "права процесса"
                        self._emit_log(tool.id, "INFO", f"Открыт ярлык ({mode_txt}): {entry.name}")
                    else:
                        os.startfile(str(entry))
                        self._emit_log(tool.id, "INFO", f"Открыт ярлык: {entry.name}")
                else:
                    raise RuntimeError("Запуск ярлыков .lnk/.url поддерживается только в Windows.")
                # Transient cmd.exe wrapper exits immediately; rely on process_names polling instead.
                pid = None
            elif ext in (".bat", ".cmd"):
                cmd_args = ["cmd.exe", "/c", str(entry), *extra_args]
                if tool.run_as_admin and not is_admin() and is_windows():
                    params = subprocess.list2cmdline(["/c", str(entry), *extra_args])
                    ok, pid_or_err, err = run_elevated("cmd.exe", params, cwd=cwd, show_window=show_con, wait=False)
                    if not ok:
                        raise RuntimeError(err or "Не удалось повысить права (UAC)")
                    pid = pid_or_err or None
                    self._emit_log(tool.id, "INFO", f"Запущен скрипт [UAC] (PID {pid}): {entry.name}")
                elif show_con:
                    creation_flags = subprocess.CREATE_NEW_CONSOLE if is_windows() else 0
                    proc = subprocess.Popen(
                        cmd_args,
                        cwd=cwd,
                        env=clean_child_env(),
                        close_fds=True,
                        creationflags=creation_flags,
                    )
                    self._track_popen(proc)
                    pid = proc.pid
                    self._emit_log(tool.id, "INFO", f"Запущен скрипт в консоли (PID {pid}): {entry.name}")
                else:
                    creation_flags = subprocess.CREATE_NO_WINDOW if is_windows() else 0
                    proc = subprocess.Popen(
                        cmd_args,
                        cwd=cwd,
                        env=clean_child_env(),
                        close_fds=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL,
                        creationflags=creation_flags,
                    )
                    self._track_popen(proc)
                    pid = proc.pid
                    if proc.stdout is not None:
                        threading.Thread(
                            target=self._pipe_reader,
                            args=(tool.id, proc.stdout),
                            daemon=True,
                        ).start()
                    self._emit_log(tool.id, "INFO", f"Запущен скрипт скрыто (PID {pid}): {entry.name}")
                if pid:
                    with self._lock:
                        self._tracked_pids.setdefault(tool.id, set()).add(pid)
            else:
                exe_cmd = [str(entry), *extra_args]
                if tool.run_as_admin and not is_admin() and is_windows():
                    params = subprocess.list2cmdline(extra_args) if extra_args else ""
                    ok, pid_or_err, err = run_elevated(str(entry), params, cwd=cwd, show_window=show_con, wait=False)
                    if not ok:
                        raise RuntimeError(err or "Не удалось повысить права (UAC)")
                    pid = pid_or_err or None
                    self._emit_log(tool.id, "INFO", f"Запущено [UAC] (PID {pid}): {entry.name}")
                elif not tool.run_as_admin and is_admin() and is_windows():
                    pid, deelevated = launch_deelevated(exe_cmd, cwd=cwd, show_console=show_con)
                    mode_txt = "обычные права" if deelevated else "права процесса"
                    self._emit_log(tool.id, "INFO", f"Запущено ({mode_txt}, PID {pid}): {entry.name}")
                else:
                    creation_flags = 0
                    if is_windows():
                        creation_flags = (
                            subprocess.CREATE_NEW_CONSOLE if show_con else subprocess.CREATE_NO_WINDOW
                        )
                    proc = subprocess.Popen(
                        exe_cmd,
                        cwd=cwd,
                        env=clean_child_env(),
                        close_fds=True,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL if not show_con else None,
                        stderr=subprocess.DEVNULL if not show_con else None,
                        creationflags=creation_flags,
                    )
                    self._track_popen(proc)
                    pid = proc.pid
                    self._emit_log(tool.id, "INFO", f"Запущено (PID {pid}): {entry.name}")
                if pid:
                    with self._lock:
                        self._tracked_pids.setdefault(tool.id, set()).add(pid)

            time.sleep(0.25)
            self._set_status(tool.id, ToolStatus.RUNNING, f"PID: {pid}" if pid else "Работает")
        except Exception as exc:
            self._emit_log(tool.id, "ERROR", f"Ошибка запуска: {exc}")
            self._set_status(tool.id, ToolStatus.ERROR, "Ошибка запуска")
        finally:
            with self._lock:
                self._busy_tools.discard(tool.id)

    def _collect_pids_to_kill(self, tool: ToolItem) -> set[int]:
        pids: set[int] = set()
        with self._lock:
            tracked = set(self._tracked_pids.get(tool.id, set()))

        for pid in tracked:
            if psutil.pid_exists(pid):
                pids.add(pid)
                try:
                    parent = psutil.Process(pid)
                    for child in parent.children(recursive=True):
                        pids.add(child.pid)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass

        name_set = {n.strip().lower() for n in tool.process_names if n.strip()}
        if name_set:
            for proc in psutil.process_iter(["pid", "name"]):
                try:
                    pname = str(proc.info["name"] or "").lower()
                    if pname in name_set:
                        pid = int(proc.info["pid"])
                        pids.add(pid)
                        for child in proc.children(recursive=True):
                            pids.add(child.pid)
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    continue
        return pids

    def _stop_tool_sync(self, tool: ToolItem) -> None:
        with self._lock:
            self._busy_tools.add(tool.id)
        try:
            self._set_status(tool.id, ToolStatus.STOPPING, "Остановка...")
            cwd = tool.working_dir.strip() if tool.working_dir else (
                str(Path(tool.entry_path).parent) if tool.entry_path else None
            )

            # 1. Optional stop script
            if tool.stop_mode == "stop_script" and tool.stop_script_path:
                stop_p = Path(tool.stop_script_path)
                if stop_p.exists():
                    self._emit_log(tool.id, "INFO", f"Запуск скрипта остановки: {stop_p.name}")
                    try:
                        creation_flags = subprocess.CREATE_NO_WINDOW if is_windows() else 0
                        cmd = ["cmd.exe", "/c", str(stop_p)] if stop_p.suffix.lower() in (".bat", ".cmd") else [str(stop_p)]
                        subprocess.run(
                            cmd,
                            cwd=cwd if cwd and os.path.isdir(cwd) else str(stop_p.parent),
                            env=clean_child_env(),
                            timeout=10,
                            capture_output=True,
                            creationflags=creation_flags,
                        )
                    except subprocess.TimeoutExpired:
                        self._emit_log(tool.id, "WARN", "Скрипт остановки превысил таймаут (10с)")
                    except Exception as exc:
                        self._emit_log(tool.id, "WARN", f"Ошибка скрипта остановки: {exc}")

            pids = self._collect_pids_to_kill(tool)
            # Never accidentally kill ourselves
            pids.discard(os.getpid())

            if not pids:
                with self._lock:
                    self._tracked_pids[tool.id] = set()
                    self._process_counts[tool.id] = 0
                self._emit_log(tool.id, "INFO", "Процессы уже остановлены.")
                self._set_status(tool.id, ToolStatus.STOPPED, "")
                return

            if tool.stop_mode == "soft":
                self._emit_log(tool.id, "INFO", f"Мягкая остановка PIDs: {sorted(pids)}")
                procs: list[psutil.Process] = []
                for pid in pids:
                    try:
                        p = psutil.Process(pid)
                        p.terminate()
                        procs.append(p)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
                _, alive = psutil.wait_procs(procs, timeout=3.0)
                for p in alive:
                    try:
                        p.kill()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
            else:
                # taskkill_tree (also fallback cleanup after stop_script)
                self._emit_log(tool.id, "INFO", f"Остановка дерева процессов: {sorted(pids)}")
                if is_windows():
                    with self._lock:
                        roots = set(self._tracked_pids.get(tool.id, set())) | pids
                    for pid in sorted(roots):
                        if pid == os.getpid() or not psutil.pid_exists(pid):
                            continue
                        try:
                            subprocess.run(
                                ["taskkill", "/F", "/T", "/PID", str(pid)],
                                capture_output=True,
                                creationflags=subprocess.CREATE_NO_WINDOW,
                                timeout=5,
                            )
                        except Exception:
                            pass

                # Ensure remaining matched processes are gone via psutil
                remaining = self._collect_pids_to_kill(tool)
                remaining.discard(os.getpid())
                for pid in remaining:
                    try:
                        psutil.Process(pid).kill()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass

                # Also sweep by process name with taskkill /IM on Windows if still alive
                if is_windows():
                    still = self._collect_pids_to_kill(tool)
                    still.discard(os.getpid())
                    if still:
                        for pname in tool.process_names:
                            if pname.strip():
                                try:
                                    subprocess.run(
                                        ["taskkill", "/F", "/T", "/IM", pname.strip()],
                                        capture_output=True,
                                        creationflags=subprocess.CREATE_NO_WINDOW,
                                        timeout=5,
                                    )
                                except Exception:
                                    pass

            with self._lock:
                self._tracked_pids[tool.id] = set()
                self._process_counts[tool.id] = 0
            self._reap_finished_popens()
            self._emit_log(tool.id, "INFO", "Остановлено.")
            self._set_status(tool.id, ToolStatus.STOPPED, "")
        except Exception as exc:
            self._emit_log(tool.id, "ERROR", f"Ошибка остановки: {exc}")
            self._set_status(tool.id, ToolStatus.ERROR, "Ошибка остановки")
        finally:
            self._reap_finished_popens()
            with self._lock:
                self._busy_tools.discard(tool.id)
