"""System Monitor backend: CPU, RAM, disk I/O, network I/O, GPU/temps (WMI), and process list."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any

import psutil

from src.action_journal import get_action_journal
from src.process_manager import PROTECTED_SYSTEM_PROCESSES
from src.task_runner import run_powershell_json
from src.win_utils import is_admin, is_windows, run_elevated


@dataclass
class SystemSnapshot:
    timestamp: float
    cpu_percent: float
    cpu_per_core: list[float]
    ram_percent: float
    ram_used_gb: float
    ram_total_gb: float
    disk_read_mb_s: float
    disk_write_mb_s: float
    net_recv_mb_s: float
    net_sent_mb_s: float
    disks: list[dict[str, Any]] = field(default_factory=list)
    gpu_summary: str = ""
    temperatures: list[tuple[str, float]] = field(default_factory=list)


def probe_gpu_info() -> str:
    if not is_windows():
        return ""
    data = run_powershell_json(
        "Get-CimInstance Win32_VideoController | "
        "Select-Object -Property Name,AdapterRAM | ConvertTo-Json -Compress",
        timeout=8.0,
    )
    if not data:
        return ""
    items = data if isinstance(data, list) else [data]
    parts: list[str] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        name = str(it.get("Name") or "").strip()
        ram = int(it.get("AdapterRAM") or 0)
        if name:
            if ram > 0:
                parts.append(f"{name} ({ram / (1024**3):.1f} ГБ)")
            else:
                parts.append(name)
    return " · ".join(parts)


def probe_temperatures() -> list[tuple[str, float]]:
    """Query WMI/CIM thermal zones; returns empty list if sensors are unavailable."""
    if not is_windows():
        return []
    out: list[tuple[str, float]] = []
    data = run_powershell_json(
        "Get-CimInstance -Namespace root\\wmi -ClassName MSAcpi_ThermalZoneTemperature | "
        "Select-Object -Property InstanceName,CurrentTemperature | ConvertTo-Json -Compress",
        timeout=6.0,
    )
    if data:
        items = data if isinstance(data, list) else [data]
        for idx, it in enumerate(items, start=1):
            if not isinstance(it, dict):
                continue
            raw = float(it.get("CurrentTemperature") or 0.0)
            if raw > 2000:  # tenths of Kelvin
                c = (raw / 10.0) - 273.15
                if 0.0 <= c <= 125.0:
                    name = str(it.get("InstanceName") or f"Зона {idx}").split("_")[-1]
                    out.append((name or f"Зона {idx}", round(c, 1)))
    return out


class SystemMonitorCollector:
    """Stateful collector computing disk/network throughput rates cleanly without blocking UI."""

    def __init__(self) -> None:
        self._last_time = 0.0
        self._last_disk = None
        self._last_net = None
        try:
            psutil.cpu_percent(interval=None, percpu=True)
        except Exception:
            pass

    def sample(self, *, gpu_summary: str = "", temperatures: list[tuple[str, float]] | None = None) -> SystemSnapshot:
        now = time.monotonic()
        dt = max(0.2, now - self._last_time) if self._last_time > 0 else 1.0

        is_first = self._last_time == 0.0
        if is_first:
            per_core = [float(v) for v in psutil.cpu_percent(interval=0.15, percpu=True)]
        else:
            per_core = [float(v) for v in psutil.cpu_percent(interval=None, percpu=True)]
        cpu_total = round(sum(per_core) / len(per_core), 1) if per_core else 0.0

        mem = psutil.virtual_memory()
        ram_used = round((mem.total - mem.available) / (1024**3), 2)
        ram_total = round(mem.total / (1024**3), 2)

        disk_r = 0.0
        disk_w = 0.0
        try:
            dio = psutil.disk_io_counters()
            if dio is not None:
                if self._last_disk is not None:
                    disk_r = max(0.0, (dio.read_bytes - self._last_disk.read_bytes) / dt / (1024 * 1024))
                    disk_w = max(0.0, (dio.write_bytes - self._last_disk.write_bytes) / dt / (1024 * 1024))
                self._last_disk = dio
        except Exception:
            pass

        net_r = 0.0
        net_s = 0.0
        try:
            nio = psutil.net_io_counters()
            if nio is not None:
                if self._last_net is not None:
                    net_r = max(0.0, (nio.bytes_recv - self._last_net.bytes_recv) / dt / (1024 * 1024))
                    net_s = max(0.0, (nio.bytes_sent - self._last_net.bytes_sent) / dt / (1024 * 1024))
                self._last_net = nio
        except Exception:
            pass

        disks: list[dict[str, Any]] = []
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in (part.opts or "").lower():
                continue
            try:
                u = psutil.disk_usage(part.mountpoint)
                disks.append(
                    {
                        "drive": part.device.rstrip("\\"),
                        "percent": round(u.percent, 1),
                        "free_gb": round(u.free / (1024**3), 1),
                        "total_gb": round(u.total / (1024**3), 1),
                    }
                )
            except OSError:
                continue

        self._last_time = now
        return SystemSnapshot(
            timestamp=now,
            cpu_percent=cpu_total,
            cpu_per_core=per_core,
            ram_percent=round(mem.percent, 1),
            ram_used_gb=ram_used,
            ram_total_gb=ram_total,
            disk_read_mb_s=round(disk_r, 2),
            disk_write_mb_s=round(disk_w, 2),
            net_recv_mb_s=round(net_r, 2),
            net_sent_mb_s=round(net_s, 2),
            disks=disks,
            gpu_summary=gpu_summary,
            temperatures=list(temperatures or []),
        )


_PROC_STATIC_CACHE: dict[tuple[int, float], tuple[str, str]] = {}


def list_top_processes(limit: int = 200) -> list[dict[str, Any]]:
    raw_rows: list[tuple[float, float, int, str, float]] = []
    alive_keys: set[tuple[int, float]] = set()
    for proc in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info", "create_time"]):
        try:
            info = proc.info
            pid = int(info["pid"])
            ctime = float(info.get("create_time") or 0.0)
            alive_keys.add((pid, ctime))
            mem = info.get("memory_info")
            rss_mb = round((getattr(mem, "rss", 0) or 0) / (1024 * 1024), 1)
            cpu_pct = round(float(info.get("cpu_percent") or 0.0), 1)
            raw_rows.append((rss_mb, cpu_pct, pid, str(info.get("name") or ""), ctime))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    # Prune dead processes from static cache
    if len(_PROC_STATIC_CACHE) > 512:
        for key in list(_PROC_STATIC_CACHE.keys()):
            if key not in alive_keys:
                _PROC_STATIC_CACHE.pop(key, None)

    raw_rows.sort(key=lambda r: (r[0], r[1]), reverse=True)
    top_slice = raw_rows[: max(20, int(limit))]
    rows: list[dict[str, Any]] = []
    for rss_mb, cpu_pct, pid, name, ctime in top_slice:
        ckey = (pid, ctime)
        cached = _PROC_STATIC_CACHE.get(ckey)
        if cached is None:
            user = ""
            exe = ""
            try:
                p = psutil.Process(pid)
                user = str(p.username() or "").split("\\")[-1]
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
            try:
                p = psutil.Process(pid)
                exe = str(p.exe() or "")
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                pass
            cached = (user, exe)
            _PROC_STATIC_CACHE[ckey] = cached
        rows.append(
            {
                "pid": pid,
                "name": name,
                "cpu": cpu_pct,
                "ram_mb": rss_mb,
                "user": cached[0],
                "exe": cached[1],
            }
        )
    return rows


def terminate_process(pid: int, *, tree: bool = False, allow_uac: bool = True) -> tuple[bool, str]:
    pid = int(pid)
    if pid <= 4 or pid == os.getpid():
        return False, f"Защищённый PID: {pid}"
    name = ""
    try:
        p = psutil.Process(pid)
        name = (p.name() or "").strip()
        if name.lower() in PROTECTED_SYSTEM_PROCESSES:
            return False, f"Защищённый системный процесс: {name}"
        if tree:
            for ch in p.children(recursive=True):
                try:
                    ch.terminate()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
        p.terminate()
        try:
            p.wait(timeout=2.0)
        except psutil.TimeoutExpired:
            p.kill()
        get_action_journal().log("process_kill", f"Завершён процесс {name} (PID {pid})", f"tree={tree}")
        return True, f"Процесс {name} (PID {pid}) завершён."
    except psutil.NoSuchProcess:
        return True, "Процесс уже завершён."
    except psutil.AccessDenied:
        if allow_uac and is_windows() and not is_admin():
            params = f"/F {'/T ' if tree else ''}/PID {pid}"
            ok, _code, err = run_elevated("taskkill.exe", params, show_window=False, wait=True, timeout=15.0)
            get_action_journal().log(
                "process_kill_uac",
                f"Завершён процесс [UAC] {name or pid}",
                f"PID {pid}, ok={ok}",
                status="ok" if ok else "error",
            )
            return ok, ("Процесс завершён с правами администратора." if ok else err)
        return False, "Недостаточно прав для завершения процесса."
    except Exception as exc:
        return False, str(exc)
