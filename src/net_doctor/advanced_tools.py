"""Advanced Network Doctor tools: CDN speed test, ping/jitter, DNS presets, stack reset, LAN scanner, ports."""

from __future__ import annotations

import ipaddress
import re
import socket
import statistics
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Callable

import psutil

from src.action_journal import get_action_journal
from src.task_runner import run_subprocess_safe
from src.win_utils import is_admin, is_windows, run_elevated_powershell

CDN_SPEED_SOURCES: list[tuple[str, str, str]] = [
    ("disabled", "Отключено", ""),
    ("cloudflare", "Cloudflare (25 МБ)", "https://speed.cloudflare.com/__down?bytes=25000000"),
    ("hetzner", "Hetzner (10 МБ)", "https://speed.hetzner.de/10MB.bin"),
    ("ovh", "OVH (10 МБ)", "https://proof.ovh.net/files/10Mb.dat"),
]

DNS_PRESETS: list[tuple[str, str, list[str]]] = [
    ("dhcp", "DHCP (автоматически)", []),
    ("cloudflare", "Cloudflare (1.1.1.1 / 1.0.0.1)", ["1.1.1.1", "1.0.0.1"]),
    ("google", "Google (8.8.8.8 / 8.8.4.4)", ["8.8.8.8", "8.8.4.4"]),
    ("quad9", "Quad9 (9.9.9.9 / 149.112.112.112)", ["9.9.9.9", "149.112.112.112"]),
    ("yandex", "Yandex (77.88.8.8 / 77.88.8.1)", ["77.88.8.8", "77.88.8.1"]),
]


def run_cdn_download_test(
    source_id: str,
    *,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[int, float], None] | None = None,
    timeout: float = 20.0,
) -> tuple[bool, float, str]:
    """Stream download from selected public CDN and return (ok, mbps, message)."""
    url = next((u for sid, _lbl, u in CDN_SPEED_SOURCES if sid == source_id), "")
    if not url:
        return False, 0.0, "Тест скорости отключён."

    req = urllib.request.Request(url, headers={"User-Agent": "UnifiedToolLauncher/2.0"})
    t0 = time.monotonic()
    total_bytes = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            content_len = int(resp.headers.get("Content-Length") or 0)
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    return False, 0.0, "Отменено пользователем."
                chunk = resp.read(65536)
                if not chunk:
                    break
                total_bytes += len(chunk)
                elapsed = max(0.05, time.monotonic() - t0)
                mbps = (total_bytes * 8.0) / elapsed / 1_000_000.0
                if progress_cb:
                    pct = int(min(100, (total_bytes / content_len) * 100)) if content_len > 0 else 50
                    progress_cb(pct, round(mbps, 2))
                if elapsed >= timeout:
                    break
        elapsed = max(0.05, time.monotonic() - t0)
        mbps = (total_bytes * 8.0) / elapsed / 1_000_000.0
        return True, round(mbps, 2), f"{mbps:.1f} Мбит/с ({total_bytes / (1024 * 1024):.1f} МБ за {elapsed:.1f} с)"
    except Exception as exc:
        return False, 0.0, f"Ошибка теста скорости: {exc}"


def ping_once_ms(host: str, timeout_ms: int = 1000) -> float | None:
    if not is_windows():
        return None
    try:
        res = run_subprocess_safe(
            ["ping", "-n", "1", "-w", str(max(200, int(timeout_ms))), host],
            timeout=max(2.0, timeout_ms / 1000.0 + 1.5),
            encoding="cp866",
        )
        if res.returncode != 0:
            return None
        m = re.search(r"[=<]\s*(\d+)\s*(?:ms|мс)", res.stdout or "", re.IGNORECASE)
        if m:
            return float(m.group(1))
        return 0.5
    except Exception:
        return None


def compute_jitter(samples: list[float]) -> float:
    if len(samples) < 2:
        return 0.0
    diffs = [abs(samples[i] - samples[i - 1]) for i in range(1, len(samples))]
    return round(statistics.fmean(diffs), 2)


def _get_default_outbound_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("1.1.1.1", 80))
            return str(s.getsockname()[0])
    except OSError:
        return ""


_VIRTUAL_ADAPTER_MARKERS = (
    "vmware",
    "vethernet",
    "wsl",
    "hyper-v",
    "radmin",
    "virtualbox",
    "vbox",
    "loopback",
    "tap-",
    "tun",
    "zerotier",
    "tailscale",
    "wireguard",
    "hamachi",
)


def list_active_adapters() -> list[str]:
    primary_ip = _get_default_outbound_ip()
    ranked: list[tuple[int, str]] = []
    stats = psutil.net_if_stats()
    addrs = psutil.net_if_addrs()
    for name, st in stats.items():
        if not st.isup:
            continue
        low = name.lower()
        if "loopback" in low:
            continue
        ipv4s = [a.address for a in addrs.get(name, []) if a.family == socket.AF_INET and not a.address.startswith("127.")]
        if not ipv4s:
            continue
        if primary_ip and primary_ip in ipv4s:
            rank = 0
        elif any(m in low for m in _VIRTUAL_ADAPTER_MARKERS):
            rank = 2
        else:
            rank = 1
        ranked.append((rank, name))
    ranked.sort(key=lambda pair: (pair[0], pair[1].lower()))
    return [name for _r, name in ranked]


def get_adapter_dns(adapter_name: str) -> list[str]:
    if not is_windows():
        return []
    try:
        esc = adapter_name.replace("'", "''")
        ps = (
            f"$a = Get-DnsClientServerAddress -InterfaceAlias '{esc}' -AddressFamily IPv4 -ErrorAction SilentlyContinue; "
            f"$cfg = Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Services\\Tcpip\\Parameters\\Interfaces\\*' -ErrorAction SilentlyContinue "
            f"| Where-Object {{ $_.PSChildName -eq (Get-NetAdapter -Name '{esc}' -ErrorAction SilentlyContinue).InterfaceGuid }}; "
            "if ($cfg -and [string]::IsNullOrWhiteSpace($cfg.NameServer)) { '' } "
            "elseif ($a -and $a.ServerAddresses) { ($a.ServerAddresses -join ',') } else { '' }"
        )
        res = run_subprocess_safe(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            timeout=8.0,
            encoding="utf-8",
        )
        txt = (res.stdout or "").strip()
        if not txt:
            return []
        return [ip.strip() for ip in txt.split(",") if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", ip.strip())]
    except Exception:
        return []


def apply_dns_preset(adapter_name: str, dns_servers: list[str], *, log_action: bool = True) -> tuple[bool, str]:
    if not is_windows():
        return False, "Смена DNS поддерживается только в Windows."
    prev_dns = get_adapter_dns(adapter_name)
    esc = adapter_name.replace("'", "''")
    if not dns_servers:
        ps = f"Set-DnsClientServerAddress -InterfaceAlias '{esc}' -ResetServerAddresses"
        label = "DHCP"
    else:
        arr = ",".join(f"'{ip}'" for ip in dns_servers)
        ps = f"Set-DnsClientServerAddress -InterfaceAlias '{esc}' -ServerAddresses @({arr})"
        label = ", ".join(dns_servers)

    ok, msg = run_elevated_powershell(ps, timeout=25.0)

    if ok and log_action:
        get_action_journal().log(
            "dns_change",
            f"DNS {adapter_name} → {label}",
            f"Предыдущий DNS: {', '.join(prev_dns) if prev_dns else 'DHCP'}",
            undo_kind="dns_change",
            undo_payload={"adapter_name": adapter_name, "prev_dns": prev_dns},
        )
    return ok, (f"DNS адаптера «{adapter_name}» изменён на {label}." if ok else (msg or "Ошибка смены DNS."))


def reset_network_stack() -> tuple[bool, str]:
    if not is_windows():
        return False, "Поддерживается только в Windows."
    ps = (
        "ipconfig /flushdns; $e1 = $LASTEXITCODE; "
        "netsh winsock reset; $e2 = $LASTEXITCODE; "
        "netsh int ip reset; "
        "if ($e1 -eq 0 -and $e2 -eq 0) { $global:LASTEXITCODE = 0; Write-Output 'OK' }"
    )
    ok, msg = run_elevated_powershell(ps, timeout=45.0)
    get_action_journal().log(
        "network_reset",
        "Сброс сетевого стека (flushdns + winsock + ip reset)",
        msg[:300] if msg else ("OK" if ok else "Ошибка"),
        status="ok" if ok else "error",
    )
    if ok:
        return True, "Сетевой стек сброшен. Для полного эффекта рекомендуется перезагрузить ПК."
    return False, f"Ошибка сброса сети:\n{msg}"


def _detect_local_subnet() -> str | None:
    stats = psutil.net_if_stats()
    addrs = psutil.net_if_addrs()
    for name, st in stats.items():
        if not st.isup or "loopback" in name.lower():
            continue
        for a in addrs.get(name, []):
            if a.family == socket.AF_INET and not a.address.startswith(("127.", "169.254.")):
                try:
                    net = ipaddress.IPv4Network(f"{a.address}/24", strict=False)
                    return str(net)
                except ValueError:
                    continue
    return None


def scan_local_network(
    *,
    cancel_event: threading.Event | None = None,
    max_workers: int = 24,
) -> list[dict[str, str]]:
    """Bounded-concurrency ARP + ping sweep of the local /24 subnet."""
    subnet = _detect_local_subnet()
    if not subnet:
        return []
    hosts = [str(ip) for ip in ipaddress.IPv4Network(subnet).hosts()]

    alive: dict[str, float] = {}

    def _probe(ip: str) -> tuple[str, float | None]:
        if cancel_event is not None and cancel_event.is_set():
            return ip, None
        return ip, ping_once_ms(ip, timeout_ms=450)

    with ThreadPoolExecutor(max_workers=max(4, min(32, max_workers))) as pool:
        futs = [pool.submit(_probe, ip) for ip in hosts]
        for fut in as_completed(futs):
            if cancel_event is not None and cancel_event.is_set():
                break
            try:
                ip, rtt = fut.result()
                if rtt is not None:
                    alive[ip] = rtt
            except Exception:
                continue

    # Parse ARP cache for MAC addresses
    arp_mac: dict[str, str] = {}
    if is_windows():
        try:
            res = run_subprocess_safe(["arp", "-a"], timeout=8.0, encoding="cp866")
            for line in (res.stdout or "").splitlines():
                m = re.search(r"(\d+\.\d+\.\d+\.\d+)\s+([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})", line)
                if m:
                    ip, mac = m.group(1), m.group(2).replace("-", ":").upper()
                    if mac != "FF:FF:FF:FF:FF:FF":
                        arp_mac[ip] = mac
        except Exception:
            pass

    all_ips = sorted(set(alive.keys()) | {ip for ip in arp_mac if ip in hosts}, key=lambda x: ipaddress.IPv4Address(x))
    rows: list[dict[str, str]] = []
    for ip in all_ips:
        rtt_txt = f"{alive[ip]:.0f} мс" if ip in alive else "ARP"
        rows.append({"ip": ip, "mac": arp_mac.get(ip, "—"), "ping": rtt_txt})
    return rows


@dataclass
class PortEntry:
    proto: str
    local_addr: str
    remote_addr: str
    status: str
    pid: int
    process_name: str
    exe_path: str


def list_listening_ports() -> list[PortEntry]:
    entries: list[PortEntry] = []
    proc_cache: dict[int, tuple[str, str]] = {}
    try:
        conns = psutil.net_connections(kind="inet")
    except (psutil.AccessDenied, OSError):
        return entries

    for c in conns:
        pid = int(c.pid or 0)
        if pid not in proc_cache:
            if pid > 0:
                try:
                    p = psutil.Process(pid)
                    proc_cache[pid] = (p.name() or "", p.exe() or "")
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    proc_cache[pid] = ("", "")
            else:
                proc_cache[pid] = ("System", "")
        pname, pexe = proc_cache[pid]
        proto = "TCP" if c.type == socket.SOCK_STREAM else "UDP"
        laddr = f"{c.laddr.ip}:{c.laddr.port}" if c.laddr else "—"
        raddr = f"{c.raddr.ip}:{c.raddr.port}" if c.raddr else "—"
        status = c.status if c.status and c.status != "NONE" else ("LISTEN" if proto == "UDP" else "—")
        entries.append(
            PortEntry(
                proto=proto,
                local_addr=laddr,
                remote_addr=raddr,
                status=status,
                pid=pid,
                process_name=pname,
                exe_path=pexe,
            )
        )
    entries.sort(key=lambda e: (0 if e.status == "LISTEN" else 1, e.proto, e.local_addr))
    return entries
