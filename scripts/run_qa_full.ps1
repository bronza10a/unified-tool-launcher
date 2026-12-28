param(
    [string]$BuildCmd = ".\.venv\Scripts\python.exe build.py",
    [string]$ExePath = ".\dist\UnifiedToolLauncher.exe",
    [string]$SandboxDir = ".\.qa_sandbox",
    [int]$WaitSec = 12,
    [int]$RepeatMemCycles = 5,
    [string[]]$ChildProcessPatterns = @("winws*", "zapret*")
)

$ErrorActionPreference = "Continue"
$ReportDir = Join-Path $SandboxDir "reports"
New-Item -ItemType Directory -Path $ReportDir -Force | Out-Null

$GuiLog    = Join-Path $ReportDir "gui.log"
$NetLog    = Join-Path $ReportDir "net.log"
$MemLog    = Join-Path $ReportDir "mem.log"
$ProcLog   = Join-Path $ReportDir "procs_after.txt"
$BuildLog  = Join-Path $ReportDir "build.log"
$CustomLog = Join-Path $ReportDir "custom_qa.log"

$Failed = $false

function Save-Screenshot([string]$OutPath) {
    try {
        Add-Type -AssemblyName System.Windows.Forms, System.Drawing
        $Bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
        $Bmp = New-Object System.Drawing.Bitmap $Bounds.Width, $Bounds.Height
        $G = [System.Drawing.Graphics]::FromImage($Bmp)
        $G.CopyFromScreen($Bounds.Location, [System.Drawing.Point]::Empty, $Bounds.Size)
        $Bmp.Save($OutPath, [System.Drawing.Imaging.ImageFormat]::Png)
        $G.Dispose(); $Bmp.Dispose()
    } catch {
        "Screenshot failed: $_" | Out-File $GuiLog -Append
    }
}

# Remove stale failure screenshots before a new run
Remove-Item (Join-Path $ReportDir "fail_gui.png") -ErrorAction SilentlyContinue
Remove-Item (Join-Path $ReportDir "fail_hang.png") -ErrorAction SilentlyContinue

# 0. Сборка
if ($BuildCmd -ne "") {
    Invoke-Expression $BuildCmd 2>&1 | Tee-Object -FilePath $BuildLog
    if ($LASTEXITCODE -ne 0) { $Failed = $true }
}
if (-not (Test-Path $ExePath)) {
    "EXE missing: $ExePath" | Tee-Object -FilePath $GuiLog
    exit 1
}

# 1. Изолированный запуск (путь с пробелом и кириллицей) в portable-режиме
$WorkDir = Join-Path $SandboxDir "Тест Папка"
$PortableDataDir = Join-Path $WorkDir "data"
New-Item -ItemType Directory -Path $PortableDataDir -Force | Out-Null
$ResolvedExe = (Resolve-Path $ExePath).Path
$TestExe = Join-Path $WorkDir (Split-Path $ResolvedExe -Leaf)
$BaseName = [System.IO.Path]::GetFileNameWithoutExtension($TestExe)
Copy-Item $ResolvedExe $TestExe -Force

$Proc = $null
$GuiProc = $null
$HasWindow = $false
try {
    $Proc = Start-Process -FilePath $TestExe -WorkingDirectory $WorkDir -PassThru -ErrorAction Stop
    # For PyInstaller --onefile, the launcher spawns a child process with the actual GUI window.
    $Deadline = (Get-Date).AddSeconds($WaitSec)
    while ((Get-Date) -lt $Deadline) {
        Start-Sleep -Milliseconds 400
        $Proc.Refresh()
        $Candidates = @(Get-Process -Name $BaseName -ErrorAction SilentlyContinue)
        $Found = $Candidates | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
        if ($Found) {
            $GuiProc = $Found
            $HasWindow = $true
            break
        }
        if ($Proc.HasExited -and $Candidates.Count -eq 0) {
            break
        }
    }

    if (-not $GuiProc) {
        $GuiProc = $Proc
    }
    $GuiProc.Refresh()
    "BootPID=$($Proc.Id) GuiPID=$($GuiProc.Id) Exited=$($GuiProc.HasExited) MainWindowHandle=$($GuiProc.MainWindowHandle)" | Tee-Object -FilePath $GuiLog
    if (-not $HasWindow) {
        Save-Screenshot (Join-Path $ReportDir "fail_gui.png")
        $Failed = $true
    }
} catch {
    "START_FAILED: $_" | Tee-Object -FilePath $GuiLog
    Save-Screenshot (Join-Path $ReportDir "fail_gui.png")
    $Failed = $true
}

# 2. Снимок памяти и хендлов + проверка повторных циклов
if ($GuiProc -ne $null -and -not $GuiProc.HasExited) {
    $StartWs = [math]::Round($GuiProc.WorkingSet64 / 1MB, 2)
    $StartHandles = $GuiProc.HandleCount
    "START PID=$($GuiProc.Id) WS_MB=$StartWs Handles=$StartHandles" | Out-File $MemLog

    for ($i = 1; $i -le $RepeatMemCycles; $i++) {
        Start-Sleep -Milliseconds 500
        $GuiProc.Refresh()
        if ($GuiProc.HasExited) { break }
        "CYCLE_$i WS_MB=$([math]::Round($GuiProc.WorkingSet64 / 1MB, 2)) Handles=$($GuiProc.HandleCount)" | Out-File $MemLog -Append
    }

    $null = $GuiProc.CloseMainWindow()
    if (-not $GuiProc.WaitForExit(6000)) {
        Save-Screenshot (Join-Path $ReportDir "fail_hang.png")
        Stop-Process -Id $GuiProc.Id -Force -ErrorAction SilentlyContinue
        if ($Proc -ne $null -and $Proc.Id -ne $GuiProc.Id -and -not $Proc.HasExited) {
            Stop-Process -Id $Proc.Id -Force -ErrorAction SilentlyContinue
        }
        "CLOSE_TIMEOUT_FORCE_KILLED" | Out-File $GuiLog -Append
        $Failed = $true
    } elseif ($Proc -ne $null -and $Proc.Id -ne $GuiProc.Id -and -not $Proc.HasExited) {
        $null = $Proc.WaitForExit(4000)
    }
} else {
    "SKIPPED_NO_RUNNING_PROCESS" | Out-File $MemLog
}

# Small grace period for PyInstaller bootloader cleanup
Start-Sleep -Milliseconds 800

# 3. Проверка остаточных процессов (лаунчер + дочерние паттерны)
$Patterns = @("*$BaseName*") + $ChildProcessPatterns
$Leftovers = Get-Process | Where-Object {
    $pName = $_.ProcessName
    foreach ($pat in $Patterns) {
        if ($pat -and ($pName -like $pat)) { return $true }
    }
    return $false
}

if ($Leftovers) {
    $Leftovers | Select-Object Id, ProcessName, StartTime | Format-Table -AutoSize | Out-String | Out-File $ProcLog
    "LEFT_PROCESSES_DETECTED" | Out-File $GuiLog -Append
    $Failed = $true
} else {
    "NO_LEFT_PROCESSES" | Out-File $ProcLog
}

# 4. Базовый сетевой контур (DNS + loopback)
try {
    Resolve-DnsName "example.com" -ErrorAction Stop | Out-Null
    "DNS_OK" | Out-File $NetLog
} catch {
    "DNS_FAIL: $_" | Out-File $NetLog
    $Failed = $true
}

try {
    $Tcp = New-Object System.Net.Sockets.TcpClient
    $Async = $Tcp.BeginConnect("127.0.0.1", 80, $null, $null)
    $null = $Async.AsyncWaitHandle.WaitOne(500)
    $Tcp.Close()
    "LOOPBACK_CHECK_DONE" | Out-File $NetLog -Append
} catch {
    "LOOPBACK_ERR: $_" | Out-File $NetLog -Append
}

# 5. Хук для тестов, сгенерированных агентом под конкретный проект
$CustomScript = Join-Path $PSScriptRoot "custom_qa.ps1"
if (-not (Test-Path $CustomScript)) {
    $CustomScript = Join-Path $PSScriptRoot "scripts\custom_qa.ps1"
}
if (Test-Path $CustomScript) {
    & $CustomScript -ExePath $TestExe -WorkDir $WorkDir -ReportDir $ReportDir 2>&1 |
        Tee-Object -FilePath $CustomLog
    if ($LASTEXITCODE -ne 0) {
        "CUSTOM_QA_FAILED" | Out-File $GuiLog -Append
        $Failed = $true
    }
}

if ($Failed) { "QA_FULL_FAILED"; exit 1 } else { "QA_FULL_PASSED"; exit 0 }
