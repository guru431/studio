"""Снимок компьютера по запросу владельца; сведения и ошибки не пишутся в журнал."""

import ctypes
import getpass
import http.client
import ipaddress
import json
import platform
import socket
import subprocess
import time
import urllib.request
from ctypes import wintypes

from . import host, limits
from .native import core


def memory_status() -> dict | None:
    """Оперативная память без CIM, сети и дочерних процессов; подходит для окна моста."""
    if host.MACOS:
        from .macos_info import memory_status as mac_memory
        return mac_memory()
    if host.LINUX:
        from .linux_info import memory_status as linux_memory
        return linux_memory()
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD),
                    ("total", ctypes.c_ulonglong), ("available", ctypes.c_ulonglong),
                    ("page_total", ctypes.c_ulonglong), ("page_available", ctypes.c_ulonglong),
                    ("virtual_total", ctypes.c_ulonglong), ("virtual_available", ctypes.c_ulonglong),
                    ("extended_available", ctypes.c_ulonglong)]

    data = MemoryStatus(length=ctypes.sizeof(MemoryStatus))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(data)) or not data.total:
        return None
    return {"total": data.total, "available": data.available}


# Только локальные диски: недоступная сетевая шара не должна задерживать снимок.
SYSTEM_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$system = Get-CimInstance Win32_OperatingSystem
$disks = @(Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=2 OR DriveType=3' | ForEach-Object {
    @{path=$_.DeviceID+'\'; total=$_.Size; free=$_.FreeSpace}
})
$ips = @(Get-NetIPAddress | Where-Object { $_.AddressState -eq 'Preferred' } | ForEach-Object { $_.IPAddress })
@{os=$system.Caption; version=$system.Version; memory_total=$system.TotalVisibleMemorySize;
  memory_free=$system.FreePhysicalMemory; disks=$disks; internal_ips=$ips} | ConvertTo-Json -Depth 4 -Compress
"""


def _system_data() -> dict:
    if host.MACOS:
        from .macos_info import system_data
        return system_data()
    if host.LINUX:
        from .linux_info import system_data
        return system_data()
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SYSTEM_SCRIPT],
                                capture_output=True, stdin=subprocess.DEVNULL, timeout=10,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        data = json.loads(result.stdout.decode("utf-8-sig")) if result.returncode == 0 else None
        return data if isinstance(data, dict) else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def _external_ip() -> str | None:
    """Публичный адрес выхода этой машины; запрос не содержит сведений компьютера или ключей."""
    try:
        # Фиксированный HTTPS-адрес; перенаправления не нужны.
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        with urllib.request.build_opener(NoRedirect).open(f"https://{limits.HOSTS['ipify']}", timeout=3) as response:
            address = ipaddress.ip_address(response.read(128).decode("ascii").strip())
        return str(address) if address.is_global else None
    except (OSError, ValueError, http.client.HTTPException):
        return None


def read(roots: list[str], *, now=time.time) -> dict:
    """Вызывать в потоке: CIM и внешний адрес имеют отдельные сроки ожидания."""
    snapshot = core.machine_snapshot(_system_data(), ipaddress.ip_address)
    try:
        username = getpass.getuser()
    except (OSError, KeyError):
        username = None
    return {"hostname": socket.gethostname(), "username": username, "os": snapshot["os"] or platform.platform(),
            "internal_ips": snapshot["internal_ips"], "external_ip": _external_ip(),
            "memory": snapshot["memory"], "disks": snapshot["disks"],
            "projects_roots": list(roots), "checked_at": now()}
