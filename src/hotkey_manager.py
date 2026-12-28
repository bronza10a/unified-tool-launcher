"""Global Windows hotkey manager using RegisterHotKey + QAbstractNativeEventFilter."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PyQt6.QtCore import QAbstractNativeEventFilter, QObject, pyqtSignal

from src.logger import get_logger

_log = get_logger("hotkey")

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000

HOTKEY_PRESETS: list[tuple[str, str]] = [
    ("Ctrl+Alt+Space", "Ctrl + Alt + Space"),
    ("Ctrl+Alt+L", "Ctrl + Alt + L"),
    ("Ctrl+Shift+Space", "Ctrl + Shift + Space"),
    ("Ctrl+Alt+U", "Ctrl + Alt + U"),
]


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    """Parse hotkey string like 'Ctrl+Alt+Space' into (modifiers, vk_code)."""
    parts = [p.strip().lower() for p in str(spec or "").split("+") if p.strip()]
    if not parts:
        return None
    mods = MOD_NOREPEAT
    vk = 0
    for p in parts:
        if p in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif p == "alt":
            mods |= MOD_ALT
        elif p == "shift":
            mods |= MOD_SHIFT
        elif p == "space":
            vk = 0x20
        elif len(p) == 1 and p.isalnum():
            vk = ord(p.upper())
        elif p.startswith("f") and p[1:].isdigit():
            fn = int(p[1:])
            if 1 <= fn <= 12:
                vk = 0x6F + fn
        else:
            return None
    if vk == 0:
        return None
    return mods, vk


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


class GlobalHotkeyManager(QAbstractNativeEventFilter, QObject):
    """Registers a single system-wide hotkey and listens for single-instance activation messages."""

    triggered = pyqtSignal()
    activate_requested = pyqtSignal()
    _HOTKEY_ID = 0x4711

    def __init__(self, parent: QObject | None = None) -> None:
        QAbstractNativeEventFilter.__init__(self)
        QObject.__init__(self, parent)
        self._registered = False
        self._current_spec = ""
        self._installed = False
        from src.win_utils import get_activate_window_message_id

        self._activate_msg_id = get_activate_window_message_id()

    def install(self, app) -> None:
        if sys.platform != "win32" or app is None or self._installed:
            return
        app.installNativeEventFilter(self)
        self._installed = True

    def register(self, spec: str) -> tuple[bool, str]:
        if sys.platform != "win32":
            return False, "Глобальные клавиши поддерживаются только в Windows."
        self.unregister()
        parsed = parse_hotkey(spec)
        if parsed is None:
            return False, f"Некорректная комбинация: {spec}"
        mods, vk = parsed
        try:
            user32 = ctypes.windll.user32
            user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
            user32.RegisterHotKey.restype = wintypes.BOOL
            ok = bool(user32.RegisterHotKey(None, self._HOTKEY_ID, mods, vk))
            if ok:
                self._registered = True
                self._current_spec = spec
                _log.info("Registered global hotkey: %s", spec)
                return True, f"Горячая клавиша активна: {spec}"
            return False, f"Не удалось зарегистрировать {spec} (возможно, занята другой программой)."
        except Exception as exc:
            return False, str(exc)

    def unregister(self) -> None:
        if sys.platform != "win32" or not self._registered:
            return
        try:
            ctypes.windll.user32.UnregisterHotKey(None, self._HOTKEY_ID)
        except Exception:
            pass
        self._registered = False
        self._current_spec = ""

    def nativeEventFilter(self, event_type, message):  # type: ignore[override]
        if sys.platform != "win32":
            return False, 0
        try:
            if bytes(event_type) == b"windows_generic_MSG" and message:
                msg = _MSG.from_address(int(message))
                if self._activate_msg_id and msg.message == self._activate_msg_id:
                    self.activate_requested.emit()
                    return True, 0
                if self._registered and msg.message == WM_HOTKEY and int(msg.wParam) == self._HOTKEY_ID:
                    self.triggered.emit()
                    return True, 0
        except Exception:
            pass
        return False, 0
