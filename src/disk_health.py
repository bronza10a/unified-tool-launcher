"""Disk Health backend: SMART via WMI/PowerShell (Get-PhysicalDisk / MSStorageDriver)."""

from __future__ import annotations

import json
from dataclasses import dataclass

from src.task_runner import run_powershell_json
from src.win_utils import is_windows, run_elevated_powershell


@dataclass
class PhysicalDiskHealth:
    model: str
    media_type: str
    bus_type: str
    size_gb: float
    health_status: str
    operational_status: str
    temperature_c: int | None = None
    wear_percent: int | None = None
    predict_failure: bool | None = None
    note: str = ""


_SMART_PS_SCRIPT = (
    "$disks = @(Get-PhysicalDisk | Select-Object DeviceId,FriendlyName,MediaType,BusType,Size,HealthStatus,OperationalStatus); "
    "$wmiFail = @(); "
    "try { $wmiFail = @(Get-CimInstance -Namespace root\\wmi -ClassName MSStorageDriver_FailurePredictStatus -ErrorAction SilentlyContinue | Select-Object InstanceName,PredictFailure) } catch {}; "
    "$out = @(); "
    "$i = 0; "
    "foreach ($d in $disks) { "
    "  $rel = $null; "
    "  try { $rel = Get-StorageReliabilityCounter -PhysicalDisk (Get-PhysicalDisk -DeviceId $d.DeviceId) -ErrorAction SilentlyContinue } catch {}; "
    "  $pf = $null; "
    "  if ($i -lt $wmiFail.Count) { $pf = [bool]$wmiFail[$i].PredictFailure }; "
    "  $out += [PSCustomObject]@{ "
    "    Model = [string]$d.FriendlyName; "
    "    MediaType = [string]$d.MediaType; "
    "    BusType = [string]$d.BusType; "
    "    Size = [double]$d.Size; "
    "    HealthStatus = [string]$d.HealthStatus; "
    "    OperationalStatus = [string]$d.OperationalStatus; "
    "    Temp = if ($rel -and $rel.Temperature) { [int]$rel.Temperature } else { $null }; "
    "    Wear = if ($rel -and $rel.Wear -ne $null) { [int]$rel.Wear } else { $null }; "
    "    PredictFailure = $pf "
    "  }; "
    "  $i++ "
    "}; "
    "$out | ConvertTo-Json -Compress"
)


def _parse_smart_payload(data: object) -> list[PhysicalDiskHealth]:
    if not data:
        return []
    items = data if isinstance(data, list) else [data]
    results: list[PhysicalDiskHealth] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        size_b = float(it.get("Size") or 0.0)
        temp_val = it.get("Temp")
        wear_val = it.get("Wear")
        pf_val = it.get("PredictFailure")
        results.append(
            PhysicalDiskHealth(
                model=str(it.get("Model") or "Диск").strip(),
                media_type=str(it.get("MediaType") or "—"),
                bus_type=str(it.get("BusType") or "—"),
                size_gb=round(size_b / (1024**3), 1),
                health_status=str(it.get("HealthStatus") or "Unknown"),
                operational_status=str(it.get("OperationalStatus") or "—"),
                temperature_c=int(temp_val) if isinstance(temp_val, (int, float)) else None,
                wear_percent=int(wear_val) if isinstance(wear_val, (int, float)) else None,
                predict_failure=bool(pf_val) if isinstance(pf_val, bool) else None,
            )
        )
    return results


def query_physical_disks_health() -> list[PhysicalDiskHealth]:
    if not is_windows():
        return []
    data = run_powershell_json(_SMART_PS_SCRIPT, timeout=18.0)
    return _parse_smart_payload(data)


def query_physical_disks_health_elevated() -> tuple[bool, list[PhysicalDiskHealth], str]:
    """Run SMART probe with UAC elevation to retrieve temperature, wear, and PredictFailure."""
    if not is_windows():
        return False, [], "SMART поддерживается только в Windows."
    ok, output = run_elevated_powershell(_SMART_PS_SCRIPT, timeout=30.0)
    if not ok:
        return False, [], output or "Запрос расширенного SMART отменён или завершился с ошибкой."
    raw = (output or "").strip()
    if not raw:
        return False, [], "Пустой ответ от PowerShell."
    # Find JSON array/object in case PowerShell emitted extra notice lines
    start_idx = min(
        (idx for idx in (raw.find("["), raw.find("{")) if idx >= 0),
        default=-1,
    )
    if start_idx >= 0:
        raw = raw[start_idx:]
    try:
        data = json.loads(raw)
    except Exception as exc:
        return False, [], f"Ошибка разбора SMART-ответа: {exc}"
    return True, _parse_smart_payload(data), ""
