# -*- mode: python ; coding: utf-8 -*-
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
