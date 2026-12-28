import http.client
import ssl
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from . import scanner

DOWNLOAD_TARGETS: List[Tuple[str, str]] = [
    ("speed.cloudflare.com", "/__down?bytes=25000000"),
    ("proof.ovh.net", "/files/10Mb.dat"),
    ("ash-speed.hetzner.com", "/100MB.bin"),
]

UPLOAD_TARGETS: List[Tuple[str, str]] = [
    ("speed.cloudflare.com", "/__up"),
    ("postman-echo.com", "/post"),
]


def _make_ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _open_https_conn(host: str, timeout: float = 8.0) -> http.client.HTTPSConnection:
    return http.client.HTTPSConnection(host, 443, timeout=timeout, context=_make_ssl_context())


def _safe_close(conn: Optional[http.client.HTTPSConnection]) -> None:
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass


def grade_waveform_bufferbloat(delta_ms: float) -> str:
    """Оценка Bufferbloat по шкале Waveform (по максимальному росту задержки под нагрузкой)."""
    if delta_ms < 5.0:
        return "A+"
    if delta_ms < 15.0:
        return "A"
    if delta_ms < 30.0:
        return "B"
    if delta_ms < 60.0:
        return "C"
    if delta_ms < 150.0:
        return "D"
    return "F"


def _ping_loop(
    target_ip: str, stop_ev: threading.Event, out_samples: List[Optional[float]], interval_sec: float = 0.18
) -> None:
    while not stop_ev.is_set():
        t0 = time.perf_counter()
        ms = scanner.ping_once(target_ip, timeout_ms=1000)
        if not stop_ev.is_set():
            out_samples.append(ms)
        dt = time.perf_counter() - t0
        stop_ev.wait(max(0.05, interval_sec - dt))


def run_speedtest_and_bufferbloat(
    target_ping: str = "1.1.1.1",
    phase_duration_sec: float = 6.5,
    streams: int = 4,
    progress_callback=None,
) -> Dict[str, Any]:
    """
    Полноценный многопоточный Speedtest (Download + Upload) и честный тест Bufferbloat
    с измерением задержки под реальной нагрузкой.
    """
    def report(pct: int, text: str, live: Optional[Dict[str, Any]] = None) -> None:
        if progress_callback:
            try:
                progress_callback(pct, text, live)
            except TypeError:
                progress_callback(pct, text)

    # 1. Замер задержки в покое (Idle)
    ping_target = target_ping
    report(5, f"Замер пинга в покое ({ping_target}, 15 пакетов)...")
    idle_samples: List[Optional[float]] = []
    for i in range(15):
        idle_samples.append(scanner.ping_once(ping_target, timeout_ms=900))
        if i < 14:
            time.sleep(0.04)
    idle_stats = scanner._compute_ping_stats(idle_samples, ping_target)

    if idle_stats["packets_received"] == 0 and ping_target == "1.1.1.1":
        fallback_target = "8.8.8.8"
        report(10, f"Нет ответа от 1.1.1.1, пробую резервный {fallback_target}...")
        fb_samples: List[Optional[float]] = []
        for i in range(10):
            fb_samples.append(scanner.ping_once(fallback_target, timeout_ms=900))
            if i < 9:
                time.sleep(0.04)
        fb_stats = scanner._compute_ping_stats(fb_samples, fallback_target)
        if fb_stats["packets_received"] > 0:
            ping_target = fallback_target
            idle_stats = fb_stats

    has_icmp = idle_stats["packets_received"] > 0
    idle_ms = idle_stats["avg_ms"]

    # 2. Многопоточное скачивание (Download) + Loaded WAN Ping
    report(18, "Многопоточный тест скачивания (Download) и пинга под нагрузкой...")
    dl_stop = threading.Event()
    dl_lock = threading.Lock()
    dl_bytes = [0]
    dl_total_bytes = [0]
    dl_used_hosts: List[str] = []
    dl_errors: List[str] = []
    dl_warmup_sec = 0.7
    dl_start = time.perf_counter()
    dl_end = dl_start + phase_duration_sec
    dl_ping_samples: List[Optional[float]] = []
    dl_series: List[float] = []

    def _dl_worker() -> None:
        target_idx = 0
        conn: Optional[http.client.HTTPSConnection] = None
        connected_host = ""
        try:
            while not dl_stop.is_set() and time.perf_counter() < dl_end:
                host, path = DOWNLOAD_TARGETS[target_idx % len(DOWNLOAD_TARGETS)]
                try:
                    if conn is None or connected_host != host:
                        _safe_close(conn)
                        conn = _open_https_conn(host, timeout=8.0)
                        connected_host = host
                    conn.request(
                        "GET",
                        path,
                        headers={
                            "User-Agent": "WiFiDoctor/3.0",
                            "Connection": "keep-alive",
                        },
                    )
                    resp = conn.getresponse()
                    if resp.status >= 400:
                        resp.read(1024)
                        raise RuntimeError(f"HTTP {resp.status} ({host})")
                    got_any = False
                    while not dl_stop.is_set() and time.perf_counter() < dl_end:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        got_any = True
                        n = len(chunk)
                        with dl_lock:
                            dl_total_bytes[0] += n
                            if time.perf_counter() - dl_start >= dl_warmup_sec:
                                dl_bytes[0] += n
                    if got_any:
                        with dl_lock:
                            if host not in dl_used_hosts:
                                dl_used_hosts.append(host)
                    else:
                        raise RuntimeError(f"Пустой ответ ({host})")
                except Exception as exc:
                    with dl_lock:
                        if len(dl_errors) < 8:
                            dl_errors.append(f"DL {host}: {exc}")
                    _safe_close(conn)
                    conn = None
                    connected_host = ""
                    target_idx += 1
                    dl_stop.wait(0.12)
        finally:
            _safe_close(conn)

    ping_t = threading.Thread(target=_ping_loop, args=(ping_target, dl_stop, dl_ping_samples, 0.18), daemon=True)
    dl_threads = [threading.Thread(target=_dl_worker, daemon=True) for _ in range(streams)]
    ping_t.start()
    for t in dl_threads:
        t.start()

    while time.perf_counter() < dl_end:
        time.sleep(0.35)
        now = time.perf_counter()
        elapsed_eff = max(0.2, now - dl_start - dl_warmup_sec)
        elapsed_total = max(0.2, now - dl_start)
        with dl_lock:
            b = dl_bytes[0]
            bt = dl_total_bytes[0]
        if b > 0:
            cur_mbps = round((b * 8.0) / (elapsed_eff * 1_000_000.0), 1)
        elif bt > 0:
            cur_mbps = round((bt * 8.0) / (elapsed_total * 1_000_000.0), 1)
        else:
            cur_mbps = 0.0
        dl_series.append(cur_mbps)
        pct = 18 + int(min(1.0, (now - dl_start) / phase_duration_sec) * 34)
        cur_p = next((x for x in reversed(dl_ping_samples) if x is not None), idle_ms)
        report(pct, f"Скачивание: {cur_mbps} Мбит/с • Пинг под нагрузкой: {cur_p:.1f} мс", {
            "phase": "download",
            "mbps": cur_mbps,
            "ping_ms": round(cur_p, 1),
        })

    dl_stop.set()
    for t in dl_threads:
        t.join(timeout=1.0)
    ping_t.join(timeout=1.0)

    dl_stop_ts = time.perf_counter()
    dl_elapsed_eff = max(0.5, dl_stop_ts - dl_start - dl_warmup_sec)
    dl_elapsed_total = max(0.5, dl_stop_ts - dl_start)
    with dl_lock:
        final_dl_bytes = dl_bytes[0]
        final_dl_total = dl_total_bytes[0]
    if final_dl_bytes > 0:
        download_mbps = round((final_dl_bytes * 8.0) / (dl_elapsed_eff * 1_000_000.0), 1)
    elif final_dl_total > 0:
        download_mbps = round((final_dl_total * 8.0) / (dl_elapsed_total * 1_000_000.0), 1)
    else:
        download_mbps = 0.0

    dl_ping_stats = scanner._compute_ping_stats(dl_ping_samples, ping_target)
    dl_loaded_ms = dl_ping_stats["avg_ms"] if dl_ping_stats["packets_received"] > 0 else idle_ms
    dl_delta_ms = max(0.0, round(dl_loaded_ms - idle_ms, 2)) if has_icmp else 0.0

    # Небольшая пауза на разгрузку очереди
    time.sleep(0.5)

    # 3. Многопоточная отдача (Upload) + Loaded WAN Ping
    report(56, "Многопоточный тест отдачи (Upload) и пинга под нагрузкой...")
    ul_stop = threading.Event()
    ul_lock = threading.Lock()
    ul_bytes = [0]
    ul_total_bytes = [0]
    ul_used_hosts: List[str] = []
    ul_errors: List[str] = []
    ul_warmup_sec = 0.6
    ul_start = time.perf_counter()
    ul_end = ul_start + phase_duration_sec
    ul_ping_samples: List[Optional[float]] = []
    ul_series: List[float] = []
    payload_sizes = (256 * 1024, 512 * 1024, 1_000_000)
    payloads = {sz: b"\x5a" * sz for sz in payload_sizes}

    def _ul_worker() -> None:
        target_idx = 0
        size_idx = 0
        conn: Optional[http.client.HTTPSConnection] = None
        connected_host = ""
        try:
            while not ul_stop.is_set() and time.perf_counter() < ul_end:
                host, path = UPLOAD_TARGETS[target_idx % len(UPLOAD_TARGETS)]
                payload = payloads[payload_sizes[size_idx]]
                try:
                    if conn is None or connected_host != host:
                        _safe_close(conn)
                        conn = _open_https_conn(host, timeout=8.0)
                        connected_host = host
                    t_req = time.perf_counter()
                    conn.request(
                        "POST",
                        path,
                        body=payload,
                        headers={
                            "User-Agent": "WiFiDoctor/3.0",
                            "Content-Type": "application/octet-stream",
                            "Connection": "keep-alive",
                        },
                    )
                    resp = conn.getresponse()
                    resp.read()
                    if resp.status >= 400:
                        raise RuntimeError(f"HTTP {resp.status} ({host})")
                    req_dt = time.perf_counter() - t_req
                    n = len(payload)
                    with ul_lock:
                        ul_total_bytes[0] += n
                        if time.perf_counter() - ul_start >= ul_warmup_sec:
                            ul_bytes[0] += n
                        if host not in ul_used_hosts:
                            ul_used_hosts.append(host)
                    if req_dt < 0.15 and size_idx < len(payload_sizes) - 1:
                        size_idx += 1
                except Exception as exc:
                    with ul_lock:
                        if len(ul_errors) < 8:
                            ul_errors.append(f"UL {host}: {exc}")
                    _safe_close(conn)
                    conn = None
                    connected_host = ""
                    target_idx += 1
                    ul_stop.wait(0.12)
        finally:
            _safe_close(conn)

    ping_u = threading.Thread(target=_ping_loop, args=(ping_target, ul_stop, ul_ping_samples, 0.18), daemon=True)
    ul_threads = [threading.Thread(target=_ul_worker, daemon=True) for _ in range(streams)]
    ping_u.start()
    for t in ul_threads:
        t.start()

    while time.perf_counter() < ul_end:
        time.sleep(0.35)
        now = time.perf_counter()
        elapsed_eff = max(0.2, now - ul_start - ul_warmup_sec)
        elapsed_total = max(0.2, now - ul_start)
        with ul_lock:
            b = ul_bytes[0]
            bt = ul_total_bytes[0]
        if b > 0:
            cur_mbps = round((b * 8.0) / (elapsed_eff * 1_000_000.0), 1)
        elif bt > 0:
            cur_mbps = round((bt * 8.0) / (elapsed_total * 1_000_000.0), 1)
        else:
            cur_mbps = 0.0
        ul_series.append(cur_mbps)
        pct = 56 + int(min(1.0, (now - ul_start) / phase_duration_sec) * 39)
        cur_p = next((x for x in reversed(ul_ping_samples) if x is not None), idle_ms)
        report(pct, f"Отдача: {cur_mbps} Мбит/с • Пинг под нагрузкой: {cur_p:.1f} мс", {
            "phase": "upload",
            "mbps": cur_mbps,
            "ping_ms": round(cur_p, 1),
        })

    ul_stop.set()
    for t in ul_threads:
        t.join(timeout=1.0)
    ping_u.join(timeout=1.0)

    ul_stop_ts = time.perf_counter()
    ul_elapsed_eff = max(0.5, ul_stop_ts - ul_start - ul_warmup_sec)
    ul_elapsed_total = max(0.5, ul_stop_ts - ul_start)
    with ul_lock:
        final_ul_bytes = ul_bytes[0]
        final_ul_total = ul_total_bytes[0]
    if final_ul_bytes > 0:
        upload_mbps = round((final_ul_bytes * 8.0) / (ul_elapsed_eff * 1_000_000.0), 1)
    elif final_ul_total > 0:
        upload_mbps = round((final_ul_total * 8.0) / (ul_elapsed_total * 1_000_000.0), 1)
    else:
        upload_mbps = 0.0

    ul_ping_stats = scanner._compute_ping_stats(ul_ping_samples, ping_target)
    ul_loaded_ms = ul_ping_stats["avg_ms"] if ul_ping_stats["packets_received"] > 0 else idle_ms
    ul_delta_ms = max(0.0, round(ul_loaded_ms - idle_ms, 2)) if has_icmp else 0.0

    max_delta = max(dl_delta_ms, ul_delta_ms)
    used_hosts = list(dict.fromkeys(dl_used_hosts + ul_used_hosts))
    used_host = ", ".join(used_hosts) if used_hosts else ""

    if download_mbps <= 0.0 and upload_mbps <= 0.0:
        all_errs = dl_errors + ul_errors
        err_msg = all_errs[0] if all_errs else "Не удалось передать данные ни на один сервер теста скорости."
        result = {
            "tested": False,
            "error": err_msg,
            "server": used_host,
            "target_ping": ping_target,
            "download_mbps": 0.0,
            "upload_mbps": 0.0,
            "idle_latency_ms": round(idle_ms, 2),
            "idle_jitter_ms": round(idle_stats["jitter_ms"], 2),
            "download_latency_ms": 0.0,
            "upload_latency_ms": 0.0,
            "loaded_latency_ms": 0.0,
            "download_delta_ms": 0.0,
            "upload_delta_ms": 0.0,
            "delta_ms": 0.0,
            "bufferbloat_detected": False,
            "grade": "—",
            "dl_series": dl_series[-24:],
            "ul_series": ul_series[-24:],
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        report(100, f"Ошибка Speedtest: {err_msg}")
        return result

    grade = grade_waveform_bufferbloat(max_delta) if has_icmp else "—"

    result = {
        "tested": True,
        "error": "",
        "server": used_host,
        "target_ping": ping_target,
        "download_mbps": download_mbps,
        "upload_mbps": upload_mbps,
        "idle_latency_ms": round(idle_ms, 2),
        "idle_jitter_ms": round(idle_stats["jitter_ms"], 2),
        "download_latency_ms": round(dl_loaded_ms, 2),
        "upload_latency_ms": round(ul_loaded_ms, 2),
        "loaded_latency_ms": round(max(dl_loaded_ms, ul_loaded_ms), 2),
        "download_delta_ms": dl_delta_ms,
        "upload_delta_ms": ul_delta_ms,
        "delta_ms": max_delta,
        "bufferbloat_detected": has_icmp and max_delta >= 30.0,
        "grade": grade,
        "dl_series": dl_series[-24:],
        "ul_series": ul_series[-24:],
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    report(100, f"Готово: ↓ {download_mbps} / ↑ {upload_mbps} Мбит/с • Bufferbloat {grade}")
    return result
