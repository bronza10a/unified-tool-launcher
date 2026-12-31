"""Windows-specific utilities: UAC check, de-elevated launch, Explorer select, autostart."""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

from src.paths import APP_NAME

TASK_NAME = APP_NAME


def is_windows() -> bool:
    return sys.platform == "win32"


def set_app_user_model_id(app_id: str = "UnifiedToolLauncher.App.1") -> None:
    """Bind the process to an explicit Windows AppUserModelID for proper taskbar grouping/icon."""
    if not is_windows():
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass


_PINNED_HICONS: list[int] = []


def set_window_taskbar_icon(hwnd: int, ico_path: str | Path) -> bool:
    """Explicitly set native Win32 window and class icons (big & small) and allow UIPI WM_GETICON."""
    if not is_windows() or not hwnd:
        return False
    path = Path(ico_path)
    try:
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        WM_SETICON = 0x0080
        WM_GETICON = 0x007F
        MSGFLT_ALLOW = 1
        ICON_SMALL = 0
        ICON_BIG = 1
        GCLP_HICON = -14
        GCLP_HICONSM = -34
        SM_CXICON = 11
        SM_CYICON = 12
        SM_CXSMICON = 49
        SM_CYSMICON = 50

        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.LoadImageW.argtypes = [
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.SendMessageW.restype = wintypes.LPARAM

        # 64-bit safe SetClassLongPtrW (fallback to SetClassLongW on 32-bit)
        set_class_long = getattr(user32, "SetClassLongPtrW", None) or user32.SetClassLongW
        set_class_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_class_long.restype = ctypes.c_size_t

        big_w = max(32, user32.GetSystemMetrics(SM_CXICON) or 32)
        big_h = max(32, user32.GetSystemMetrics(SM_CYICON) or 32)
        small_w = max(16, user32.GetSystemMetrics(SM_CXSMICON) or 16)
        small_h = max(16, user32.GetSystemMetrics(SM_CYSMICON) or 16)

        h_big = 0
        h_small = 0
        # When frozen, prefer embedded .exe PE icon resources as primary.
        if getattr(sys, "frozen", False):
            large_arr = (wintypes.HICON * 1)()
            small_arr = (wintypes.HICON * 1)()
            shell32.ExtractIconExW.argtypes = [
                wintypes.LPCWSTR,
                ctypes.c_int,
                ctypes.POINTER(wintypes.HICON),
                ctypes.POINTER(wintypes.HICON),
                wintypes.UINT,
            ]
            shell32.ExtractIconExW.restype = wintypes.UINT
            count = shell32.ExtractIconExW(sys.executable, 0, large_arr, small_arr, 1)
            if count > 0:
                if large_arr[0]:
                    h_big = int(large_arr[0])
                if small_arr[0]:
                    h_small = int(small_arr[0])

        if (not h_big or not h_small) and path.exists():
            if not h_big:
                h_big = user32.LoadImageW(None, str(path), IMAGE_ICON, big_w, big_h, LR_LOADFROMFILE) or 0
            if not h_small:
                h_small = user32.LoadImageW(None, str(path), IMAGE_ICON, small_w, small_h, LR_LOADFROMFILE) or 0

        win_hwnd = wintypes.HWND(hwnd)
        applied = False
        if h_big:
            _PINNED_HICONS.append(int(h_big))
            user32.SendMessageW(win_hwnd, WM_SETICON, ICON_BIG, wintypes.LPARAM(int(h_big)))
            set_class_long(win_hwnd, GCLP_HICON, ctypes.c_ssize_t(int(h_big)))
            applied = True
        if h_small:
            _PINNED_HICONS.append(int(h_small))
            user32.SendMessageW(win_hwnd, WM_SETICON, ICON_SMALL, wintypes.LPARAM(int(h_small)))
            set_class_long(win_hwnd, GCLP_HICONSM, ctypes.c_ssize_t(int(h_small)))
            applied = True

        # Allow medium-integrity explorer.exe to query WM_GETICON on a UAC-elevated window
        try:
            user32.ChangeWindowMessageFilterEx.argtypes = [
                wintypes.HWND,
                wintypes.UINT,
                wintypes.DWORD,
                ctypes.c_void_p,
            ]
            user32.ChangeWindowMessageFilterEx.restype = wintypes.BOOL
            user32.ChangeWindowMessageFilterEx(win_hwnd, WM_GETICON, MSGFLT_ALLOW, None)
        except Exception:
            pass

        return applied
    except Exception:
        return False


def is_admin() -> bool:
    if not is_windows():
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def open_in_explorer(path: str) -> bool:
    if not path:
        return False
    norm = os.path.normpath(path)
    if not is_windows():
        return False
    try:
        if os.path.exists(norm):
            subprocess.Popen(["explorer.exe", "/select,", norm])
        else:
            parent = os.path.dirname(norm)
            if os.path.isdir(parent):
                subprocess.Popen(["explorer.exe", parent])
            else:
                return False
        return True
    except OSError:
        return False


def _launch_via_shell_token(
    application: str,
    command_line: str,
    cwd: str | None,
    show_console: bool,
) -> int | None:
    """Launch a process using Explorer's medium-integrity token (Win32 API)."""
    if not is_windows():
        return None

    PROCESS_QUERY_INFORMATION = 0x0400
    TOKEN_DUPLICATE = 0x0002
    TOKEN_QUERY = 0x0008
    TOKEN_ASSIGN_PRIMARY = 0x0001
    TOKEN_ADJUST_DEFAULT = 0x0080
    TOKEN_ADJUST_SESSIONID = 0x0100
    SECURITY_IMPERSONATION = 2
    TOKEN_PRIMARY = 1
    CREATE_NEW_CONSOLE = 0x00000010
    CREATE_NO_WINDOW = 0x08000000
    LOGON_WITH_PROFILE = 0x00000001

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32
    user32 = ctypes.windll.user32

    user32.GetShellWindow.restype = wintypes.HWND
    shell_hwnd = user32.GetShellWindow()
    if not shell_hwnd:
        return None

    shell_pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(shell_hwnd, ctypes.byref(shell_pid))
    if not shell_pid.value:
        return None

    h_shell_proc = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, shell_pid.value)
    if not h_shell_proc:
        return None

    h_shell_token = wintypes.HANDLE()
    h_primary_token = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(
            h_shell_proc,
            TOKEN_DUPLICATE | TOKEN_QUERY | TOKEN_ASSIGN_PRIMARY,
            ctypes.byref(h_shell_token),
        ):
            return None

        desired_access = (
            TOKEN_ASSIGN_PRIMARY
            | TOKEN_DUPLICATE
            | TOKEN_QUERY
            | TOKEN_ADJUST_DEFAULT
            | TOKEN_ADJUST_SESSIONID
        )
        if not advapi32.DuplicateTokenEx(
            h_shell_token,
            desired_access,
            None,
            SECURITY_IMPERSONATION,
            TOKEN_PRIMARY,
            ctypes.byref(h_primary_token),
        ):
            return None

        si = STARTUPINFOW()
        si.cb = ctypes.sizeof(si)
        pi = PROCESS_INFORMATION()

        creation_flags = CREATE_NEW_CONSOLE if show_console else CREATE_NO_WINDOW
        cmd_buf = ctypes.create_unicode_buffer(command_line)
        app_arg = application if application else None
        cwd_arg = cwd if cwd else None

        ok = advapi32.CreateProcessWithTokenW(
            h_primary_token,
            LOGON_WITH_PROFILE,
            app_arg,
            cmd_buf,
            creation_flags,
            None,
            cwd_arg,
            ctypes.byref(si),
            ctypes.byref(pi),
        )
        if not ok:
            return None

        pid = int(pi.dwProcessId)
        kernel32.CloseHandle(pi.hThread)
        kernel32.CloseHandle(pi.hProcess)
        return pid
    except Exception:
        return None
    finally:
        if h_primary_token:
            kernel32.CloseHandle(h_primary_token)
        if h_shell_token:
            kernel32.CloseHandle(h_shell_token)
        kernel32.CloseHandle(h_shell_proc)


def launch_deelevated(
    exe_or_args: str | list[str],
    cwd: str | None = None,
    show_console: bool = False,
) -> tuple[int | None, bool]:
    """Attempt to launch a non-elevated process if currently running as admin.

    Returns (pid, was_deelevated). Falls back to subprocess.Popen on failure.
    """
    if isinstance(exe_or_args, list):
        app = exe_or_args[0]
        cmd_line = subprocess.list2cmdline(exe_or_args)
        popen_args = exe_or_args
    else:
        app = ""
        cmd_line = exe_or_args
        popen_args = exe_or_args

    if is_windows() and is_admin():
        pid = _launch_via_shell_token(app, cmd_line, cwd, show_console)
        if pid is not None:
            return pid, True

    creation_flags = 0
    if is_windows():
        creation_flags = (
            subprocess.CREATE_NEW_CONSOLE if show_console else subprocess.CREATE_NO_WINDOW
        )
    mei_base = str(getattr(sys, "_MEIPASS", "") or "").rstrip("\\/").lower()
    if cwd:
        try:
            cwd_norm = str(Path(cwd).resolve()).lower()
            if (mei_base and cwd_norm.startswith(mei_base)) or "\\_mei" in cwd_norm or "/_mei" in cwd_norm:
                cwd = str(Path(sys.executable).resolve().parent) if getattr(sys, "frozen", False) else str(Path.home())
        except OSError:
            pass
    elif getattr(sys, "frozen", False):
        cwd = str(Path(sys.executable).resolve().parent)

    proc = subprocess.Popen(
        popen_args,
        cwd=cwd or None,
        env=clean_child_env(),
        close_fds=True,
        creationflags=creation_flags,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc.pid, False


def get_launch_command_for_autostart(minimized: bool = True) -> str:
    flag = " --minimized" if minimized else ""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"{flag}'
    main_py = Path(__file__).resolve().parent.parent / "main.py"
    return f'"{Path(sys.executable).resolve()}" "{main_py}"{flag}'


_RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def get_windows_autostart() -> bool:
    """Fast non-elevated check in HKCU\\...\\Run (< 1 ms, no subprocess)."""
    if not is_windows():
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, TASK_NAME)
            return bool(str(val or "").strip())
    except FileNotFoundError:
        return False
    except OSError:
        return False


def set_windows_autostart(enabled: bool, command: str | None = None) -> tuple[bool, str]:
    """Toggle Windows autostart via HKCU\\...\\Run (works without admin rights)."""
    if not is_windows():
        return False, "Автозапуск поддерживается только в Windows."
    try:
        import winreg

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, _RUN_REG_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                cmd = command or get_launch_command_for_autostart(minimized=True)
                winreg.SetValueEx(key, TASK_NAME, 0, winreg.REG_SZ, cmd)
                return True, "Автозапуск включён (HKCU Run)."
            try:
                winreg.DeleteValue(key, TASK_NAME)
            except FileNotFoundError:
                pass
            return True, "Автозапуск выключен."
    except OSError as exc:
        return False, f"Ошибка изменения автозапуска: {exc}"


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


def run_elevated(
    executable: str,
    params: str = "",
    cwd: str | None = None,
    *,
    show_window: bool = False,
    wait: bool = True,
    timeout: float = 45.0,
) -> tuple[bool, int, str]:
    """Run a single executable elevated via UAC ShellExecuteExW ('runas').

    Returns (success, exit_code_or_pid, error_message).
    """
    if not is_windows():
        return False, -1, "UAC поддерживается только в Windows."
    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SW_HIDE = 0
    SW_SHOWNORMAL = 1
    WAIT_OBJECT_0 = 0
    WAIT_TIMEOUT = 0x00000102
    ERROR_CANCELLED = 1223

    mei_base = str(getattr(sys, "_MEIPASS", "") or "").rstrip("\\/").lower()
    safe_cwd = cwd
    if safe_cwd:
        try:
            cwd_norm = str(Path(safe_cwd).resolve()).lower()
            if (mei_base and cwd_norm.startswith(mei_base)) or "\\_mei" in cwd_norm or "/_mei" in cwd_norm:
                safe_cwd = str(Path(sys.executable).resolve().parent) if getattr(sys, "frozen", False) else str(Path.home())
        except OSError:
            pass

    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
    sei.fMask = SEE_MASK_NOCLOSEPROCESS
    sei.hwnd = None
    sei.lpVerb = "runas"
    sei.lpFile = str(executable)
    sei.lpParameters = params or None
    sei.lpDirectory = safe_cwd or None
    sei.nShow = SW_SHOWNORMAL if show_window else SW_HIDE

    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.GetProcessId.argtypes = [wintypes.HANDLE]
    kernel32.GetProcessId.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    ok = shell32.ShellExecuteExW(ctypes.byref(sei))
    if not ok:
        err_code = int(kernel32.GetLastError())
        if err_code == ERROR_CANCELLED:
            return False, ERROR_CANCELLED, "Запрос прав администратора (UAC) отменён пользователем."
        return False, err_code, f"ShellExecuteExW вернул ошибку {err_code}."

    h_proc = sei.hProcess
    if not h_proc:
        return True, 0, ""

    try:
        if not wait:
            pid = int(kernel32.GetProcessId(h_proc))
            return True, pid, ""

        ms = int(max(1.0, float(timeout)) * 1000)
        wait_res = kernel32.WaitForSingleObject(h_proc, ms)
        if wait_res == WAIT_TIMEOUT:
            return False, -1, f"Превышен таймаут ожидания повышенного процесса ({timeout:.0f} с)."
        if wait_res != WAIT_OBJECT_0:
            return False, -1, f"Ошибка ожидания процесса (код {wait_res})."
        exit_code = wintypes.DWORD(0)
        kernel32.GetExitCodeProcess(h_proc, ctypes.byref(exit_code))
        code = int(exit_code.value)
        if code == 0:
            return True, 0, ""
        return False, code, f"Повышенная команда завершилась с кодом {code}."
    finally:
        kernel32.CloseHandle(h_proc)


def run_elevated_powershell(
    ps_command: str,
    *,
    timeout: float = 45.0,
) -> tuple[bool, str]:
    """Execute a PowerShell command with UAC elevation, capturing output via temp file."""
    import tempfile

    if not is_windows():
        return False, "UAC поддерживается только в Windows."

    fd_out, out_path = tempfile.mkstemp(prefix="utl_uac_out_", suffix=".txt")
    os.close(fd_out)
    fd_ps, ps_path = tempfile.mkstemp(prefix="utl_uac_", suffix=".ps1")
    os.close(fd_ps)

    try:
        safe_out = out_path.replace("'", "''")
        wrapped = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n"
            "$ErrorActionPreference = 'Continue'\n"
            "$global:LASTEXITCODE = 0\n"
            "try {\n"
            f"  $res = & {{ {ps_command} }} 2>&1 | Out-String\n"
            "  $ec = if ($null -ne $LASTEXITCODE -and $LASTEXITCODE -ne 0) { [int]$LASTEXITCODE } elseif (-not $?) { 1 } else { 0 }\n"
            f"  [System.IO.File]::WriteAllText('{safe_out}', $res, [System.Text.Encoding]::UTF8)\n"
            "  exit $ec\n"
            "} catch {\n"
            f"  [System.IO.File]::WriteAllText('{safe_out}', $_.Exception.ToString(), [System.Text.Encoding]::UTF8)\n"
            "  exit 1\n"
            "}\n"
        )
        Path(ps_path).write_text(wrapped, encoding="utf-8-sig")

        if is_admin():
            res = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    ps_path,
                ],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=timeout,
            )
            ok = res.returncode == 0
            err = "" if ok else (res.stderr.decode("utf-8", errors="replace").strip())
        else:
            params = f'-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{ps_path}"'
            ok, _code, err = run_elevated("powershell.exe", params, show_window=False, wait=True, timeout=timeout)

        out_text = ""
        try:
            out_text = Path(out_path).read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            pass
        return ok, (out_text or err)
    except Exception as exc:
        return False, str(exc)
    finally:
        for p in (out_path, ps_path):
            try:
                Path(p).unlink(missing_ok=True)
            except OSError:
                pass


class SingleInstanceGuard:
    """Win32 Named Mutex guard preventing duplicate launcher processes."""

    def __init__(self, name: str = "Local\\UnifiedToolLauncher_SingleInstance_v2") -> None:
        self.name = name
        self._handle: int | None = None
        self.already_running = False

    def acquire(self) -> bool:
        if not is_windows():
            return True
        ERROR_ALREADY_EXISTS = 183
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.GetLastError.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.CreateMutexW(None, False, self.name)
        err = int(kernel32.GetLastError())
        if not handle:
            return True
        self._handle = int(handle)
        if err == ERROR_ALREADY_EXISTS:
            self.already_running = True
            return False
        return True

    def release(self) -> None:
        if is_windows() and self._handle:
            try:
                ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(self._handle))
            except Exception:
                pass
            self._handle = None


_ACTIVATE_MSG_ID: int | None = None


def get_activate_window_message_id() -> int:
    """Return a system-wide registered Win32 message ID for single-instance activation."""
    global _ACTIVATE_MSG_ID
    if _ACTIVATE_MSG_ID is not None:
        return _ACTIVATE_MSG_ID
    if not is_windows():
        _ACTIVATE_MSG_ID = 0
        return 0
    try:
        user32 = ctypes.windll.user32
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT
        _ACTIVATE_MSG_ID = int(user32.RegisterWindowMessageW("UnifiedToolLauncher_Activate_v2"))
    except Exception:
        _ACTIVATE_MSG_ID = 0
    return _ACTIVATE_MSG_ID


def broadcast_activate_existing_window() -> None:
    """Ask an already-running launcher instance to show and focus its window (zero Qt overhead)."""
    if not is_windows():
        return
    msg_id = get_activate_window_message_id()
    if not msg_id:
        return
    try:
        user32 = ctypes.windll.user32
        user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
        user32.AllowSetForegroundWindow.restype = wintypes.BOOL
        user32.AllowSetForegroundWindow(wintypes.DWORD(0xFFFFFFFF))
        user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        user32.PostMessageW(wintypes.HWND(0xFFFF), msg_id, 0, 0)
    except Exception:
        pass


def allow_activate_message(hwnd: int) -> None:
    """Allow broadcast activation messages through UIPI."""
    if not is_windows() or not hwnd:
        return
    msg_id = get_activate_window_message_id()
    if not msg_id:
        return
    try:
        user32 = ctypes.windll.user32
        user32.ChangeWindowMessageFilterEx.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        user32.ChangeWindowMessageFilterEx.restype = wintypes.BOOL
        user32.ChangeWindowMessageFilterEx(wintypes.HWND(hwnd), msg_id, 1, None)
    except Exception:
        pass


_PYI_ENV_PATH_KEYS = ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "TCL_LIBRARY", "TK_LIBRARY", "PYTHONHOME", "PYTHONPATH")


def clean_child_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    """Return a copy of the environment stripped of PyInstaller _PYI_*/_MEI* leakage."""
    src = base_env if base_env is not None else os.environ
    mei_dir = str(getattr(sys, "_MEIPASS", "") or "").rstrip("\\/").lower()
    cleaned: dict[str, str] = {}
    for key, val in src.items():
        uk = key.upper()
        if uk.startswith("_PYI_") or uk.startswith("_MEIPASS"):
            continue
        val_str = str(val)
        if uk in _PYI_ENV_PATH_KEYS and ("_mei" in val_str.lower() or (mei_dir and mei_dir in val_str.lower())):
            continue
        if uk == "PATH":
            parts = val_str.split(os.pathsep)
            kept: list[str] = []
            for seg in parts:
                seg_l = seg.strip().rstrip("\\/").lower()
                if not seg_l:
                    continue
                if (mei_dir and (seg_l == mei_dir or seg_l.startswith(mei_dir + os.sep) or seg_l.startswith(mei_dir + "/"))) or "\\_mei" in seg_l or "/_mei" in seg_l:
                    continue
                kept.append(seg)
            cleaned[key] = os.pathsep.join(kept)
            continue
        cleaned[key] = val_str
    return cleaned


def relaunch_as_admin(extra_args: list[str] | None = None) -> tuple[bool, str]:
    """Relaunch the current launcher process elevated via UAC, scrubbing PyInstaller env vars."""
    if not is_windows():
        return False, "Перезапуск от имени администратора поддерживается только в Windows."
    if is_admin():
        return True, "Лаунчер уже запущен от имени администратора."

    frozen = bool(getattr(sys, "frozen", False))
    base_args = [a for a in sys.argv[1:] if not a.startswith("--wait-pid=")]
    wait_arg = f"--wait-pid={os.getpid()}"
    if frozen:
        exe = sys.executable
        args = [*base_args, wait_arg, *(extra_args or [])]
        cwd = str(Path(sys.executable).resolve().parent)
    else:
        exe = sys.executable
        script = str(Path(sys.argv[0]).resolve())
        args = [script, *base_args, wait_arg, *(extra_args or [])]
        cwd = str(Path(script).parent)

    params = subprocess.list2cmdline(args) if args else ""

    # Temporarily remove PyInstaller env vars so ShellExecuteW child starts cleanly
    saved_env: dict[str, str] = {}
    for key in list(os.environ.keys()):
        uk = key.upper()
        if uk.startswith("_PYI_") or uk.startswith("_MEIPASS") or (
            uk in _PYI_ENV_PATH_KEYS and "_mei" in os.environ.get(key, "").lower()
        ):
            saved_env[key] = os.environ.pop(key)
    try:
        ok, _pid, err = run_elevated(exe, params, cwd=cwd, show_window=True, wait=False)
    finally:
        os.environ.update(saved_env)

    if ok:
        return True, "Запуск от имени администратора..."
    return False, err or "Запрос UAC отменён пользователем."
