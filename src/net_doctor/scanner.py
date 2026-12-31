import json
import os
import random
import re
import socket
import struct
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

import psutil
from src.win_utils import clean_child_env

# База OUI для распознавания вендоров роутеров и сетевых устройств
OUI_DATABASE = {
    "00:1A:2B": "Ayecom",
    "00:50:56": "VMware",
    "00:0C:29": "VMware",
    "08:00:27": "Oracle VirtualBox",
    "B8:27:EB": "Raspberry Pi",
    "DC:A6:32": "Raspberry Pi",
    "E4:5F:01": "Raspberry Pi",
    "28:CD:C1": "Apple",
    "F0:18:98": "Apple",
    "AC:BC:32": "Apple",
    "3C:06:30": "Apple",
    "F4:D4:88": "Apple",
    "00:25:00": "Apple",
    "A4:83:E7": "Apple",
    "DC:A9:04": "Apple",
    "BC:D0:74": "Samsung",
    "50:01:D9": "Samsung",
    "78:47:1D": "Samsung",
    "94:8B:C1": "Samsung",
    "48:55:19": "Xiaomi",
    "64:09:80": "Xiaomi",
    "04:CF:8C": "Xiaomi",
    "7C:1D:D9": "Xiaomi",
    "28:6C:07": "Xiaomi",
    "50:EC:50": "TP-Link",
    "60:32:B1": "TP-Link",
    "E8:48:B8": "TP-Link",
    "98:48:27": "TP-Link",
    "C0:25:E9": "TP-Link",
    "B0:95:75": "TP-Link",
    "1C:61:B4": "TP-Link",
    "B4:B0:24": "TP-Link / Mercusys",
    "C4:71:54": "Mercusys / TP-Link",
    "54:AF:97": "Huawei",
    "E0:CC:7A": "Huawei",
    "00:1E:10": "Huawei",
    "70:8C:B6": "Huawei / Honor",
    "AC:E3:42": "Huawei",
    "38:D5:47": "ASUS",
    "04:D9:F5": "ASUS",
    "2C:FD:A1": "ASUS",
    "AC:9E:17": "ASUS / Intel",
    "9C:2A:70": "Intel",
    "16:B6:A9": "Intel",
    "EA:F6:B3": "Intel",
    "E8:BF:B8": "Intel",
    "8C:8D:28": "Intel",
    "A4:C3:F0": "Intel",
    "34:13:E8": "Intel",
    "D0:AB:D5": "Intel",
    "DC:41:A9": "Intel",
    "CC:28:AA": "Realtek",
    "00:E0:4C": "Realtek",
    "54:04:A6": "ASUSTek / Realtek",
    "50:2B:73": "Keenetic",
    "28:28:5D": "Keenetic",
    "EC:43:F6": "Keenetic",
    "52:FF:20": "Keenetic",
    "E4:18:6B": "Keenetic",
    "A0:CF:F5": "Sercomm / МГТС GPON",
    "EC:4C:4D": "Sercomm / МГТС GPON",
    "78:94:B4": "Sercomm",
    "E4:CA:12": "Sercomm",
    "94:BB:43": "ZTE",
    "F8:64:B8": "ZTE",
    "D0:7A:B5": "ZTE",
    "00:1D:AA": "D-Link",
    "1C:7E:E5": "D-Link",
    "C8:3A:35": "Tenda",
    "D8:32:14": "Tenda",
    "A0:40:A0": "Netgear",
    "B0:39:56": "Netgear",
    "B8:69:F4": "MikroTik",
    "48:8F:5A": "MikroTik",
    "6C:3B:6B": "MikroTik",
    "FC:EC:DA": "Ubiquiti",
    "78:8A:20": "Ubiquiti",
    "00:26:86": "Cisco",
    "00:24:14": "Cisco",
    "24:4B:FE": "Espressif (Smart Home)",
    "30:AE:A4": "Espressif (Smart Home)",
    "84:F3:EB": "Espressif (Smart Home)",
    "D8:BF:C0": "Tuya (Smart Home)",
}

VIRTUAL_ADAPTER_KEYWORDS = (
    "radmin",
    "vmware",
    "virtualbox",
    "hyper-v",
    "vethernet",
    "wsl",
    "loopback",
    "teredo",
    "wi-fi direct",
    "hamachi",
    "tailscale",
    "zerotier",
    "tap-windows",
    "wintun",
    "wireguard",
    "openvpn",
)

SYSTEM_PROCESS_NAMES = {
    "system",
    "idle",
    "svchost.exe",
    "lsass.exe",
    "services.exe",
    "wininit.exe",
    "csrss.exe",
    "smss.exe",
    "registry",
    "memory compression",
    "spoolsv.exe",
}

# Инициализация 64-битных сигнатур IcmpSendEcho (iphlpapi.dll)
_ICMP_READY = False
_iphlp = None
if os.name == "nt":
    try:
        import ctypes
        from ctypes import wintypes

        _iphlp = ctypes.windll.iphlpapi
        _iphlp.IcmpCreateFile.restype = wintypes.HANDLE
        _iphlp.IcmpCloseHandle.argtypes = [wintypes.HANDLE]
        _iphlp.IcmpCloseHandle.restype = wintypes.BOOL
        _iphlp.IcmpSendEcho.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.WORD,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        _iphlp.IcmpSendEcho.restype = wintypes.DWORD
        _ICMP_READY = True
    except Exception:
        _ICMP_READY = False


def lookup_oui(mac: str) -> str:
    """Определение производителя точки доступа или сетевого устройства по MAC/BSSID."""
    if not mac:
        return "Неизвестно"
    clean_mac = mac.upper().replace("-", ":")
    parts = clean_mac.split(":")
    if len(parts) < 3:
        return "Неизвестный вендор"
    prefix = ":".join(parts[:3])
    if prefix in OUI_DATABASE:
        return OUI_DATABASE[prefix]
    try:
        first_octet = int(parts[0], 16)
        if first_octet & 0x02:
            return "Локальный / Случайный MAC"
    except ValueError:
        pass
    return "Неизвестный вендор"


def _decode_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    for enc in ("utf-8", "cp866", "cp1251", "latin1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def run_cmd_ex(cmd: List[str], timeout: int = 15) -> Tuple[int, str, str]:
    """Запуск консольной команды с возвратом (returncode, stdout, stderr)."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=False,
            env=clean_child_env(),
            close_fds=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        return proc.returncode, _decode_bytes(proc.stdout), _decode_bytes(proc.stderr)
    except Exception as exc:
        return -1, "", str(exc)


def run_cmd(cmd: List[str], timeout: int = 15) -> str:
    """Безопасный запуск системной консольной команды Windows (возвращает stdout)."""
    _, stdout, _ = run_cmd_ex(cmd, timeout=timeout)
    return stdout


def run_powershell_json(script: str, timeout: int = 8) -> Any:
    """Запуск PowerShell-скрипта с принудительным UTF-8 и разбором JSON."""
    wrapped = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$OutputEncoding = [System.Text.Encoding]::UTF8; "
        + script
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", wrapped],
            capture_output=True,
            text=False,
            env=clean_child_env(),
            close_fds=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        raw = proc.stdout.decode("utf-8", errors="replace").strip()
        if not raw:
            return None
        return json.loads(raw)
    except Exception:
        return None


def _is_virtual_text(text: str) -> bool:
    t = (text or "").lower()
    return any(kw in t for kw in VIRTUAL_ADAPTER_KEYWORDS)


def _is_virtual_ip(ip: str) -> bool:
    if not ip:
        return True
    return ip.startswith(("26.", "127.", "169.254.")) or ip == "0.0.0.0"


def is_state_connected(s: str) -> bool:
    """Проверка активности статуса подключения (без ложных срабатываний от 'disconnected')."""
    if not s:
        return False
    s = s.lower().strip()
    if "disconnected" in s or "не подключ" in s or "отключ" in s:
        return False
    return "connected" in s or "подключ" in s or s == "up"


def _parse_link_speed_mbps(speed_str: str) -> int:
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(gbps|mbps|гбит|мбит)", (speed_str or "").lower())
    if not m:
        return 1000
    val = float(m.group(1).replace(",", "."))
    unit = m.group(2)
    return int(val * 1000) if ("g" in unit or "г" in unit) else int(val)


def _freq_khz_to_band_channel(freq_khz: int) -> Tuple[str, int]:
    """Точный перевод несущей частоты (kHz) из WlanGetNetworkBssList в диапазон и номер канала."""
    mhz = freq_khz // 1000
    if 2412 <= mhz <= 2472:
        return "2.4 GHz", (mhz - 2407) // 5
    if mhz == 2484:
        return "2.4 GHz", 14
    if 5160 <= mhz <= 5885:
        return "5 GHz", (mhz - 5000) // 5
    if 5955 <= mhz <= 7115:
        return "6 GHz", (mhz - 5950) // 5
    return "2.4 GHz" if mhz < 3000 else "5 GHz", 0


def _phy_type_to_str(phy_type: int) -> str:
    return {
        1: "802.11fhss",
        2: "802.11dsss",
        3: "802.11ir",
        4: "802.11a",
        5: "802.11b",
        6: "802.11g",
        7: "802.11n",
        8: "802.11ac",
        9: "802.11ad",
        10: "802.11ax",
        11: "802.11be",
    }.get(phy_type, "")


def detect_active_physical_adapter() -> Dict[str, Any]:
    """Определение активного физического адаптера по маршруту 0.0.0.0/0, его IP/DNS и VPN."""
    res: Dict[str, Any] = {
        "interface_alias": "",
        "interface_index": 0,
        "gateway_ip": "",
        "client_ip": "",
        "prefix_length": 24,
        "dns_servers": [],
        "dhcp_enabled": True,
        "adapter_name": "",
        "adapter_desc": "",
        "mac_address": "",
        "status": "Unknown",
        "link_speed": "",
        "link_speed_mbps": 1000,
        "media_type": "",
        "is_ethernet": False,
        "is_wireless": False,
        "active_vpns": [],
    }

    ps_script = r"""
$routes = @(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -AddressFamily IPv4 -ErrorAction SilentlyContinue | Sort-Object RouteMetric)
$adapters = @(Get-NetAdapter -ErrorAction SilentlyContinue)
$adByIdx = @{}
foreach ($a in $adapters) { $adByIdx[[int]$a.ifIndex] = $a }

$vpns = @()
$physRoute = $null

foreach ($r in $routes) {
    $idx = [int]$r.InterfaceIndex
    $a = $adByIdx[$idx]
    $alias = [string]$r.InterfaceAlias
    $desc = if ($a) { [string]$a.InterfaceDescription } else { "" }
    $hop = [string]$r.NextHop
    $isVirt = ($hop -like '26.*' -or $hop -like '127.*' -or $hop -like '169.254.*' -or
               $alias -match 'Radmin|VMware|VirtualBox|Hyper-V|vEthernet|WSL|Teredo|Hamachi|Tailscale|ZeroTier|WireGuard|OpenVPN|TAP' -or
               $desc -match 'Radmin|VMware|VirtualBox|Hyper-V|Virtual|Loopback|TAP|Wintun')
    if ($isVirt) {
        $vip = (Get-NetIPAddress -InterfaceIndex $idx -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -First 1).IPAddress
        $vpns += @{ name = $alias; desc = $desc; ip = [string]$vip; gateway = $hop; index = $idx }
    } elseif (-not $physRoute) {
        $physRoute = $r
    }
}

$out = @{ phys = $null; vpns = $vpns }
if ($physRoute) {
    $pidx = [int]$physRoute.InterfaceIndex
    $pa = $adByIdx[$pidx]
    $pip = Get-NetIPAddress -InterfaceIndex $pidx -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -First 1
    $pdns = (Get-DnsClientServerAddress -InterfaceIndex $pidx -AddressFamily IPv4 -ErrorAction SilentlyContinue).ServerAddresses
    $pipIf = Get-NetIPInterface -InterfaceIndex $pidx -AddressFamily IPv4 -ErrorAction SilentlyContinue | Select-Object -First 1
    $out.phys = @{
        alias = [string]$physRoute.InterfaceAlias
        index = $pidx
        gateway = [string]$physRoute.NextHop
        ip = if ($pip) { [string]$pip.IPAddress } else { "" }
        prefix = if ($pip) { [int]$pip.PrefixLength } else { 24 }
        dns = @($pdns)
        dhcp = if ($pipIf) { ($pipIf.Dhcp.ToString() -eq 'Enabled') } else { $true }
        adapter_name = if ($pa) { [string]$pa.Name } else { [string]$physRoute.InterfaceAlias }
        desc = if ($pa) { [string]$pa.InterfaceDescription } else { "" }
        mac = if ($pa) { [string]$pa.MacAddress } else { "" }
        status = if ($pa) { [string]$pa.Status } else { "Up" }
        link_speed = if ($pa) { [string]$pa.LinkSpeed } else { "" }
        media_type = if ($pa) { [string]$pa.MediaType } else { "" }
    }
}
$out | ConvertTo-Json -Depth 4 -Compress
"""
    parsed = run_powershell_json(ps_script, timeout=8)
    if isinstance(parsed, dict):
        res["active_vpns"] = parsed.get("vpns") or []
        phys = parsed.get("phys")
        if isinstance(phys, dict):
            res["interface_alias"] = phys.get("alias", "")
            res["interface_index"] = int(phys.get("index") or 0)
            res["gateway_ip"] = phys.get("gateway", "")
            res["client_ip"] = phys.get("ip", "")
            res["prefix_length"] = int(phys.get("prefix") or 24)
            res["dns_servers"] = [d for d in (phys.get("dns") or []) if d and not _is_virtual_ip(d)]
            res["dhcp_enabled"] = bool(phys.get("dhcp", True))
            res["adapter_name"] = phys.get("adapter_name", "") or res["interface_alias"]
            res["adapter_desc"] = phys.get("desc", "")
            res["mac_address"] = phys.get("mac", "").replace("-", ":").lower()
            res["status"] = phys.get("status", "Up")
            res["link_speed"] = phys.get("link_speed", "")
            res["link_speed_mbps"] = _parse_link_speed_mbps(res["link_speed"])
            res["media_type"] = phys.get("media_type", "")

    mt = res["media_type"].lower()
    ad_name = (res["adapter_name"] or res["interface_alias"] or res["adapter_desc"]).lower()
    if (
        "802.11" in mt
        or "native 802.11" in mt
        or "wi-fi" in mt
        or "wireless" in mt
        or "беспровод" in ad_name
        or "wi-fi" in ad_name
    ):
        res["is_wireless"] = True
        res["is_ethernet"] = False
    elif "802.3" in mt or "ethernet" in mt or "провод" in ad_name or "lan" in ad_name:
        res["is_ethernet"] = True
        res["is_wireless"] = False

    return res


def parse_wlan_interfaces(out: str) -> Optional[Dict[str, Any]]:
    """Парсинг блоков netsh wlan show interfaces (RU/EN) с отбором подключенного физического адаптера."""
    if not out:
        return None

    raw_blocks = re.split(r"\n\s*(?:Name|Имя)\s*:\s*", "\n" + out)
    if len(raw_blocks) <= 1:
        return None

    for b in raw_blocks[1:]:
        lines = b.splitlines()
        if not lines:
            continue
        adapter_name = lines[0].strip()
        if _is_virtual_text(adapter_name):
            continue

        info: Dict[str, Any] = {
            "connected": False,
            "adapter_name": adapter_name,
            "adapter_desc": "",
            "state": "Не подключено",
            "ssid": "",
            "bssid": "",
            "vendor": "Неизвестно",
            "radio_type": "",
            "standard_name": "",
            "band": "",
            "channel": 0,
            "rx_rate_mbps": 0,
            "tx_rate_mbps": 0,
            "signal_percent": 0,
            "rssi_dbm": -100,
            "rssi_exact": False,
            "authentication": "",
            "cipher": "",
            "profile": "",
            "is_wireless": True,
            "is_ethernet": False,
            "connection_type": "Wi-Fi",
        }

        for line in lines[1:]:
            if ":" not in line:
                continue
            key, val = [p.strip() for p in line.split(":", 1)]
            kl = key.lower()

            if "description" in kl or "описание" in kl:
                info["adapter_desc"] = val
            elif "state" in kl or "состояние" in kl:
                info["state"] = val
                if is_state_connected(val):
                    info["connected"] = True
            elif kl == "ssid" or ("ssid" in kl and "bssid" not in kl):
                info["ssid"] = val
            elif "bssid" in kl:
                info["bssid"] = val.lower()
                info["vendor"] = lookup_oui(val)
            elif "radio" in kl or "радио" in kl:
                info["radio_type"] = val
            elif "band" in kl or "диапазон" in kl:
                info["band"] = val
            elif "channel" in kl or "канал" in kl:
                m = re.search(r"\d+", val)
                if m:
                    info["channel"] = int(m.group())
            elif "receive rate" in kl or "скорость приема" in kl or "скорость приёма" in kl:
                m = re.search(r"(\d+)", val)
                if m:
                    info["rx_rate_mbps"] = int(m.group(1))
            elif "transmit rate" in kl or "скорость передачи" in kl:
                m = re.search(r"(\d+)", val)
                if m:
                    info["tx_rate_mbps"] = int(m.group(1))
            elif "signal" in kl or "сигнал" in kl:
                m = re.search(r"(\d+)", val)
                if m:
                    pct = int(m.group())
                    info["signal_percent"] = pct
                    if not info["rssi_exact"]:
                        info["rssi_dbm"] = int((pct / 2) - 100)
            elif "rssi" in kl:
                m = re.search(r"(-?\d+)", val)
                if m:
                    info["rssi_dbm"] = int(m.group(1))
                    info["rssi_exact"] = True
            elif "authentication" in kl or "проверка подлинности" in kl:
                info["authentication"] = val
            elif "cipher" in kl or "шифрование" in kl:
                info["cipher"] = val
            elif "profile" in kl or "профиль" in kl:
                info["profile"] = val

        if info["connected"] and not _is_virtual_text(info["adapter_desc"]):
            rt = info["radio_type"].lower()
            if "802.11be" in rt:
                info["standard_name"] = "Wi-Fi 7 (802.11be)"
            elif "802.11ax" in rt:
                info["standard_name"] = "Wi-Fi 6 / 6E (802.11ax)"
            elif "802.11ac" in rt:
                info["standard_name"] = "Wi-Fi 5 (802.11ac)"
            elif "802.11n" in rt:
                info["standard_name"] = "Wi-Fi 4 (802.11n)"
            elif "802.11g" in rt:
                info["standard_name"] = "802.11g (Legacy)"
            elif "802.11b" in rt or "802.11a" in rt:
                info["standard_name"] = "Legacy Wi-Fi"
            else:
                info["standard_name"] = info["radio_type"] or "Стандарт не определен"

            if info["channel"] > 0 and not info["band"]:
                if info["channel"] <= 14:
                    info["band"] = "2.4 GHz"
                elif 32 <= info["channel"] <= 177:
                    info["band"] = "5 GHz"
                else:
                    info["band"] = "6 GHz"

            return info

    return None


def get_current_connection_details(active_phys: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Универсальный сбор параметров текущего активного подключения (Wi-Fi или Ethernet LAN)."""
    if active_phys is None:
        active_phys = detect_active_physical_adapter()

    wlan_out = run_cmd(["netsh", "wlan", "show", "interfaces"], timeout=5)
    connected_wlan = parse_wlan_interfaces(wlan_out)

    if connected_wlan and connected_wlan.get("connected"):
        if not active_phys.get("is_ethernet") or active_phys.get("is_wireless"):
            connected_wlan["interface_index"] = active_phys.get("interface_index", 0)
            connected_wlan["mac_address"] = active_phys.get("mac_address", "")
            connected_wlan["active_vpns"] = active_phys.get("active_vpns", [])
            if active_phys.get("adapter_name") and active_phys.get("is_wireless"):
                connected_wlan["adapter_name"] = active_phys["adapter_name"]
            return connected_wlan

    if active_phys.get("is_ethernet") or active_phys.get("adapter_name"):
        eth_name = active_phys.get("adapter_name") or active_phys.get("interface_alias") or "Ethernet"
        eth_desc = active_phys.get("adapter_desc") or "Сетевой адаптер Ethernet (Витая пара)"
        speed_str = active_phys.get("link_speed") or "1 Gbps"
        speed_mbps = active_phys.get("link_speed_mbps", 1000)
        status = active_phys.get("status", "Up")
        is_up = status.lower() in ("up", "connected", "подключено")

        return {
            "connected": is_up,
            "is_wireless": False,
            "is_ethernet": True,
            "connection_type": "Ethernet",
            "interface_index": active_phys.get("interface_index", 0),
            "adapter_name": eth_name,
            "adapter_desc": eth_desc,
            "mac_address": active_phys.get("mac_address", ""),
            "active_vpns": active_phys.get("active_vpns", []),
            "state": "Подключено (Кабель LAN)" if is_up else "Кабель не подключен",
            "ssid": "Проводная сеть (Ethernet LAN)",
            "bssid": "LAN-кабель (RJ-45 к роутеру)",
            "vendor": "Проводной интерфейс (Прямой линк)",
            "radio_type": "IEEE 802.3 (Wired)",
            "standard_name": f"Ethernet ({speed_str})",
            "band": "Кабель LAN (Вне радиоэфира)",
            "channel": 0,
            "rx_rate_mbps": speed_mbps,
            "tx_rate_mbps": speed_mbps,
            "signal_percent": 100 if is_up else 0,
            "rssi_dbm": 0 if is_up else -100,
            "rssi_exact": True,
            "link_speed_str": speed_str,
            "authentication": "Аппаратная аутентификация порта",
            "cipher": "Кабельная среда (без WPA)",
            "profile": eth_name,
        }

    return {
        "connected": False,
        "is_wireless": False,
        "is_ethernet": False,
        "connection_type": "Disconnected",
        "interface_index": 0,
        "adapter_name": "",
        "adapter_desc": "Сетевой адаптер не определен",
        "mac_address": "",
        "active_vpns": active_phys.get("active_vpns", []),
        "state": "Сеть отключена",
        "ssid": "Нет активного подключения",
        "bssid": "None",
        "vendor": "Неизвестно",
        "radio_type": "None",
        "standard_name": "Нет подключения",
        "band": "None",
        "channel": 0,
        "rx_rate_mbps": 0,
        "tx_rate_mbps": 0,
        "signal_percent": 0,
        "rssi_dbm": -100,
        "rssi_exact": False,
        "authentication": "",
        "cipher": "",
        "profile": "",
    }


def get_current_wifi_details() -> Dict[str, Any]:
    return get_current_connection_details()


def _prefix_to_mask(prefix_len: int) -> str:
    try:
        prefix_len = max(0, min(32, int(prefix_len)))
        bits = (0xFFFFFFFF << (32 - prefix_len)) & 0xFFFFFFFF
        return ".".join(str((bits >> (8 * i)) & 0xFF) for i in (3, 2, 1, 0))
    except Exception:
        return "255.255.255.0"


def get_network_config(active_phys: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Сбор IPv4 конфигурации (шлюз, IP клиента, маска, реальные DNS активного адаптера, VPN)."""
    if active_phys is None:
        active_phys = detect_active_physical_adapter()

    config: Dict[str, Any] = {
        "gateway_ip": active_phys.get("gateway_ip") or "",
        "client_ip": active_phys.get("client_ip") or "",
        "subnet_mask": _prefix_to_mask(active_phys.get("prefix_length", 24)),
        "dns_servers": list(active_phys.get("dns_servers") or []),
        "dhcp_enabled": active_phys.get("dhcp_enabled", True),
        "active_vpns": active_phys.get("active_vpns", []),
    }

    if not config["gateway_ip"]:
        out_route = run_cmd(["route", "print", "0.0.0.0"], timeout=5)
        found_gateways = []
        for line in out_route.splitlines():
            parts = line.strip().split()
            if len(parts) >= 5 and parts[0] == "0.0.0.0" and parts[1] == "0.0.0.0":
                gw, intf = parts[2], parts[3]
                try:
                    metric = int(parts[4])
                except ValueError:
                    metric = 999
                if not _is_virtual_ip(gw):
                    found_gateways.append((metric, gw, intf))
        if found_gateways:
            found_gateways.sort(key=lambda x: x[0])
            config["gateway_ip"] = found_gateways[0][1]
            if not config["client_ip"]:
                config["client_ip"] = found_gateways[0][2]
        else:
            config["gateway_ip"] = "192.168.1.1"

    if not config["dns_servers"]:
        out_ip = run_cmd(["ipconfig", "/all"], timeout=5)
        dns_list: List[str] = []
        capture_dns = False
        for line in out_ip.splitlines():
            line_clean = line.strip()
            if "dns servers" in line_clean.lower() or "dns-сервер" in line_clean.lower():
                capture_dns = True
                m = re.search(r"(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})", line_clean)
                if m and not _is_virtual_ip(m.group(1)):
                    dns_list.append(m.group(1))
            elif capture_dns:
                if ":" in line_clean and not re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$", line_clean):
                    capture_dns = False
                else:
                    m = re.search(r"(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})", line_clean)
                    if m and not _is_virtual_ip(m.group(1)):
                        dns_list.append(m.group(1))
        seen = set()
        config["dns_servers"] = [d for d in dns_list if not (d in seen or seen.add(d))]

    return config


def get_network_profile(adapter_name: str = "", ssid: str = "", interface_index: int = 0) -> Dict[str, Any]:
    """Точное определение категории сетевого профиля Windows через PowerShell UTF-8 JSON."""
    res = {
        "profile_name": ssid or "",
        "interface_alias": adapter_name or "",
        "interface_index": interface_index,
        "category": "Unknown",
        "is_public": False,
        "is_private": False,
        "is_domain": False,
    }

    ps_script = (
        "Get-NetConnectionProfile | Select-Object Name, InterfaceAlias, InterfaceIndex, "
        "@{N='Category';E={$_.NetworkCategory.ToString()}} | ConvertTo-Json -Compress"
    )
    data = run_powershell_json(ps_script, timeout=6)
    if not data:
        return res

    items = data if isinstance(data, list) else [data]
    first_non_vpn = None

    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("Name", "") or "")
        alias = str(item.get("InterfaceAlias", "") or "")
        idx = int(item.get("InterfaceIndex") or 0)
        cat = str(item.get("Category", "") or "Unknown")

        if _is_virtual_text(alias) or _is_virtual_text(name):
            continue

        cat_l = cat.lower()
        candidate = {
            "profile_name": name,
            "interface_alias": alias,
            "interface_index": idx,
            "category": cat,
            "is_public": cat_l == "public",
            "is_private": cat_l in ("private", "domainauthenticated"),
            "is_domain": cat_l == "domainauthenticated",
        }
        if first_non_vpn is None:
            first_non_vpn = candidate

        if interface_index and idx == interface_index:
            return candidate
        if adapter_name and alias and adapter_name.lower() == alias.lower():
            return candidate
        if ssid and name and ssid.lower() == name.lower():
            return candidate

    return first_non_vpn or res


def get_wlan_autoconfig_status(is_wireless: bool = True) -> Dict[str, Any]:
    """Проверка активности службы фонового поиска сетей (WLAN AutoConfig)."""
    if not is_wireless:
        return {
            "enabled": False,
            "is_applicable": False,
            "raw_text": "Кабельное подключение (Ethernet не использует WLAN AutoConfig)",
        }

    out = run_cmd(["netsh", "wlan", "show", "settings"], timeout=4)
    enabled = True
    for line in out.splitlines():
        ll = line.lower()
        if "auto configuration logic" in ll or "логика автоматической настройки" in ll:
            if "disabled" in ll or "отключена" in ll or "отключ" in ll:
                enabled = False
            else:
                enabled = True
    return {
        "enabled": enabled,
        "is_applicable": True,
        "raw_text": out.strip(),
    }


def get_tcp_and_adapter_properties(
    adapter_name: str, adapter_desc: str, is_wireless: bool
) -> Dict[str, Any]:
    """Аудит глобальных параметров TCP стека Windows и расширенных свойств драйвера сетевой карты."""
    result: Dict[str, Any] = {
        "autotuning_level": "unknown",
        "autotuning_normal": True,
        "rss_enabled": True,
        "rsc_enabled": True,
        "adapter_max_standard": "",
        "preferred_band": "",
        "roaming_aggressiveness": "",
        "eee_enabled": False,
        "driver_properties": [],
    }

    tcp_out = run_cmd(["netsh", "int", "tcp", "show", "global"], timeout=4)
    for line in tcp_out.splitlines():
        if ":" not in line:
            continue
        k, v = [p.strip().lower() for p in line.split(":", 1)]
        if "auto-tuning" in k or "автонастройк" in k:
            result["autotuning_level"] = v
            result["autotuning_normal"] = ("normal" in v) or ("обычн" in v)
        elif "receive-side scaling" in k or "rss" in k:
            result["rss_enabled"] = ("enabled" in v) or ("включ" in v)
        elif "coalescing" in k or "rsc" in k:
            result["rsc_enabled"] = ("enabled" in v) or ("включ" in v)

    desc_l = (adapter_desc or "").lower()
    if any(x in desc_l for x in ("wi-fi 7", "be200", "be202", "802.11be")):
        result["adapter_max_standard"] = "Wi-Fi 7 (802.11be)"
    elif any(x in desc_l for x in ("wi-fi 6e", "ax210", "ax211", "ax411", "mt7922", "qcnfa765")):
        result["adapter_max_standard"] = "Wi-Fi 6E (802.11ax)"
    elif any(x in desc_l for x in ("wi-fi 6", "ax200", "ax201", "ax101", "802.11ax", "8852be", "8852ae", "mt7921")):
        result["adapter_max_standard"] = "Wi-Fi 6 (802.11ax)"
    elif any(x in desc_l for x in ("ac", "8265", "9260", "9560", "7265", "8821", "8822")):
        result["adapter_max_standard"] = "Wi-Fi 5 (802.11ac)"

    if adapter_name:
        safe_name = adapter_name.replace("'", "''")
        ps_script = (
            f"Get-NetAdapterAdvancedProperty -Name '{safe_name}' -ErrorAction SilentlyContinue | "
            "Select-Object DisplayName, DisplayValue, RegistryKeyword, RegistryValue | ConvertTo-Json -Compress"
        )
        props = run_powershell_json(ps_script, timeout=6)
        if props:
            items = props if isinstance(props, list) else [props]
            cleaned = []
            for p in items:
                if not isinstance(p, dict):
                    continue
                kw = str(p.get("RegistryKeyword", "") or "")
                dname = str(p.get("DisplayName", "") or "")
                dval = str(p.get("DisplayValue", "") or "")
                rval = p.get("RegistryValue", "")
                if isinstance(rval, list):
                    rval = ",".join(str(x) for x in rval)
                cleaned.append({"name": dname, "value": dval, "keyword": kw, "raw": str(rval)})

                kw_l = kw.lower()
                if "roampreferredband" in kw_l or "preferredband" in kw_l:
                    result["preferred_band"] = dval
                elif "roamaggressiveness" in kw_l:
                    result["roaming_aggressiveness"] = dval
                elif "eee" in kw_l or "greenethernet" in kw_l:
                    dv_l = dval.lower()
                    if "enabled" in dv_l or "включ" in dv_l:
                        result["eee_enabled"] = True

            result["driver_properties"] = cleaned

    return result


def trigger_wlan_scan() -> bool:
    """Аппаратное сканирование радиоэфира через Windows Native Wi-Fi API (wlanapi.dll)."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        wlan = ctypes.windll.wlanapi

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", wintypes.BYTE * 8),
            ]

        class WLAN_INTERFACE_INFO(ctypes.Structure):
            _fields_ = [
                ("InterfaceGuid", GUID),
                ("strInterfaceDescription", wintypes.WCHAR * 256),
                ("isState", wintypes.DWORD),
            ]

        class WLAN_INTERFACE_INFO_LIST(ctypes.Structure):
            _fields_ = [
                ("dwNumberOfItems", wintypes.DWORD),
                ("dwIndex", wintypes.DWORD),
                ("InterfaceInfo", WLAN_INTERFACE_INFO * 16),
            ]

        wlan.WlanOpenHandle.argtypes = [
            wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.HANDLE)
        ]
        wlan.WlanEnumInterfaces.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        wlan.WlanScan.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(GUID), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p
        ]
        wlan.WlanFreeMemory.argtypes = [ctypes.c_void_p]
        wlan.WlanCloseHandle.argtypes = [wintypes.HANDLE, ctypes.c_void_p]

        handle = wintypes.HANDLE()
        negotiated = wintypes.DWORD()
        if wlan.WlanOpenHandle(2, None, ctypes.byref(negotiated), ctypes.byref(handle)) != 0:
            return False

        pp_list = ctypes.c_void_p()
        if wlan.WlanEnumInterfaces(handle, None, ctypes.byref(pp_list)) == 0 and pp_list:
            info_list = ctypes.cast(pp_list, ctypes.POINTER(WLAN_INTERFACE_INFO_LIST)).contents
            for i in range(min(info_list.dwNumberOfItems, 16)):
                wlan.WlanScan(
                    handle,
                    ctypes.byref(info_list.InterfaceInfo[i].InterfaceGuid),
                    None,
                    None,
                    None,
                )
            wlan.WlanFreeMemory(pp_list)

        wlan.WlanCloseHandle(handle, None)
        return True
    except Exception:
        return False


def scan_neighbor_networks_native() -> List[Dict[str, Any]]:
    """
    Прямое чтение реальных аппаратных RSSI (lRssi в dBm) и несущих частот
    через WlanGetNetworkBssList (wlanapi.dll).
    """
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        wlan = ctypes.windll.wlanapi

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", wintypes.BYTE * 8),
            ]

        class DOT11_SSID(ctypes.Structure):
            _fields_ = [("uSSIDLength", wintypes.ULONG), ("ucSSID", ctypes.c_ubyte * 32)]

        class WLAN_BSS_ENTRY(ctypes.Structure):
            _fields_ = [
                ("dot11Ssid", DOT11_SSID),
                ("uPhyId", wintypes.ULONG),
                ("dot11Bssid", ctypes.c_ubyte * 6),
                ("dot11BssType", wintypes.DWORD),
                ("dot11BssPhyType", wintypes.DWORD),
                ("lRssi", wintypes.LONG),
                ("uLinkQuality", wintypes.ULONG),
                ("bInRegDomain", wintypes.BOOLEAN),
                ("usBeaconPeriod", wintypes.USHORT),
                ("ullTimestamp", ctypes.c_ulonglong),
                ("ullHostTimestamp", ctypes.c_ulonglong),
                ("usCapabilityInformation", wintypes.USHORT),
                ("ulChCenterFrequency", wintypes.ULONG),
                ("wlanRateSet", ctypes.c_ubyte * 256),
                ("ulIeOffset", wintypes.ULONG),
                ("ulIeSize", wintypes.ULONG),
            ]

        class WLAN_INTERFACE_INFO(ctypes.Structure):
            _fields_ = [
                ("InterfaceGuid", GUID),
                ("strInterfaceDescription", wintypes.WCHAR * 256),
                ("isState", wintypes.DWORD),
            ]

        class WLAN_INTERFACE_INFO_LIST(ctypes.Structure):
            _fields_ = [
                ("dwNumberOfItems", wintypes.DWORD),
                ("dwIndex", wintypes.DWORD),
                ("InterfaceInfo", WLAN_INTERFACE_INFO * 16),
            ]

        wlan.WlanOpenHandle.argtypes = [
            wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.HANDLE)
        ]
        wlan.WlanEnumInterfaces.argtypes = [wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        wlan.WlanGetNetworkBssList.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(GUID),
            ctypes.c_void_p,
            wintypes.DWORD,
            wintypes.BOOL,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        wlan.WlanFreeMemory.argtypes = [ctypes.c_void_p]
        wlan.WlanCloseHandle.argtypes = [wintypes.HANDLE, ctypes.c_void_p]

        handle = wintypes.HANDLE()
        negotiated = wintypes.DWORD()
        if wlan.WlanOpenHandle(2, None, ctypes.byref(negotiated), ctypes.byref(handle)) != 0:
            return []

        entries_by_bssid: Dict[str, Dict[str, Any]] = {}
        entry_sz = ctypes.sizeof(WLAN_BSS_ENTRY)

        pp_list = ctypes.c_void_p()
        if wlan.WlanEnumInterfaces(handle, None, ctypes.byref(pp_list)) == 0 and pp_list:
            info_list = ctypes.cast(pp_list, ctypes.POINTER(WLAN_INTERFACE_INFO_LIST)).contents
            for i in range(min(info_list.dwNumberOfItems, 16)):
                pbss = ctypes.c_void_p()
                # dot11_BSS_type_any = 3
                rc = wlan.WlanGetNetworkBssList(
                    handle,
                    ctypes.byref(info_list.InterfaceInfo[i].InterfaceGuid),
                    None,
                    3,
                    False,
                    None,
                    ctypes.byref(pbss),
                )
                if rc == 0 and pbss:
                    num_items = ctypes.c_uint32.from_address(pbss.value + 4).value
                    base = pbss.value + 8
                    for j in range(num_items):
                        e = WLAN_BSS_ENTRY.from_address(base + j * entry_sz)
                        raw_ssid = bytes(e.dot11Ssid.ucSSID[: min(32, e.dot11Ssid.uSSIDLength)])
                        ssid = raw_ssid.decode("utf-8", errors="replace").strip()
                        if not ssid or ssid == "\x00" * len(ssid):
                            ssid = "<Скрытая сеть>"
                        mac = ":".join(f"{b:02x}" for b in e.dot11Bssid)
                        band, ch = _freq_khz_to_band_channel(int(e.ulChCenterFrequency))
                        rssi = int(e.lRssi)
                        sig_pct = int(e.uLinkQuality)
                        if sig_pct <= 0 and -100 <= rssi <= 0:
                            sig_pct = max(0, min(100, (rssi + 100) * 2))

                        entries_by_bssid[mac] = {
                            "ssid": ssid,
                            "bssid": mac,
                            "signal_percent": sig_pct,
                            "rssi_dbm": rssi,
                            "rssi_source": "hardware",
                            "channel": ch,
                            "freq_mhz": int(e.ulChCenterFrequency) // 1000,
                            "band": band,
                            "radio_type": _phy_type_to_str(int(e.dot11BssPhyType)),
                            "vendor": lookup_oui(mac),
                        }
                    wlan.WlanFreeMemory(pbss)
            wlan.WlanFreeMemory(pp_list)

        wlan.WlanCloseHandle(handle, None)
        res = list(entries_by_bssid.values())
        res.sort(key=lambda x: x["rssi_dbm"], reverse=True)
        return res
    except Exception:
        return []


def _parse_netsh_neighbors(out: str) -> List[Dict[str, Any]]:
    networks: List[Dict[str, Any]] = []
    if not out or "There are 0 networks" in out or "Сети не найдены" in out:
        return []

    current_ssid = ""
    bssid_blocks = out.split("BSSID")
    header_block = bssid_blocks[0]

    ssid_match = re.search(r"SSID\s+\d+\s*:[ \t]*(.*)", header_block)
    if ssid_match:
        current_ssid = ssid_match.group(1).strip()

    for block in bssid_blocks[1:]:
        lines = block.splitlines()
        bssid_val = lines[0].split(":", 1)[-1].strip() if ":" in lines[0] else lines[0].strip()
        bssid_mac = re.search(r"([0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}", bssid_val)
        mac_str = bssid_mac.group(0).lower().replace("-", ":") if bssid_mac else bssid_val.lower()

        net_entry: Dict[str, Any] = {
            "ssid": current_ssid or "<Скрытая сеть>",
            "bssid": mac_str,
            "signal_percent": 0,
            "rssi_dbm": -100,
            "rssi_source": "estimated",
            "channel": 0,
            "band": "",
            "radio_type": "",
            "vendor": lookup_oui(mac_str),
        }

        for line in lines[1:]:
            line_str = line.strip()
            next_ssid = re.search(r"SSID\s+\d+\s*:[ \t]*(.*)", line_str)
            if next_ssid:
                current_ssid = next_ssid.group(1).strip()
                continue
            if ":" not in line_str:
                continue
            k, v = [x.strip() for x in line_str.split(":", 1)]
            kl = k.lower()
            if "signal" in kl or "сигнал" in kl:
                m = re.search(r"\d+", v)
                if m:
                    pct = int(m.group())
                    net_entry["signal_percent"] = pct
                    net_entry["rssi_dbm"] = int((pct / 2) - 100)
            elif ("channel" in kl or "канал" in kl) and "utilization" not in kl and "использ" not in kl:
                m = re.search(r"\d+", v)
                if m:
                    ch = int(m.group())
                    net_entry["channel"] = ch
                    if ch <= 14:
                        net_entry["band"] = "2.4 GHz"
                    elif 32 <= ch <= 177:
                        net_entry["band"] = "5 GHz"
                    else:
                        net_entry["band"] = "6 GHz"
            elif "radio" in kl or "радио" in kl:
                net_entry["radio_type"] = v
            elif "band" in kl or "диапазон" in kl:
                net_entry["band"] = v

        if net_entry["channel"] > 0 or net_entry["bssid"]:
            if not net_entry["band"]:
                rt = net_entry.get("radio_type", "")
                net_entry["band"] = "5 GHz" if ("5" in rt or "ac" in rt or "ax" in rt) else "2.4 GHz"
            networks.append(net_entry)

    networks.sort(key=lambda x: x["signal_percent"], reverse=True)
    return networks


def scan_neighbor_networks(trigger_scan: bool = False) -> Tuple[List[Dict[str, Any]], bool]:
    """
    Сканирование окружающих сетей:
    1) Аппаратные реальные dBm из WlanGetNetworkBssList (rssi_source='hardware').
    2) Обогащение / фолбэк через netsh wlan show networks mode=bssid (rssi_source='estimated').
    """
    if trigger_scan:
        trigger_wlan_scan()
        time.sleep(1.5)

    native_list = scan_neighbor_networks_native()
    native_map = {n["bssid"]: n for n in native_list}

    out = run_cmd(["netsh", "wlan", "show", "networks", "mode=bssid"], timeout=10)
    netsh_list = _parse_netsh_neighbors(out)

    # Объединяем: приоритет у реального аппаратного RSSI из WlanGetNetworkBssList
    merged: Dict[str, Dict[str, Any]] = {}
    for n in netsh_list:
        merged[n["bssid"]] = n
    for bssid, hw in native_map.items():
        if bssid in merged:
            # Оставляем более полный SSID из netsh если нативный пустой
            if hw["ssid"] == "<Скрытая сеть>" and merged[bssid]["ssid"] != "<Скрытая сеть>":
                hw["ssid"] = merged[bssid]["ssid"]
        merged[bssid] = hw

    networks = list(merged.values())
    networks.sort(key=lambda x: (x.get("rssi_dbm", -100), x.get("signal_percent", 0)), reverse=True)
    location_warning = len(networks) <= 1
    return networks, location_warning


def analyze_channel_spectrum(
    neighbors: List[Dict[str, Any]], current_bssid: str = ""
) -> Dict[str, Any]:
    """Расчет загруженности радиоканалов 2.4 ГГц и 5 ГГц и подбор оптимального свободного канала."""
    others = [
        n for n in neighbors if n.get("bssid", "").lower() != (current_bssid or "").lower()
    ]

    load_24: Dict[int, float] = {}
    for ch in range(1, 14):
        score_ch = 0.0
        for n in others:
            n_ch = n.get("channel", 0)
            if 1 <= n_ch <= 14:
                dist = abs(ch - n_ch)
                if dist <= 4:
                    weight = max(0.0, 1.0 - dist * 0.22)
                    score_ch += weight * max(10, n.get("signal_percent", 20))
        load_24[ch] = round(score_ch, 1)

    best_24 = min((1, 6, 11), key=lambda c: load_24.get(c, 0.0))

    non_dfs_5 = [36, 40, 44, 48, 149, 153, 157, 161]
    all_5 = [
        36, 40, 44, 48, 52, 56, 60, 64,
        100, 104, 108, 112, 116, 120, 124, 128, 132, 136, 140, 144,
        149, 153, 157, 161, 165,
    ]
    load_5: Dict[int, float] = {}
    for ch in all_5:
        score_ch = 0.0
        for n in others:
            n_ch = n.get("channel", 0)
            if n_ch >= 32:
                dist = abs(ch - n_ch)
                if dist == 0:
                    score_ch += max(15, n.get("signal_percent", 20))
                elif dist <= 4:
                    score_ch += max(15, n.get("signal_percent", 20)) * 0.35
        load_5[ch] = round(score_ch, 1)

    best_5 = min(non_dfs_5, key=lambda c: load_5.get(c, 0.0))

    return {
        "best_channel_24": best_24,
        "best_channel_5": best_5,
        "load_24": load_24,
        "load_5": load_5,
        "count_24": len([n for n in neighbors if 1 <= n.get("channel", 0) <= 14]),
        "count_5": len([n for n in neighbors if n.get("channel", 0) >= 32]),
    }


def scan_router_ports(gateway_ip: str, timeout: float = 0.45) -> List[Dict[str, Any]]:
    """Сканирование ключевых TCP-портов домашнего роутера/шлюза."""
    target_ports = [
        (80, "HTTP", "Веб-интерфейс управления роутером", "Стандарт"),
        (443, "HTTPS", "Защищенный веб-интерфейс управления", "Безопасно"),
        (53, "DNS", "Локальный DNS-резолвер роутера", "Стандарт"),
        (22, "SSH", "Удаленный командный доступ (SSH)", "Внимание"),
        (23, "Telnet", "Нешифрованный доступ Telnet", "Уязвимость!"),
        (21, "FTP", "Файловый сервер FTP на роутере", "Внимание"),
        (8080, "HTTP-Alt", "Альтернативный веб-интерфейс", "Инфо"),
        (8443, "HTTPS-Alt", "Альтернативный HTTPS веб-интерфейс", "Инфо"),
        (1900, "UPnP (SSDP)", "Служба автоматического проброса портов", "Риск UPnP"),
        (5351, "NAT-PMP", "Протокол сопоставления портов NAT-PMP", "Инфо"),
        (5555, "TR-069", "Служебный порт управления провайдера", "Инфо"),
    ]

    def _check_port(p_tuple: Tuple[int, str, str, str]) -> Dict[str, Any]:
        port, service, desc, tag = p_tuple
        is_open = False
        t_start = time.perf_counter()
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                if s.connect_ex((gateway_ip, port)) == 0:
                    is_open = True
        except Exception:
            is_open = False
        elapsed_ms = round((time.perf_counter() - t_start) * 1000, 1)
        return {
            "port": port,
            "service": service,
            "description": desc,
            "tag": tag,
            "is_open": is_open,
            "latency_ms": elapsed_ms,
        }

    results = []
    with ThreadPoolExecutor(max_workers=11) as executor:
        futures = [executor.submit(_check_port, p) for p in target_ports]
        for f in as_completed(futures):
            results.append(f.result())

    results.sort(key=lambda x: x["port"])
    return results


def scan_local_connections() -> Dict[str, Any]:
    """Анализ сетевых подключений ПК с разделением на внешние NAT-сессии и системные сокеты."""
    total_conns = 0
    external_nat_conns = 0
    status_counts: Dict[str, int] = {}
    proc_all: Dict[str, int] = {}
    proc_nat: Dict[str, int] = {}
    pid_name_cache: Dict[int, str] = {}

    try:
        conns = psutil.net_connections(kind="inet")
        total_conns = len(conns)

        for c in conns:
            status = c.status or "UNKNOWN"
            status_counts[status] = status_counts.get(status, 0) + 1

            p_name = ""
            if c.pid:
                if c.pid in pid_name_cache:
                    p_name = pid_name_cache[c.pid]
                else:
                    try:
                        p_name = psutil.Process(c.pid).name()
                        pid_name_cache[c.pid] = p_name
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        p_name = ""

            if p_name:
                proc_all[p_name] = proc_all.get(p_name, 0) + 1

            if c.raddr and getattr(c.raddr, "ip", None):
                rip = c.raddr.ip
                if not (
                    rip.startswith("127.")
                    or rip == "::1"
                    or rip.startswith("169.254.")
                    or rip.startswith("fe80:")
                    or rip.startswith("26.")
                    or rip == "0.0.0.0"
                ):
                    external_nat_conns += 1
                    if p_name:
                        proc_nat[p_name] = proc_nat.get(p_name, 0) + 1
    except Exception:
        pass

    top_processes = sorted(proc_all.items(), key=lambda x: x[1], reverse=True)[:8]
    top_nat_processes = sorted(proc_nat.items(), key=lambda x: x[1], reverse=True)[:8]
    top_user_nat_processes = [
        (name, cnt)
        for name, cnt in top_nat_processes
        if name.lower() not in SYSTEM_PROCESS_NAMES
    ][:5]

    return {
        "total_active_connections": total_conns,
        "external_nat_connections": external_nat_conns,
        "established_connections": status_counts.get("ESTABLISHED", 0),
        "listening_ports": status_counts.get("LISTEN", 0),
        "status_distribution": status_counts,
        "top_processes": top_processes,
        "top_nat_processes": top_nat_processes,
        "top_user_nat_processes": top_user_nat_processes,
        "high_load_warning": (external_nat_conns > 180 or total_conns > 500),
    }


def _ip_sort_key(ip_str: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in ip_str.split("."))
    except ValueError:
        return (999, 999, 999, 999)


def _active_arp_sweep(client_ip: str = "", gateway_ip: str = "") -> Dict[str, str]:
    """Parallel Layer-2 SendARP sweep across the local /24 subnet (Windows iphlpapi.dll)."""
    if sys.platform != "win32":
        return {}
    ref_ip = client_ip or gateway_ip
    parts = ref_ip.split(".") if ref_ip else []
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return {}
    prefix = ".".join(parts[:3])

    import ctypes

    try:
        iphlpapi = ctypes.windll.iphlpapi
        iphlpapi.SendARP.argtypes = [
            ctypes.c_uint32,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_ulong),
        ]
        iphlpapi.SendARP.restype = ctypes.c_uint32
    except Exception:
        return {}

    src_ip = 0
    if client_ip:
        try:
            src_ip = struct.unpack("<I", socket.inet_aton(client_ip))[0]
        except OSError:
            src_ip = 0

    def _probe(ip: str) -> Optional[tuple[str, str]]:
        try:
            dest = struct.unpack("<I", socket.inet_aton(ip))[0]
        except OSError:
            return None
        mac_buf = (ctypes.c_ubyte * 6)()
        mac_len = ctypes.c_ulong(6)
        try:
            res = iphlpapi.SendARP(dest, src_ip, mac_buf, ctypes.byref(mac_len))
        except Exception:
            return None
        if res == 0 and mac_len.value == 6:
            mac = ":".join(f"{b:02x}" for b in mac_buf)
            if mac not in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff") and not mac.startswith("01:00:5e"):
                return (ip, mac)
        return None

    targets = [f"{prefix}.{i}" for i in range(1, 255) if f"{prefix}.{i}" != client_ip]
    found: Dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=254) as pool:
        for res in pool.map(_probe, targets):
            if res is not None:
                found[res[0]] = res[1]
    return found


def scan_lan_devices(
    client_ip: str = "", gateway_ip: str = "", client_mac: str = "", active_sweep: bool = True
) -> List[Dict[str, Any]]:
    """Обнаружение активных устройств в локальной сети (активный SendARP sweep + ARP-таблица)."""
    devices: List[Dict[str, Any]] = []
    seen_ips: Dict[str, str] = {}

    if client_ip:
        devices.append({
            "ip": client_ip,
            "mac": client_mac or "Локальный ПК",
            "vendor": lookup_oui(client_mac) if client_mac else "Этот компьютер",
            "type": "Local",
            "role": "Этот ПК",
        })
        seen_ips[client_ip] = client_mac or ""

    # 1. Активный L2 SendARP опрос подсети /24 (находит устройства даже при закрытом ICMP)
    swept: Dict[str, str] = {}
    if active_sweep:
        swept = _active_arp_sweep(client_ip=client_ip, gateway_ip=gateway_ip)
        for ip_str, mac_str in swept.items():
            if ip_str in seen_ips:
                continue
            seen_ips[ip_str] = mac_str
            role = "Роутер (Шлюз)" if ip_str == gateway_ip else "Устройство в сети"
            devices.append({
                "ip": ip_str,
                "mac": mac_str,
                "vendor": lookup_oui(mac_str),
                "type": "dynamic",
                "role": role,
            })

    # 2. Дополняем данными из кэша arp -a интерфейса
    cmd = ["arp", "-a"]
    if client_ip:
        cmd.extend(["-N", client_ip])
    out = run_cmd(cmd, timeout=4)

    for line in out.splitlines():
        m = re.search(
            r"(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9a-fA-F]{2}(?:-[0-9a-fA-F]{2}){5})\s+(\S+)",
            line,
        )
        if not m:
            continue
        ip_str, mac_raw, arp_type = m.group(1), m.group(2), m.group(3)
        mac_str = mac_raw.replace("-", ":").lower()

        if mac_str in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff") or mac_str.startswith("01:00:5e"):
            continue
        first_oct = int(ip_str.split(".")[0])
        if first_oct >= 224 or ip_str.endswith(".255") or ip_str in seen_ips:
            continue

        seen_ips[ip_str] = mac_str
        role = "Роутер (Шлюз)" if ip_str == gateway_ip else "Устройство в сети"
        devices.append({
            "ip": ip_str,
            "mac": mac_str,
            "vendor": lookup_oui(mac_str),
            "type": arp_type,
            "role": role,
        })

    devices.sort(
        key=lambda d: (
            0 if d["role"].startswith("Роутер") else (1 if d["role"] == "Этот ПК" else 2),
            _ip_sort_key(d["ip"]),
        )
    )
    return devices


def ping_once_native(target_ip: str, timeout_ms: int = 800) -> Optional[float]:
    """Высокоточный одиночный ICMP-пинг через iphlpapi.dll (IcmpSendEcho) с замером perf_counter."""
    if not _ICMP_READY or not target_ip:
        return None
    import ctypes

    try:
        dest_addr = struct.unpack("<I", socket.inet_aton(target_ip))[0]
    except OSError:
        return None

    h_icmp = _iphlp.IcmpCreateFile()
    if not h_icmp or h_icmp == ctypes.c_void_p(-1).value:
        return None

    payload = b"WiFiDoctor3"
    reply_buf = ctypes.create_string_buffer(256)
    try:
        t0 = time.perf_counter()
        cnt = _iphlp.IcmpSendEcho(
            h_icmp,
            dest_addr,
            payload,
            len(payload),
            None,
            reply_buf,
            len(reply_buf),
            int(timeout_ms),
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if cnt > 0:
            status = struct.unpack_from("<I", reply_buf.raw, 4)[0]
            if status == 0:
                return round(elapsed_ms, 2)
        return None
    except Exception:
        return None
    finally:
        try:
            _iphlp.IcmpCloseHandle(h_icmp)
        except Exception:
            pass


def parse_ping_output_ms(out: str) -> Optional[float]:
    """Разбор вывода ping.exe (RU/EN) — вынесено для юнит-тестов и фолбэка."""
    for line in (out or "").splitlines():
        m = re.search(r"(?:time|время)\s*([=<])\s*(\d+(?:[.,]\d+)?)", line, re.IGNORECASE)
        if m:
            op = m.group(1)
            val = float(m.group(2).replace(",", "."))
            if op == "<" and val <= 1.0:
                return 0.5
            return val
    return None


def ping_once(target_ip: str, timeout_ms: int = 800) -> Optional[float]:
    """Одиночный ICMP-пинг: нативный IcmpSendEcho (точность 0.01 мс) с фолбэком на ping.exe."""
    if _ICMP_READY:
        return ping_once_native(target_ip, timeout_ms=timeout_ms)
    out = run_cmd(["ping", "-n", "1", "-w", str(timeout_ms), target_ip], timeout=max(2, timeout_ms // 500 + 1))
    return parse_ping_output_ms(out)


def _compute_ping_stats(samples: List[Optional[float]], target: str) -> Dict[str, Any]:
    count = len(samples)
    valid = [x for x in samples if x is not None]
    sorted_valid = sorted(valid)
    p95 = 0.0
    if sorted_valid:
        idx = min(len(sorted_valid) - 1, int(round(0.95 * (len(sorted_valid) - 1))))
        p95 = round(sorted_valid[idx], 2)

    result = {
        "gateway": target,
        "target": target,
        "packets_sent": count,
        "packets_received": len(valid),
        "packet_loss_percent": round(((count - len(valid)) / count) * 100, 1) if count else 100.0,
        "loss_percent": round(((count - len(valid)) / count) * 100, 1) if count else 100.0,
        "min_ms": 0.0,
        "max_ms": 0.0,
        "avg_ms": 0.0,
        "p95_ms": p95,
        "jitter_ms": 0.0,
        "precision": "native_icmp" if _ICMP_READY else "ping_exe",
        "reachable": len(valid) > 0,
        "samples": [round(x, 2) if x is not None else -1.0 for x in samples],
        "status_text": "Нет ответа от узла",
    }
    if valid:
        result["min_ms"] = round(min(valid), 2)
        result["max_ms"] = round(max(valid), 2)
        result["avg_ms"] = round(sum(valid) / len(valid), 2)
        if len(valid) > 1:
            diffs = [abs(valid[i] - valid[i - 1]) for i in range(1, len(valid))]
            result["jitter_ms"] = round(sum(diffs) / len(diffs), 2)

        loss = result["packet_loss_percent"]
        avg = result["avg_ms"]
        jit = result["jitter_ms"]
        if loss == 0 and avg <= 3.5 and jit <= 2.0:
            result["status_text"] = "Отличная стабильность (минимальная задержка)"
        elif loss < 2 and avg <= 12.0 and jit <= 4.0:
            result["status_text"] = "Хорошая стабильность"
        elif loss >= 4 or jit > 10.0:
            result["status_text"] = "Высокая нестабильность (высокий джиттер или потери)"
        else:
            result["status_text"] = "Удовлетворительно"
    return result


def test_gateway_latency_and_jitter(gateway_ip: str, count: int = 20) -> Dict[str, Any]:
    """Честная серия из 20 нативных ICMP-пингов до роутера (интервал 0.2с, без срабатывания ICMP rate-limit)."""
    samples: List[Optional[float]] = []
    for i in range(count):
        samples.append(ping_once(gateway_ip, timeout_ms=800))
        if i < count - 1:
            time.sleep(0.2)
    return _compute_ping_stats(samples, gateway_ip)


def test_external_latency(target: str = "1.1.1.1", count: int = 20) -> Dict[str, Any]:
    """Честная серия из 20 нативных ICMP-пингов до интернета (интервал 0.15с, БЕЗ повторов)."""
    samples: List[Optional[float]] = []
    for i in range(count):
        samples.append(ping_once(target, timeout_ms=900))
        if i < count - 1:
            time.sleep(0.15)
    return _compute_ping_stats(samples, target)


def _udp_dns_query(server_ip: str, domain: str, timeout: float = 1.4) -> Optional[float]:
    """Прямой RFC 1035 UDP-запрос к DNS-серверу на порт 53."""
    tx_id = random.randint(1, 65535)
    header = struct.pack(">HHHHHH", tx_id, 0x0100, 1, 0, 0, 0)
    qname = b"".join(
        bytes([len(part)]) + part.encode("ascii") for part in domain.split(".") if part
    ) + b"\x00"
    question = struct.pack(">HH", 1, 1)
    packet = header + qname + question

    t0 = time.perf_counter()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(timeout)
            sock.sendto(packet, (server_ip, 53))
            resp, _ = sock.recvfrom(512)
            elapsed = (time.perf_counter() - t0) * 1000.0
            if len(resp) >= 12 and struct.unpack(">H", resp[:2])[0] == tx_id:
                return elapsed
    except Exception:
        return None
    return None


def benchmark_dns(configured_dns: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Честный параллельный UDP-бенчмарк системного и публичных DNS серверов."""
    sys_ip = configured_dns[0] if configured_dns else "192.168.1.1"
    dns_servers = [
        {"name": "Системный DNS", "ip": sys_ip, "provider": f"Текущий ({sys_ip})", "is_system": True},
        {"name": "Cloudflare DNS", "ip": "1.1.1.1", "provider": "Cloudflare Fast & Privacy", "is_system": False},
        {"name": "Google Public DNS", "ip": "8.8.8.8", "provider": "Google Public DNS", "is_system": False},
        {"name": "Quad9 Secure DNS", "ip": "9.9.9.9", "provider": "Quad9 (Malware Block)", "is_system": False},
        {"name": "AdGuard DNS", "ip": "94.140.14.14", "provider": "AdGuard (Ad Blocking)", "is_system": False},
        {"name": "Яндекс.DNS", "ip": "77.88.8.8", "provider": "Yandex Basic DNS", "is_system": False},
    ]
    domains = ("google.com", "cloudflare.com", "microsoft.com")

    def _bench_one(srv: Dict[str, Any]) -> Dict[str, Any]:
        times: List[float] = []
        for dom in domains:
            ms = _udp_dns_query(srv["ip"], dom, timeout=1.4)
            if ms is not None:
                times.append(ms)
        if not times and srv["is_system"]:
            t0 = time.perf_counter()
            try:
                socket.getaddrinfo("cloudflare.com", 443)
                times.append((time.perf_counter() - t0) * 1000.0)
            except Exception:
                pass

        avg_t = round(sum(times) / len(times), 1) if times else 999.0
        return {
            "name": srv["name"],
            "ip": srv["ip"],
            "provider": srv["provider"],
            "latency_ms": avg_t,
            "fastest": False,
            "is_system": srv["is_system"],
        }

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(_bench_one, dns_servers))

    valid = [r for r in results if r["latency_ms"] < 800]
    if valid:
        min_r = min(valid, key=lambda x: x["latency_ms"])
        min_r["fastest"] = True

    return results


def find_optimal_mtu(target_ip: str = "8.8.8.8") -> Dict[str, Any]:
    """Определение оптимального MTU без фрагментации (сначала мгновенная проверка 1500)."""
    test_sizes = [1472, 1464, 1452, 1440, 1400]
    best_size = 1472

    for sz in test_sizes:
        out = run_cmd(["ping", "-f", "-l", str(sz), "-n", "1", "-w", "1000", target_ip], timeout=2)
        low = out.lower()
        if "fragmented" in low or "фрагментац" in low:
            continue
        if "reply from" in low or "ответ от" in low:
            best_size = sz
            break

    mtu_total = best_size + 28
    return {
        "payload_bytes": best_size,
        "optimal_mtu": mtu_total,
        "standard_1500": (mtu_total == 1500),
        "note": (
            "Стандартный Ethernet MTU 1500"
            if mtu_total == 1500
            else f"Уменьшенный MTU {mtu_total} (туннель PPPoE / VPN)"
        ),
    }


def run_full_scan(progress_callback=None) -> Dict[str, Any]:
    """Быстрое комплексное сканирование (~5 сек) с нативным ICMP и реальным BSS RSSI."""
    data: Dict[str, Any] = {}

    def report(pct: int, text: str) -> None:
        if progress_callback:
            progress_callback(pct, text)

    t_scan_start = time.perf_counter()
    report(6, "Инициализация аппаратного сканирования эфира (WlanScan)...")
    trigger_wlan_scan()

    report(16, "Определение физического адаптера, маршрутов и активных VPN...")
    active_phys = detect_active_physical_adapter()
    conn = get_current_connection_details(active_phys=active_phys)
    net_cfg = get_network_config(active_phys=active_phys)
    if not net_cfg.get("dns_servers") and net_cfg.get("gateway_ip"):
        net_cfg["dns_servers"] = [net_cfg["gateway_ip"]]

    data["connection"] = conn
    data["wifi"] = conn
    data["network"] = net_cfg
    gw_ip = net_cfg["gateway_ip"]

    report(30, "Анализ профиля Windows, драйвера, портов, сокетов и устройств LAN...")
    with ThreadPoolExecutor(max_workers=6) as pool:
        f_prof = pool.submit(
            get_network_profile,
            conn.get("adapter_name", ""),
            conn.get("ssid", ""),
            conn.get("interface_index", 0),
        )
        f_auto = pool.submit(get_wlan_autoconfig_status, conn.get("is_wireless", True))
        f_tcp = pool.submit(
            get_tcp_and_adapter_properties,
            conn.get("adapter_name", ""),
            conn.get("adapter_desc", ""),
            conn.get("is_wireless", True),
        )
        f_ports = pool.submit(scan_router_ports, gw_ip)
        f_conns = pool.submit(scan_local_connections)
        f_lan = pool.submit(
            scan_lan_devices,
            net_cfg.get("client_ip", ""),
            gw_ip,
            conn.get("mac_address", ""),
        )

        data["network_profile"] = f_prof.result()
        data["wlan_autoconfig"] = f_auto.result()
        data["tcp_driver"] = f_tcp.result()
        data["router_ports"] = f_ports.result()
        data["local_conns"] = f_conns.result()
        data["lan_devices"] = f_lan.result()

    elapsed_since_wlan = time.perf_counter() - t_scan_start
    if conn.get("is_wireless") and elapsed_since_wlan < 1.5:
        time.sleep(1.5 - elapsed_since_wlan)

    report(50, "Чтение реального RSSI соседних сетей (WlanGetNetworkBssList)...")
    neighbors, loc_warn = scan_neighbor_networks(trigger_scan=False)
    data["neighbors"] = neighbors
    data["location_warning"] = loc_warn
    data["channel_spectrum"] = analyze_channel_spectrum(neighbors, conn.get("bssid", ""))

    # Подтягиваем точный аппаратный RSSI текущей точки, если он есть
    if not conn.get("is_ethernet") and conn.get("bssid"):
        cur_entry = next(
            (n for n in neighbors if n.get("bssid", "").lower() == conn["bssid"].lower()),
            None,
        )
        if cur_entry and cur_entry.get("rssi_source") == "hardware":
            conn["rssi_dbm"] = cur_entry["rssi_dbm"]
            conn["rssi_exact"] = True

    report(65, "Прямой UDP-бенчмарк DNS и проверка MTU...")
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_dns = pool.submit(benchmark_dns, net_cfg.get("dns_servers"))
        f_mtu = pool.submit(find_optimal_mtu, "8.8.8.8")
        data["dns_benchmark"] = f_dns.result()
        data["mtu"] = f_mtu.result()

    report(78, f"Точный ICMP-замер до роутера ({gw_ip}, 20 пакетов)...")
    f_lan_ping = None
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_lan_ping = pool.submit(test_gateway_latency_and_jitter, gw_ip, 20)
        f_wan_ping = pool.submit(test_external_latency, "1.1.1.1", 20)
        data["gateway_health"] = f_lan_ping.result()
        data["external_health"] = f_wan_ping.result()

    # Полноценный многопоточный Speedtest & Bufferbloat вынесен в speedtest_engine.py
    data["bufferbloat"] = {
        "tested": False,
        "idle_latency_ms": data["external_health"].get("avg_ms", 0.0),
        "loaded_latency_ms": 0.0,
        "download_latency_ms": 0.0,
        "upload_latency_ms": 0.0,
        "download_delta_ms": 0.0,
        "upload_delta_ms": 0.0,
        "delta_ms": 0.0,
        "download_mbps": 0.0,
        "upload_mbps": 0.0,
        "bufferbloat_detected": False,
        "grade": "—",
    }

    report(100, "Аудит завершён!")
    data["timestamp"] = time.strftime("%Y-%m-%d %H:%M:%S")
    data["scan_duration_sec"] = round(time.perf_counter() - t_scan_start, 2)
    return data
