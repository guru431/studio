"""Чтение локальной памяти, дисков и адресов Linux для карточки компьютера."""
import platform
import shutil
import subprocess
from pathlib import Path

from .native import core


def memory_status():
    try:
        return core.linux_memory(Path("/proc/meminfo").read_text("ascii"))
    except (OSError, ValueError):
        return None


def local_disks():
    try:
        table = Path("/proc/self/mountinfo").read_text(errors="surrogateescape")
        paths = core.linux_mounts(table.encode("utf-8", "surrogateescape"))
    except OSError:
        paths = ["/"]
    disks = []
    for path in paths:
        try:
            usage = shutil.disk_usage(path)
            disks.append({"path": path, "total": usage.total, "free": usage.free})
        except OSError:
            pass
    return disks


def system_data():
    try:
        distro = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
    except OSError:
        distro = "Linux"
    try:
        result = subprocess.run(["hostname", "-I"], capture_output=True, stdin=subprocess.DEVNULL,
                                check=True, timeout=4)
        ips = result.stdout.decode("ascii").split()
    except (OSError, ValueError, subprocess.SubprocessError):
        ips = []
    memory = memory_status()
    return {"os": distro, "version": platform.release(), "internal_ips": ips,
            "memory_total": memory["total"] // 1024 if memory else None,
            "memory_free": memory["available"] // 1024 if memory else None, "disks": local_disks()}
