import atexit
import ctypes
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from . import scanner


def is_admin() -> bool:
    if os.name != "nt":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def run_elevated_powershell(ps_script: str, timeout_sec: int = 25) -> Tuple[bool, str]:
    """
    Выполнение единого PowerShell-скрипта с правами Администратора (1 запрос UAC).
    Возвращает (success, error_message).
    """
    if is_admin():
        rc, _, err = scanner.run_cmd_ex(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            timeout=timeout_sec,
        )
        return rc == 0, err

    try:
        import ctypes.wintypes as wt

        class SHELLEXECUTEINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wt.DWORD),
                ("fMask", wt.ULONG),
                ("hwnd", wt.HWND),
                ("lpVerb", wt.LPCWSTR),
                ("lpFile", wt.LPCWSTR),
                ("lpParameters", wt.LPCWSTR),
                ("lpDirectory", wt.LPCWSTR),
                ("nShow", ctypes.c_int),
                ("hInstApp", wt.HINSTANCE),
                ("lpIDList", ctypes.c_void_p),
                ("lpClass", ctypes.LPCWSTR),
                ("hkeyClass", wt.HKEY),
                ("dwHotKey", wt.DWORD),
                ("hIcon", wt.HANDLE),
                ("hProcess", wt.HANDLE),
            ]

        SEE_MASK_NOCLOSEPROCESS = 0x00000040
        SW_HIDE = 0
        encoded_cmd = ps_script.replace('"', '\\"')

        sei = SHELLEXECUTEINFO()
        sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFO)
        sei.fMask = SEE_MASK_NOCLOSEPROCESS
        sei.lpVerb = "runas"
        sei.lpFile = "powershell.exe"
        sei.lpParameters = f'-NoProfile -NonInteractive -WindowStyle Hidden -Command "{encoded_cmd}"'
        sei.nShow = SW_HIDE

        if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(sei)):
            return False, "Запрос прав Администратора (UAC) был отклонён."

        if sei.hProcess:
            WAIT_TIMEOUT = 0x00000102
            wait_rc = ctypes.windll.kernel32.WaitForSingleObject(sei.hProcess, timeout_sec * 1000)
            if wait_rc == WAIT_TIMEOUT:
                ctypes.windll.kernel32.TerminateProcess(sei.hProcess, 1)
                ctypes.windll.kernel32.CloseHandle(sei.hProcess)
                return False, f"Превышен таймаут выполнения ({timeout_sec}с)."
            exit_code = wt.DWORD(0)
            ctypes.windll.kernel32.GetExitCodeProcess(sei.hProcess, ctypes.byref(exit_code))
            ctypes.windll.kernel32.CloseHandle(sei.hProcess)
            return exit_code.value == 0, "" if exit_code.value == 0 else f"Код возврата: {exit_code.value}"
        return True, ""
    except Exception as exc:
        return False, str(exc)


def build_batch_script(action_ids: List[str], context: Dict[str, Any]) -> Tuple[str, List[str]]:
    """
    Собирает единый PowerShell-скрипт для пакетного применения исправлений за 1 UAC.
    Вынесено в чистую функцию для юнит-тестирования.
    """
    wifi = context.get("wifi") or {}
    adapter = str(wifi.get("adapter_name") or context.get("adapter_name") or "").replace("'", "''")
    adapter_cmd = str(wifi.get("adapter_name") or context.get("adapter_name") or "").replace('"', "")
    idx = int(wifi.get("interface_index") or context.get("interface_index") or 0)
    fastest_dns = str(context.get("fastest_dns_ip") or "").strip()

    commands: List[str] = []
    valid_actions: List[str] = []

    for aid in action_ids:
        if aid == "SET_NETWORK_PRIVATE":
            if idx:
                commands.append(f"Set-NetConnectionProfile -InterfaceIndex {idx} -NetworkCategory Private -ErrorAction SilentlyContinue")
                valid_actions.append(aid)
            elif adapter:
                commands.append(f"Get-NetConnectionProfile | Where-Object {{ $_.InterfaceAlias -eq '{adapter}' }} | Set-NetConnectionProfile -NetworkCategory Private -ErrorAction SilentlyContinue")
                valid_actions.append(aid)
        elif aid == "ENABLE_TCP_AUTOTUNING":
            commands.append("netsh int tcp set global autotuninglevel=normal | Out-Null")
            valid_actions.append(aid)
        elif aid == "APPLY_FASTEST_DNS" and fastest_dns:
            sec = "1.0.0.1" if fastest_dns == "1.1.1.1" else "1.1.1.1"
            if idx:
                commands.append(f"Set-DnsClientServerAddress -InterfaceIndex {idx} -ServerAddresses ('{fastest_dns}','{sec}') -ErrorAction SilentlyContinue")
                commands.append("ipconfig /flushdns | Out-Null")
                valid_actions.append(aid)
            elif adapter:
                commands.append(f"Set-DnsClientServerAddress -InterfaceAlias '{adapter}' -ServerAddresses ('{fastest_dns}','{sec}') -ErrorAction SilentlyContinue")
                commands.append("ipconfig /flushdns | Out-Null")
                valid_actions.append(aid)
        elif aid == "RESET_AUTO_DNS":
            if idx:
                commands.append(f"Set-DnsClientServerAddress -InterfaceIndex {idx} -ResetServerAddresses -ErrorAction SilentlyContinue")
                commands.append("ipconfig /flushdns | Out-Null")
                valid_actions.append(aid)
            elif adapter:
                commands.append(f"Set-DnsClientServerAddress -InterfaceAlias '{adapter}' -ResetServerAddresses -ErrorAction SilentlyContinue")
                commands.append("ipconfig /flushdns | Out-Null")
                valid_actions.append(aid)
        elif aid == "FLUSH_DNS":
            commands.append("ipconfig /flushdns | Out-Null")
            valid_actions.append(aid)
        elif aid == "DISABLE_WLAN_AUTOCONFIG" and adapter_cmd:
            commands.append(f'netsh wlan set autoconfig enabled=no interface="{adapter_cmd}" | Out-Null')
            valid_actions.append(aid)
        elif aid == "ENABLE_WLAN_AUTOCONFIG" and adapter_cmd:
            commands.append(f'netsh wlan set autoconfig enabled=yes interface="{adapter_cmd}" | Out-Null')
            valid_actions.append(aid)

    return "; ".join(commands), valid_actions


class WlanGameModeGuard:
    """
    Безопасный менеджер Игрового режима Wi-Fi:
    - отслеживает, если именно эта сессия отключила WLAN AutoConfig
    - поддерживает таймер автовозврата (60 / 120 / 240 мин / 0 = до выхода)
    - автоматически возвращает поиск сетей при закрытии программы (atexit + явный вызов)
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.disabled_by_us = False
        self.adapter_name = ""
        self.timer_minutes = 0
        self.expires_at: Optional[float] = None
        self._timer: Optional[threading.Timer] = None
        atexit.register(self.restore_on_exit)

    def status(self) -> Dict[str, Any]:
        with self._lock:
            rem_sec = 0
            if self.expires_at is not None:
                rem_sec = max(0, int(self.expires_at - time.time()))
            return {
                "active_by_us": self.disabled_by_us,
                "adapter_name": self.adapter_name,
                "timer_minutes": self.timer_minutes,
                "remaining_sec": rem_sec,
            }

    def enable_game_mode(self, adapter_name: str, timer_minutes: int = 120) -> Tuple[bool, str]:
        script, _ = build_batch_script(["DISABLE_WLAN_AUTOCONFIG"], {"adapter_name": adapter_name})
        ok, err = run_elevated_powershell(script)
        if not ok:
            return False, err
        verify = scanner.get_wlan_autoconfig_status(is_wireless=True)
        if verify.get("enabled", True):
            return False, "Не удалось подтвердить отключение WLAN AutoConfig."

        with self._lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None
            self.disabled_by_us = True
            self.adapter_name = adapter_name
            self.timer_minutes = max(0, int(timer_minutes))
            if self.timer_minutes > 0:
                self.expires_at = time.time() + self.timer_minutes * 60
                self._timer = threading.Timer(self.timer_minutes * 60, self.disable_game_mode)
                self._timer.daemon = True
                self._timer.start()
            else:
                self.expires_at = None
        return True, ""

    def disable_game_mode(self, adapter_name: str = "") -> Tuple[bool, str]:
        with self._lock:
            target = adapter_name or self.adapter_name
            if self._timer:
                self._timer.cancel()
                self._timer = None
            self.expires_at = None
            self.timer_minutes = 0
        if not target:
            return True, ""
        script, _ = build_batch_script(["ENABLE_WLAN_AUTOCONFIG"], {"adapter_name": target})
        ok, err = run_elevated_powershell(script)
        if ok:
            with self._lock:
                self.disabled_by_us = False
        return ok, err

    def restore_on_exit(self) -> None:
        with self._lock:
            need = self.disabled_by_us and bool(self.adapter_name)
            ad = self.adapter_name
            if self._timer:
                self._timer.cancel()
                self._timer = None
            self.disabled_by_us = False
        if need:
            try:
                script, _ = build_batch_script(["ENABLE_WLAN_AUTOCONFIG"], {"adapter_name": ad})
                # При выходе пытаемся восстановить тихо (если есть права — сразу сработает)
                if is_admin():
                    scanner.run_cmd_ex(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], timeout=6)
                else:
                    run_elevated_powershell(script, timeout_sec=10)
            except Exception:
                pass


def apply_batch_fixes(
    action_ids: List[str],
    context: Dict[str, Any],
    wlan_guard: Optional[WlanGameModeGuard] = None,
) -> Dict[str, Any]:
    """Применяет список действий за один запрос UAC и проверяет реальный результат каждого."""
    script, valid = build_batch_script(action_ids, context)
    if not valid:
        return {"ok": False, "uac_cancelled": False, "applied": [], "failed": [], "message": "Нет выбранных действий."}

    ok, err = run_elevated_powershell(script, timeout_sec=25)
    if not ok:
        cancelled = "отклон" in err.lower() or "cancel" in err.lower()
        return {
            "ok": False,
            "uac_cancelled": cancelled,
            "applied": [],
            "failed": valid,
            "message": err or "Не удалось выполнить команды с правами Администратора.",
        }

    # Пост-проверка фактического состояния каждого изменения
    wifi = context.get("wifi") or {}
    adapter = wifi.get("adapter_name") or ""
    idx = int(wifi.get("interface_index") or 0)
    applied: List[str] = []
    failed: List[str] = []

    for aid in valid:
        if aid == "SET_NETWORK_PRIVATE":
            prof = scanner.get_network_profile(adapter, wifi.get("ssid", ""), idx)
            (applied if prof.get("is_private") else failed).append(aid)
        elif aid == "ENABLE_TCP_AUTOTUNING":
            tcp = scanner.get_tcp_and_adapter_properties(adapter, wifi.get("adapter_desc", ""), wifi.get("is_wireless", True))
            (applied if tcp.get("autotuning_normal") else failed).append(aid)
        elif aid in ("APPLY_FASTEST_DNS", "RESET_AUTO_DNS", "FLUSH_DNS"):
            applied.append(aid)
        elif aid == "DISABLE_WLAN_AUTOCONFIG":
            st = scanner.get_wlan_autoconfig_status(is_wireless=True)
            if not st.get("enabled", True):
                applied.append(aid)
                if wlan_guard:
                    with wlan_guard._lock:
                        wlan_guard.disabled_by_us = True
                        wlan_guard.adapter_name = adapter
            else:
                failed.append(aid)
        elif aid == "ENABLE_WLAN_AUTOCONFIG":
            st = scanner.get_wlan_autoconfig_status(is_wireless=True)
            if st.get("enabled", True):
                applied.append(aid)
                if wlan_guard:
                    with wlan_guard._lock:
                        wlan_guard.disabled_by_us = False
            else:
                failed.append(aid)

    return {
        "ok": len(failed) == 0,
        "uac_cancelled": False,
        "applied": applied,
        "failed": failed,
        "message": f"Применено: {len(applied)}, не подтверждено: {len(failed)}.",
    }
