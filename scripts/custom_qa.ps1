param(
    [string]$ExePath = ".\dist\UnifiedToolLauncher.exe",
    [string]$WorkDir = ".\.qa_sandbox\Тест Папка",
    [string]$ReportDir = ".\.qa_sandbox\reports"
)

$ErrorActionPreference = "Continue"
$Failed = $false

# Clear inherited PyInstaller env vars (in case QA runs from a tool launched by UnifiedToolLauncher.exe)
Remove-Item Env:\_PYI_* -ErrorAction SilentlyContinue
Remove-Item Env:\_MEIPASS* -ErrorAction SilentlyContinue
if ($env:QT_PLUGIN_PATH -and $env:QT_PLUGIN_PATH -match '_MEI') {
    Remove-Item Env:\QT_PLUGIN_PATH -ErrorAction SilentlyContinue
}

$RepoRoot = $PSScriptRoot
if ((Split-Path $PSScriptRoot -Leaf) -eq "scripts") {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}
$Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    "CUSTOM_QA ERROR: Python venv not found at $Python"
    exit 1
}

"=== CUSTOM QA: UnifiedToolLauncher ==="
"RepoRoot=$RepoRoot"
"ExePath=$ExePath"
"WorkDir=$WorkDir"

# Snapshot real user config timestamps so we can assert they were not touched
$RealPaths = @(
    (Join-Path $env:APPDATA "UnifiedToolLauncher\settings.json"),
    (Join-Path $env:APPDATA "UnifiedToolLauncher\tools.json"),
    (Join-Path $env:APPDATA "UnifiedToolLauncher\profiles.json"),
    (Join-Path $env:LOCALAPPDATA "WiFiDoctor\history.json"),
    (Join-Path $env:LOCALAPPDATA "WiFiDoctor\settings.json")
)
$BeforeTimes = @{}
foreach ($p in $RealPaths) {
    if (Test-Path $p) {
        $BeforeTimes[$p] = (Get-Item $p).LastWriteTimeUtc.Ticks
    } else {
        $BeforeTimes[$p] = -1
    }
}

# 1. Run full unittest suite (test_core.py + test_qa_suite.py)
"--- [1/3] Running unittest suite ---"
Push-Location $RepoRoot
try {
    & $Python -m unittest discover -s tests -v 2>&1 | ForEach-Object { "$_" }
    if ($LASTEXITCODE -ne 0) {
        "UNITTEST_FAILED exit=$LASTEXITCODE"
        $Failed = $true
    } else {
        "UNITTEST_PASSED"
    }
} finally {
    Pop-Location
}

# 2. Isolated sandbox config corruption recovery check + portable mode check
"--- [2/3] Sandbox corrupted config & portable isolation check ---"
$SandboxData = Join-Path $WorkDir "data"
New-Item -ItemType Directory -Path $SandboxData -Force | Out-Null
$ThemesDir = Join-Path $SandboxData "themes"
New-Item -ItemType Directory -Path $ThemesDir -Force | Out-Null
Set-Content -Path (Join-Path $SandboxData "settings.json") -Value "{corrupt" -Encoding UTF8
Set-Content -Path (Join-Path $SandboxData "tools.json") -Value "" -Encoding UTF8
Set-Content -Path (Join-Path $SandboxData "profiles.json") -Value "not-a-list" -Encoding UTF8
Set-Content -Path (Join-Path $ThemesDir "broken.json") -Value "{broken" -Encoding UTF8

$PyCheck = @"
import os, sys
from pathlib import Path
sys.path.insert(0, r'$RepoRoot')
from src import paths
from src.storage import load_settings, load_tools, load_profiles, load_theme_files
from src.net_doctor import history_store
from src.disk_sweep.storage import DiskSweepStorage

d = Path(r'$SandboxData')
paths._CACHED_DATA_DIR = d
os.environ['UTL_DATA_DIR'] = str(d)
s = load_settings(d / 'settings.json')
assert s.categories, 'missing default categories'
assert load_tools(d / 'tools.json') == []
assert load_profiles(d / 'profiles.json') == []
assert isinstance(load_theme_files(d / 'themes'), list)
nd = Path(history_store.get_app_data_dir())
assert str(nd).startswith(str(d)), f'net_doctor escaped sandbox: {nd}'
ds = DiskSweepStorage(d / 'disk_sweep')
assert len(ds.load_rules()) > 0
print('SANDBOX_RECOVERY_OK')
"@
& $Python -c $PyCheck
if ($LASTEXITCODE -ne 0) {
    "SANDBOX_RECOVERY_FAILED exit=$LASTEXITCODE"
    $Failed = $true
}

# 3. Verify real user configs were not modified during QA
"--- [3/3] Checking real %APPDATA% / %LOCALAPPDATA% untouched ---"
foreach ($p in $RealPaths) {
    $After = if (Test-Path $p) { (Get-Item $p).LastWriteTimeUtc.Ticks } else { -1 }
    if ($After -ne $BeforeTimes[$p]) {
        "REAL_CONFIG_MODIFIED: $p"
        $Failed = $true
    }
}
if (-not $Failed) {
    "REAL_CONFIGS_UNTOUCHED"
}

if ($Failed) {
    "CUSTOM_QA_FAILED"
    exit 1
}
"CUSTOM_QA_PASSED"
exit 0
