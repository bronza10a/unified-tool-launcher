"""Folder scanner and .bat parser to discover scripts and target process names."""

from __future__ import annotations

import os
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

VALID_EXTENSIONS = {".bat", ".cmd", ".exe", ".lnk", ".url"}

EXCLUDE_NAME_PATTERNS = [
    re.compile(r"^unins\d*", re.IGNORECASE),
    re.compile(r"uninstall", re.IGNORECASE),
    re.compile(r"setup", re.IGNORECASE),
    re.compile(r"update(r)?", re.IGNORECASE),
    re.compile(r"vcredist", re.IGNORECASE),
    re.compile(r"dxsetup", re.IGNORECASE),
    re.compile(r"crashreporter", re.IGNORECASE),
    re.compile(r"install(er)?", re.IGNORECASE),
]

SYSTEM_EXES = {
    "cmd.exe",
    "taskkill.exe",
    "netsh.exe",
    "sc.exe",
    "powershell.exe",
    "pwsh.exe",
    "chcp.exe",
    "timeout.exe",
    "findstr.exe",
    "find.exe",
    "ping.exe",
    "reg.exe",
    "where.exe",
    "whoami.exe",
    "wmic.exe",
    "xcopy.exe",
    "robocopy.exe",
    "certutil.exe",
    "curl.exe",
    "explorer.exe",
    "notepad.exe",
    "conhost.exe",
    "start.exe",
    "choice.exe",
    "more.exe",
    "sort.exe",
    "schtasks.exe",
    "attrib.exe",
    "icacls.exe",
    "fltmc.exe",
    "net.exe",
    "bcdedit.exe",
    "dism.exe",
    "sfc.exe",
    "ipconfig.exe",
    "nslookup.exe",
    "route.exe",
    "arp.exe",
    "exit.exe",
    "pause.exe",
    "setx.exe",
    "systeminfo.exe",
    "tasklist.exe",
}

EXE_TOKEN_RE = re.compile(r"([A-Za-z0-9_.\-]+\.exe)\b", re.IGNORECASE)


@dataclass
class ScanResult:
    folder: str
    executables: list[str] = field(default_factory=list)
    scripts: list[str] = field(default_factory=list)
    suggested_entry: str = ""
    suggested_stop_script: str = ""
    suggested_process_names: list[str] = field(default_factory=list)
    suggested_category: str = "other"
    suggested_name: str = ""

    @property
    def all_candidates(self) -> list[str]:
        return self.scripts + self.executables


def is_excluded_name(filename: str) -> bool:
    stem = Path(filename).stem
    return any(p.search(stem) for p in EXCLUDE_NAME_PATTERNS)


def read_text_best_effort(path: str | Path) -> str:
    data = Path(path).read_bytes()
    for enc in ("utf-8", "cp866", "cp1251"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def detect_process_names_from_bat(bat_path: str | Path) -> list[str]:
    path = Path(bat_path)
    if not path.exists() or path.suffix.lower() not in (".bat", ".cmd"):
        return []
    try:
        text = read_text_best_effort(path)
    except OSError:
        return []

    found: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("::") or line.lower().startswith("rem "):
            continue
        for match in EXE_TOKEN_RE.findall(line):
            exe_name = os.path.basename(match.strip('"\''))
            low = exe_name.lower()
            if low in SYSTEM_EXES or low in seen:
                continue
            seen.add(low)
            found.append(exe_name)
    return found


def parse_url_shortcut(url_path: str | Path) -> dict[str, str]:
    """Parse a Windows .url InternetShortcut file into lowercase key/value pairs."""
    path = Path(url_path)
    if not path.exists() or path.suffix.lower() != ".url":
        return {}
    try:
        text = read_text_best_effort(path)
    except OSError:
        return {}
    data: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("[", ";", "#")) or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip().lower()
        if key and key not in data:
            data[key] = v.strip()
    return data


def parse_lnk_shortcut(lnk_path: str | Path) -> dict[str, str]:
    """Parse a Windows .lnk (MS-SHLLINK) binary shortcut into metadata fields."""
    path = Path(lnk_path)
    if not path.exists() or path.suffix.lower() != ".lnk":
        return {}
    try:
        data = path.read_bytes()
    except OSError:
        return {}
    if len(data) < 76 or struct.unpack("<I", data[:4])[0] != 0x4C:
        return {}
    flags = struct.unpack("<I", data[20:24])[0]
    pos = 76
    if flags & 0x01:  # HasLinkTargetIDList
        if pos + 2 > len(data):
            return {}
        id_size = struct.unpack("<H", data[pos : pos + 2])[0]
        pos += 2 + id_size
    if flags & 0x02:  # HasLinkInfo
        if pos + 4 > len(data):
            return {}
        li_size = struct.unpack("<I", data[pos : pos + 4])[0]
        pos += li_size

    is_unicode = bool(flags & 0x80)

    def _read_str() -> str:
        nonlocal pos
        if pos + 2 > len(data):
            return ""
        cnt = struct.unpack("<H", data[pos : pos + 2])[0]
        pos += 2
        nbytes = cnt * 2 if is_unicode else cnt
        if pos + nbytes > len(data):
            return ""
        raw = data[pos : pos + nbytes]
        pos += nbytes
        return raw.decode("utf-16le" if is_unicode else "cp1251", errors="replace").strip()

    out: dict[str, str] = {}
    for bit, key in (
        (0x04, "name"),
        (0x08, "rel_path"),
        (0x10, "working_dir"),
        (0x20, "arguments"),
        (0x40, "icon_location"),
    ):
        if flags & bit:
            val = _read_str()
            if val:
                out[key] = val
    return out


def suggest_category(name: str, entry_path: str = "", process_names: list[str] | None = None) -> str:
    blob = " ".join([name, entry_path, *(process_names or [])]).lower()
    if any(k in blob for k in ("zapret", "winws", "goodbye", "goodbyedpi", "byedpi", "dpi", "discord-youtube")):
        return "dpi"
    if any(k in blob for k in ("vpn", "wireguard", "amnezia", "sing-box", "xray", "v2ray", "nekoray", "clash", "proxy")):
        return "dpi"
    if any(k in blob for k in ("steam", "epic", "game", "launcher", "minecraft", "valorant", "dota", "cs2", "battle.net", "rust", "faceit", "uplay", "riot", "steam://")):
        return "games"
    if any(
        k in blob
        for k in (
            "discord",
            "telegram",
            "slack",
            "spotify",
            "chrome",
            "firefox",
            "obs",
            "vscode",
            "code.exe",
            "antigravity",
            "cursor",
            "windsurf",
            "pycharm",
            "idea",
            "notepad++",
            "sublime",
            "whatsapp",
            "zoom",
            "teams",
            "yandex",
            "browser",
            "edge",
            "opera",
        )
    ):
        return "apps"
    return "other"


def scan_folder(folder_path: str, max_depth: int = 2) -> ScanResult:
    root = Path(folder_path).resolve()
    result = ScanResult(folder=str(root), suggested_name=root.name)
    if not root.exists() or not root.is_dir():
        return result

    scripts: list[str] = []
    executables: list[str] = []

    for dirpath, dirnames, filenames in os.walk(root):
        rel = Path(dirpath).relative_to(root)
        depth = 0 if str(rel) == "." else len(rel.parts)
        if depth >= max_depth:
            dirnames[:] = []
        # Skip hidden or obvious cache dirs
        dirnames[:] = [
            d for d in sorted(dirnames)
            if not d.startswith(".") and d.lower() not in ("__pycache__", "node_modules", "logs", "cache")
        ]

        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            ext = fpath.suffix.lower()
            if ext not in VALID_EXTENSIONS:
                continue
            if is_excluded_name(fname):
                continue
            if ext in (".bat", ".cmd"):
                scripts.append(str(fpath))
            else:
                executables.append(str(fpath))

    result.scripts = scripts
    result.executables = executables

    # Suggest stop script if present
    for s in scripts:
        low = Path(s).name.lower()
        if any(k in low for k in ("stop", "remove", "service_remove", "kill")):
            result.suggested_stop_script = s
            break

    # Suggest primary entry: prefer general*.bat or non-stop .bat, then first .exe
    preferred_script = ""
    for s in scripts:
        low = Path(s).name.lower()
        if "general" in low and "alt" not in low:
            preferred_script = s
            break
    if not preferred_script:
        for s in scripts:
            low = Path(s).name.lower()
            if not any(k in low for k in ("stop", "remove", "service_", "check", "diag", "test")):
                preferred_script = s
                break
    if not preferred_script and scripts:
        preferred_script = scripts[0]

    result.suggested_entry = preferred_script or (executables[0] if executables else "")

    # Auto-detect process names
    proc_names: list[str] = []
    if result.suggested_entry:
        ext = Path(result.suggested_entry).suffix.lower()
        if ext in (".bat", ".cmd"):
            proc_names = detect_process_names_from_bat(result.suggested_entry)
        elif ext == ".exe":
            proc_names = [Path(result.suggested_entry).name]
    if not proc_names:
        for s in scripts[:5]:
            proc_names = detect_process_names_from_bat(s)
            if proc_names:
                break
    if not proc_names and executables:
        proc_names = [Path(executables[0]).name]

    result.suggested_process_names = proc_names
    cat_hint = result.suggested_entry
    if cat_hint and Path(cat_hint).suffix.lower() == ".url":
        url_val = parse_url_shortcut(cat_hint).get("url", "")
        if url_val:
            cat_hint = f"{cat_hint} {url_val}"
    result.suggested_category = suggest_category(root.name, cat_hint, proc_names)
    return result


NOISE_SHORTCUT_PATTERNS = [
    re.compile(r"\breadme\b", re.IGNORECASE),
    re.compile(r"\bmanual\b", re.IGNORECASE),
    re.compile(r"\bhelp\b", re.IGNORECASE),
    re.compile(r"\bwebsite\b", re.IGNORECASE),
    re.compile(r"\bdocumentation\b", re.IGNORECASE),
    re.compile(r"\blicense\b", re.IGNORECASE),
]


@dataclass
class DiscoveredApp:
    name: str
    shortcut_path: str
    source: str


def _is_noise_shortcut(filename: str) -> bool:
    stem = Path(filename).stem
    return any(p.search(stem) for p in NOISE_SHORTCUT_PATTERNS)


def discover_installed_shortcuts(
    extra_roots: list[tuple[Path, str, bool]] | None = None,
) -> list[DiscoveredApp]:
    """Discover .lnk and .url shortcuts from Desktop (user + public) and Start Menu."""
    if extra_roots is not None:
        roots = extra_roots
    else:
        appdata = os.environ.get("APPDATA", "")
        programdata = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        public = os.environ.get("PUBLIC", r"C:\Users\Public")
        roots = [
            (Path.home() / "Desktop", "Рабочий стол", False),
            (Path(public) / "Desktop", "Рабочий стол", False),
        ]
        if appdata:
            roots.append((Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs", "Меню Пуск", True))
        if programdata:
            roots.append((Path(programdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs", "Меню Пуск", True))

    found: list[DiscoveredApp] = []
    seen_names: set[str] = set()
    max_depth = 3

    for root_path, source_label, recursive in roots:
        if not root_path.exists() or not root_path.is_dir():
            continue
        if recursive:
            for dirpath, dirnames, filenames in os.walk(root_path):
                rel = Path(dirpath).relative_to(root_path)
                depth = 0 if str(rel) == "." else len(rel.parts)
                if depth >= max_depth:
                    dirnames[:] = []
                dirnames[:] = [d for d in sorted(dirnames) if not d.startswith(".")]
                for fname in sorted(filenames):
                    fpath = Path(dirpath) / fname
                    if fpath.suffix.lower() not in (".lnk", ".url"):
                        continue
                    if is_excluded_name(fname) or _is_noise_shortcut(fname):
                        continue
                    name = fpath.stem.strip()
                    key = name.lower()
                    if not name or key in seen_names:
                        continue
                    seen_names.add(key)
                    found.append(DiscoveredApp(name=name, shortcut_path=str(fpath), source=source_label))
        else:
            try:
                entries = sorted(os.listdir(root_path))
            except OSError:
                continue
            for fname in entries:
                fpath = root_path / fname
                if not fpath.is_file():
                    continue
                if fpath.suffix.lower() not in (".lnk", ".url"):
                    continue
                if is_excluded_name(fname) or _is_noise_shortcut(fname):
                    continue
                name = fpath.stem.strip()
                key = name.lower()
                if not name or key in seen_names:
                    continue
                seen_names.add(key)
                found.append(DiscoveredApp(name=name, shortcut_path=str(fpath), source=source_label))

    found.sort(key=lambda a: a.name.lower())
    return found
