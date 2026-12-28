import json
import os
import threading
import time
from typing import Any, Dict, List, Optional

MAX_HISTORY_ITEMS = 50
_IO_LOCK = threading.Lock()


def _write_json_atomic(path: str, payload: Any) -> None:
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def get_app_data_dir() -> str:
    override = os.environ.get("UTL_DATA_DIR")
    if override:
        path = os.path.join(override, "net_doctor")
        os.makedirs(path, exist_ok=True)
        return path
    try:
        from src import paths as app_paths

        data_dir = app_paths.get_data_dir()
        path = os.path.join(str(data_dir), "net_doctor")
        os.makedirs(path, exist_ok=True)
        return path
    except Exception:
        pass
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "UnifiedToolLauncher", "net_doctor")
    os.makedirs(path, exist_ok=True)
    return path


def _history_path() -> str:
    return os.path.join(get_app_data_dir(), "history.json")


def _settings_path() -> str:
    return os.path.join(get_app_data_dir(), "settings.json")


def load_settings() -> Dict[str, Any]:
    defaults = {"theme": "dark", "lang": "ru"}
    try:
        p = _settings_path()
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                theme = data.get("theme", "dark")
                lang = data.get("lang", "ru")
                return {
                    "theme": theme if theme in ("dark", "light", "auto") else "dark",
                    "lang": lang if lang in ("ru", "en") else "ru",
                }
    except Exception:
        pass
    return defaults


def save_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
    cur = load_settings()
    if settings.get("theme") in ("dark", "light", "auto"):
        cur["theme"] = settings["theme"]
    if settings.get("lang") in ("ru", "en"):
        cur["lang"] = settings["lang"]
    try:
        with _IO_LOCK:
            _write_json_atomic(_settings_path(), cur)
    except Exception:
        pass
    return cur


def load_history() -> List[Dict[str, Any]]:
    try:
        p = _history_path()
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                items = json.load(f)
            if isinstance(items, list):
                return items[:MAX_HISTORY_ITEMS]
    except Exception:
        pass
    return []


def clear_history() -> None:
    try:
        p = _history_path()
        if os.path.exists(p):
            os.remove(p)
    except Exception:
        pass


def build_snapshot(data: Dict[str, Any], analysis: Dict[str, Any]) -> Dict[str, Any]:
    wifi = data.get("wifi") or {}
    gw = data.get("gateway_health") or {}
    ext = data.get("external_health") or {}
    bb = data.get("bufferbloat") or {}
    prof = data.get("network_profile") or {}
    dns_list = data.get("dns_benchmark") or []
    best_dns = min((d["latency_ms"] for d in dns_list if d.get("latency_ms", 999) < 800), default=0.0)

    return {
        "id": f"audit_{int(time.time() * 1000)}",
        "timestamp": data.get("timestamp") or time.strftime("%Y-%m-%d %H:%M:%S"),
        "ssid": wifi.get("ssid", ""),
        "is_ethernet": bool(wifi.get("is_ethernet", False)),
        "band": wifi.get("band", ""),
        "channel": int(wifi.get("channel") or 0),
        "score": int(analysis.get("score") or 0),
        "issues_count": int(analysis.get("total_issues") or 0),
        "signal_percent": int(wifi.get("signal_percent") or 0),
        "rssi_dbm": int(wifi.get("rssi_dbm") or 0),
        "rx_rate_mbps": int(wifi.get("rx_rate_mbps") or 0),
        "lan_avg_ms": float(gw.get("avg_ms") or 0.0),
        "lan_jitter_ms": float(gw.get("jitter_ms") or 0.0),
        "lan_loss": float(gw.get("packet_loss_percent") or 0.0),
        "wan_avg_ms": float(ext.get("avg_ms") or 0.0),
        "wan_loss": float(ext.get("loss_percent") or 0.0),
        "speedtest_done": bool(bb.get("tested", False)),
        "download_mbps": float(bb.get("download_mbps") or 0.0),
        "upload_mbps": float(bb.get("upload_mbps") or 0.0),
        "bufferbloat_grade": str(bb.get("grade") or "—"),
        "bufferbloat_delta_ms": float(bb.get("delta_ms") or 0.0),
        "profile": str(prof.get("category") or "Unknown"),
        "best_dns_ms": round(float(best_dns), 1),
    }


def save_audit(data: Dict[str, Any], analysis: Dict[str, Any]) -> Dict[str, Any]:
    snap = build_snapshot(data, analysis)
    with _IO_LOCK:
        items = load_history()
        items.insert(0, snap)
        items = items[:MAX_HISTORY_ITEMS]
        try:
            _write_json_atomic(_history_path(), items)
        except Exception:
            pass
    return snap


def update_latest_with_speedtest(
    speedtest_result: Dict[str, Any],
    *,
    audit_id: Optional[str] = None,
    ssid: str = "",
    score: Optional[int] = None,
    issues_count: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    if not speedtest_result.get("tested"):
        return None
    dl = float(speedtest_result.get("download_mbps") or 0.0)
    ul = float(speedtest_result.get("upload_mbps") or 0.0)
    grade = str(speedtest_result.get("grade") or "—")
    delta_ms = float(speedtest_result.get("delta_ms") or 0.0)
    idle_ms = float(speedtest_result.get("idle_latency_ms") or 0.0)

    with _IO_LOCK:
        items = load_history()
        target: Optional[Dict[str, Any]] = None
        if audit_id:
            target = next((it for it in items if it.get("id") == audit_id), None)
        if target is None and items and not items[0].get("speedtest_done"):
            target = items[0]

        if target is not None:
            target["speedtest_done"] = True
            target["download_mbps"] = dl
            target["upload_mbps"] = ul
            target["bufferbloat_grade"] = grade
            target["bufferbloat_delta_ms"] = delta_ms
            if score is not None:
                target["score"] = int(score)
            if issues_count is not None:
                target["issues_count"] = int(issues_count)
            saved = target
        else:
            saved = {
                "id": f"speed_{int(time.time() * 1000)}",
                "timestamp": speedtest_result.get("timestamp") or time.strftime("%Y-%m-%d %H:%M:%S"),
                "ssid": ssid or "Speedtest",
                "is_ethernet": False,
                "band": "",
                "channel": 0,
                "score": int(score or 0),
                "issues_count": int(issues_count or 0),
                "signal_percent": 0,
                "rssi_dbm": 0,
                "rx_rate_mbps": 0,
                "lan_avg_ms": 0.0,
                "lan_jitter_ms": 0.0,
                "lan_loss": 0.0,
                "wan_avg_ms": idle_ms,
                "wan_loss": 0.0,
                "speedtest_done": True,
                "download_mbps": dl,
                "upload_mbps": ul,
                "bufferbloat_grade": grade,
                "bufferbloat_delta_ms": delta_ms,
                "profile": "Unknown",
                "best_dns_ms": 0.0,
            }
            items.insert(0, saved)
            items = items[:MAX_HISTORY_ITEMS]

        try:
            _write_json_atomic(_history_path(), items)
        except Exception:
            pass
    return saved


def compare_audits(before_rec: Dict[str, Any], after_rec: Dict[str, Any]) -> Dict[str, Any]:
    """Сравнение двух снимков аудита («До / После») с расчётом дельт."""
    def _d(key: str) -> float:
        return round(float(after_rec.get(key) or 0.0) - float(before_rec.get(key) or 0.0), 2)

    score_d = int(after_rec.get("score") or 0) - int(before_rec.get("score") or 0)
    lan_d = _d("lan_avg_ms")
    jit_d = _d("lan_jitter_ms")
    wan_d = _d("wan_avg_ms")
    dl_d = _d("download_mbps")
    ul_d = _d("upload_mbps")

    both_have_speed = bool(
        before_rec.get("speedtest_done", float(before_rec.get("download_mbps") or 0.0) > 0.0)
        and after_rec.get("speedtest_done", float(after_rec.get("download_mbps") or 0.0) > 0.0)
    )

    if score_d > 0 or (lan_d < -0.5 and score_d >= 0) or (both_have_speed and dl_d > 10):
        verdict = "improved"
    elif score_d < 0 or lan_d > 2.0:
        verdict = "regressed"
    else:
        verdict = "unchanged"

    return {
        "before_time": before_rec.get("timestamp", ""),
        "after_time": after_rec.get("timestamp", ""),
        "score_delta": score_d,
        "lan_ping_delta": lan_d,
        "jitter_delta": jit_d,
        "wan_ping_delta": wan_d,
        "download_delta": dl_d,
        "upload_delta": ul_d,
        "issues_delta": int(after_rec.get("issues_count") or 0) - int(before_rec.get("issues_count") or 0),
        "verdict": verdict,
    }
