"""Build script: generates assets/app.ico and builds lean single-file UnifiedToolLauncher.exe (asInvoker)."""

from __future__ import annotations

import argparse
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from src.version import APP_VERSION

ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"
ICON_PATH = ASSETS / "app.ico"
MANIFEST_PATH = ROOT / "uac_manifest.xml"
VERSION_FILE = ROOT / "version_info.txt"
SPEC_PATH = ROOT / "UnifiedToolLauncher.spec"
ISS_PATH = ROOT / "installer" / "UnifiedToolLauncher.iss"


def _ico_is_bmp(path: Path) -> bool:
    try:
        data = path.read_bytes()
        if len(data) < 22:
            return False
        reserved, typ, count = struct.unpack("<HHH", data[:6])
        if reserved != 0 or typ != 1 or count == 0:
            return False
        for i in range(count):
            off = 6 + i * 16
            if off + 16 > len(data):
                return False
            _, _, _, _, _, _, _, img_off = struct.unpack("<BBBBHHII", data[off : off + 16])
            if img_off + 4 > len(data) or data[img_off : img_off + 4] == b"\x89PNG":
                return False
        return True
    except OSError:
        return False


def generate_icon(out_path: Path = ICON_PATH) -> Path:
    ASSETS.mkdir(parents=True, exist_ok=True)
    if out_path.exists() and out_path.stat().st_size > 0 and _ico_is_bmp(out_path):
        return out_path
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle((12, 12, 244, 244), radius=56, fill=(29, 32, 48, 255), outline=(108, 140, 255, 255), width=8)
    draw.rounded_rectangle((56, 56, 118, 118), radius=18, fill=(108, 140, 255, 255))
    draw.rounded_rectangle((138, 56, 200, 118), radius=18, fill=(52, 211, 153, 255))
    draw.rounded_rectangle((56, 138, 118, 200), radius=18, fill=(230, 233, 240, 230))
    draw.rounded_rectangle((138, 138, 200, 200), radius=18, fill=(108, 140, 255, 190))

    fd, tmp_name = tempfile.mkstemp(prefix=".app_icon_", suffix=".ico", dir=str(out_path.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        img.save(
            tmp_path,
            format="ICO",
            bitmap_format="bmp",
            sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
        )
        os.replace(tmp_path, out_path)
    except OSError as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        if out_path.exists() and out_path.stat().st_size > 0:
            print(f"WARN: could not overwrite {out_path} ({exc}); reusing existing icon.")
            return out_path
        raise
    return out_path


def write_spec() -> Path:
    spec_text = r'''# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = collect_submodules('src')

excludes = [
    'tkinter', 'unittest', 'pydoc', 'doctest', 'sqlite3',
    'xmlrpc', 'ftplib', 'imaplib', 'smtplib', 'telnetlib',
    'venv', 'ensurepip', 'lib2to3', 'PIL',
    'PyQt6.QtNetwork', 'PyQt6.QtSvg', 'PyQt6.QtPdf', 'PyQt6.QtOpenGL',
    'PyQt6.QtOpenGLWidgets', 'PyQt6.QtQml', 'PyQt6.QtQuick', 'PyQt6.QtMultimedia',
]

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('assets', 'assets')],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

# Strip unused giant Qt DLLs, image plugins, and translations to dramatically speed up onefile extraction & AV scan
_DROP_BINARY_SUBSTRINGS = (
    'opengl32sw.dll',
    'd3dcompiler_47.dll',
    'qt6network.dll',
    'qt6svg.dll',
    'qt6pdf.dll',
    'qt6opengl.dll',
    'qtnetwork.pyd',
    'qtsvg.pyd',
    'qtpdf.pyd',
    'libcrypto-3-x64.dll',
    'libssl-3-x64.dll',
    'qtiff.dll',
    'qsvg.dll',
    'qsvgicon.dll',
    'qpdf.dll',
    'qwebp.dll',
    'qgif.dll',
    'qicns.dll',
    'qtga.dll',
    'qwbmp.dll',
)

a.binaries = [
    entry for entry in a.binaries
    if not any(bad in entry[0].lower() for bad in _DROP_BINARY_SUBSTRINGS)
]

a.datas = [
    entry for entry in a.datas
    if 'pyqt6\\qt6\\translations\\' not in entry[0].lower()
    and 'pyqt6/qt6/translations/' not in entry[0].lower()
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='UnifiedToolLauncher',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/app.ico',
    manifest='uac_manifest.xml',
    version='version_info.txt',
)
'''
    SPEC_PATH.write_text(spec_text, encoding="utf-8")
    return SPEC_PATH


def find_iscc() -> Path | None:
    """Locate Inno Setup compiler (ISCC.exe) on PATH or standard install locations."""
    on_path = shutil.which("ISCC.exe") or shutil.which("ISCC")
    if on_path:
        return Path(on_path)
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def build_installer(version: str = APP_VERSION) -> int:
    exe = ROOT / "dist" / "UnifiedToolLauncher.exe"
    if not exe.is_file():
        print(f"ERROR: {exe} not found. Build the executable first.", file=sys.stderr)
        return 1
    if not ISS_PATH.is_file():
        print(f"ERROR: Installer script not found: {ISS_PATH}", file=sys.stderr)
        return 1
    iscc = find_iscc()
    if iscc is None:
        print("WARN: ISCC.exe (Inno Setup 6) not found. Skipping Setup.exe build.")
        return 2
    cmd = [
        str(iscc),
        f"/DMyAppVersion={version}",
        f"/DMySourceExe={exe}",
        f"/DMyOutputDir={ROOT / 'dist'}",
        f"/DMyIconFile={ICON_PATH}",
        str(ISS_PATH),
    ]
    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd, cwd=str(ROOT))
    if res.returncode == 0:
        setup_exe = ROOT / "dist" / "UnifiedToolLauncher_Setup.exe"
        if setup_exe.exists():
            print(f"OK: {setup_exe} ({setup_exe.stat().st_size / (1024 * 1024):.1f} MB)")
    return res.returncode


def build_exe() -> int:
    generate_icon()
    spec = write_spec()
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        str(spec),
    ]
    print("Running:", " ".join(cmd))
    res = subprocess.run(cmd, cwd=str(ROOT))
    if res.returncode == 0:
        exe = ROOT / "dist" / "UnifiedToolLauncher.exe"
        if exe.exists():
            print(f"OK: {exe} ({exe.stat().st_size / (1024 * 1024):.1f} MB)")
    return res.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build UnifiedToolLauncher.exe and optionally Setup.exe.")
    parser.add_argument("--installer", action="store_true", help="Require Inno Setup build (fail if ISCC missing).")
    parser.add_argument("--no-installer", action="store_true", help="Skip building UnifiedToolLauncher_Setup.exe.")
    parser.add_argument(
        "--installer-only",
        action="store_true",
        help="Build only UnifiedToolLauncher_Setup.exe from existing dist/UnifiedToolLauncher.exe.",
    )
    args = parser.parse_args(argv)

    if args.installer_only:
        rc = build_installer()
        return 0 if rc == 0 else rc

    rc = build_exe()
    if rc != 0:
        return rc

    if args.no_installer:
        return 0

    iscc = find_iscc()
    if iscc is None:
        if args.installer:
            print("ERROR: --installer was requested, but ISCC.exe (Inno Setup 6) is not installed.", file=sys.stderr)
            return 1
        print("INFO: ISCC.exe not found; skipping UnifiedToolLauncher_Setup.exe build.")
        return 0
    return build_installer()


if __name__ == "__main__":
    raise SystemExit(main())
