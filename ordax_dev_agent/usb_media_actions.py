"""Read-only Windows USB media inventory; no OS checkout or Creator dependency.

This adapter observes Windows disk metadata only. It never mounts, formats,
writes, repairs, updates, or selects a target for a write operation.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any

from .models import ActionResult

USB_SCHEMA = "ordax.usb-media-inventory/2"
_SERIAL = re.compile(r"[A-Za-z0-9 _.-]{4,64}\\Z")

# Fixed PowerShell source. Only validated scalar selectors are substituted.
# Get-Disk / CIM / partition / volume calls are read-only.
_POWERSHELL = r"""
$ErrorActionPreference = 'Stop'
$mode = '__MODE__'
$wantedNumber = __DISK_NUMBER__
$wantedSerial = '__SERIAL__'
$diskRecords = @()
foreach ($disk in @(Get-Disk | Where-Object { $_.BusType -eq 'USB' })) {
    $wmi = Get-CimInstance Win32_DiskDrive -Filter "Index = $($disk.Number)" |
        Select-Object -First 1
    if ($null -eq $wmi) { continue }
    $serial = ([string]$wmi.SerialNumber).Trim()
    $parts = @(Get-Partition -DiskNumber $disk.Number -ErrorAction SilentlyContinue)
    $record = @{
        disk_number = [int]$disk.Number
        usb_serial = $serial
        bus_type = [string]$disk.BusType
        operational_status = @($disk.OperationalStatus | ForEach-Object { [string]$_ })
        size_bytes = [int64]$disk.Size
        partition_count = [int]$parts.Count
        profile = 'usb-readonly'
        physical_write = $false
    }
    if ($mode -eq 'inspect' -and [int]$disk.Number -eq $wantedNumber -and
        [string]::Equals($serial, $wantedSerial, [StringComparison]::OrdinalIgnoreCase)) {
        $partitionInfo = @()
        foreach ($part in $parts) {
            $vol = Get-Volume -Partition $part -ErrorAction SilentlyContinue |
                Select-Object -First 1
            $partitionInfo += @{
                partition_number = [int]$part.PartitionNumber
                size_bytes = [int64]$part.Size
                partition_type = [string]$part.Type
                filesystem = if ($null -ne $vol) { [string]$vol.FileSystem } else { '' }
                volume_label = if ($null -ne $vol) { [string]$vol.FileSystemLabel } else { '' }
            }
        }
        $record.partitions = $partitionInfo
        $record.physical_write_authorized = $false
        $record.identity_verified = $true
        $result = @{ '$schema' = 'ordax.usb-media-inventory/2'; physical_write = $false; found = $true; device = $record }
        $result | ConvertTo-Json -Compress -Depth 8
        exit 0
    }
    $diskRecords += $record
}
if ($mode -eq 'inspect') {
    $result = @{ '$schema' = 'ordax.usb-media-inventory/2'; physical_write = $false; found = $false; disk_number = $wantedNumber; usb_serial = $wantedSerial }
} else {
    $result = @{ '$schema' = 'ordax.usb-media-inventory/2'; physical_write = $false; device_count = [int]$diskRecords.Count; devices = $diskRecords }
}
$result | ConvertTo-Json -Compress -Depth 8
"""

class USBMediaActions:
    """Typed, read-only USB inventory exposed through the product gateway."""

    config: Any

    def _powershell_executable(self) -> str:
        system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
        if not system_root:
            raise ValueError("Windows system directory is unavailable")
        executable = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if not executable.is_file():
            raise ValueError("Windows PowerShell executable is unavailable")
        return str(executable)

    def _usb_os_read(self, mode: str, disk_number: int = -1, serial: str = "") -> ActionResult:
        if os.name != "nt":
            return ActionResult(False, "USB inventory is available only on Windows", {
                "physical_write": False, "error_code": "unsupported_host",
            })
        if mode not in {"list", "inspect"}:
            return ActionResult(False, "USB inventory mode is invalid", {
                "physical_write": False, "error_code": "invalid_mode",
            })
        if mode == "inspect" and (
            type(disk_number) is not int or not 0 <= disk_number <= 999
            or not isinstance(serial, str) or _SERIAL.fullmatch(serial) is None
        ):
            return ActionResult(False, "USB target identity is invalid", {
                "physical_write": False, "error_code": "invalid_target",
            })
        # Serial is restricted above to a conservative character set before
        # interpolation into the fixed, non-user-editable PowerShell source.
        script = (_POWERSHELL.replace("__MODE__", mode)
                  .replace("__DISK_NUMBER__", str(disk_number))
                  .replace("__SERIAL__", serial.replace("'", "''")))
        try:
            response = subprocess.run(
                [self._powershell_executable(), "-NoLogo", "-NoProfile",
                 "-NonInteractive", "-Command", script],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=30, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if response.returncode or len(response.stdout) > 64 * 1024:
                return ActionResult(False, "read-only Windows USB query failed", {
                    "physical_write": False, "error_code": "usb_query_failed",
                })
            data = json.loads(response.stdout.decode("utf-8-sig"))
            if (not isinstance(data, dict)
                    or data.get("$schema") != USB_SCHEMA
                    or data.get("physical_write") is not False):
                return ActionResult(False, "Windows USB receipt failed validation", {
                    "physical_write": False, "error_code": "invalid_usb_receipt",
                })
            return ActionResult(True, "USB media metadata read without writes", data)
        except (OSError, subprocess.TimeoutExpired, UnicodeError, json.JSONDecodeError):
            return ActionResult(False, "read-only Windows USB query unavailable", {
                "physical_write": False, "error_code": "usb_query_unavailable",
            })

    def usb_list(self, payload: dict[str, Any]) -> ActionResult:
        if payload:
            return ActionResult(False, "usb.list does not accept target overrides", {
                "physical_write": False, "error_code": "invalid_payload",
            })
        receipt = self._usb_os_read("list")
        if receipt.ok:
            devices = receipt.data.get("devices")
            if (not isinstance(devices, list)
                    or receipt.data.get("device_count") != len(devices)
                    or any(type(entry) is not dict
                           or entry.get("physical_write") is not False
                           or entry.get("profile") != "usb-readonly"
                           or entry.get("bus_type") != "USB"
                           for entry in devices)):
                return ActionResult(False, "Windows USB inventory is inconsistent", {
                    "physical_write": False, "error_code": "inconsistent_usb_inventory",
                })
        return receipt

    def usb_inspect(self, payload: dict[str, Any]) -> ActionResult:
        if not isinstance(payload, dict) or set(payload) != {"disk_number", "serial"}:
            return ActionResult(False, "usb.inspect requires disk_number and serial", {
                "physical_write": False, "error_code": "invalid_payload",
            })
        number, serial = payload["disk_number"], payload["serial"]
        if type(number) is not int or not 0 <= number <= 999:
            return ActionResult(False, "USB physical disk number is invalid", {
                "physical_write": False, "error_code": "invalid_target",
            })
        if type(serial) is not str or _SERIAL.fullmatch(serial) is None:
            return ActionResult(False, "USB serial is invalid", {
                "physical_write": False, "error_code": "invalid_target",
            })
        receipt = self._usb_os_read("inspect", number, serial)
        if receipt.ok:
            device = receipt.data.get("device")
            if (receipt.data.get("found") is not True
                    or not isinstance(device, dict)
                    or device.get("disk_number") != number
                    or str(device.get("usb_serial", "")).strip().casefold() != serial.strip().casefold()
                    or device.get("bus_type") != "USB"
                    or device.get("physical_write") is not False
                    or device.get("physical_write_authorized") is not False
                    or device.get("identity_verified") is not True
                    or not isinstance(device.get("partitions"), list)):
                return ActionResult(False, "Windows USB target identity did not match", {
                    "physical_write": False, "error_code": "usb_identity_mismatch",
                })
        return receipt
