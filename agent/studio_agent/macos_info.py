"""Локальные сведения macOS без вывода путей и персональных данных в журнал."""
import platform
import shutil
import subprocess

from .native import core


def _read(*args):
    return subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=5, check=True).stdout.decode('utf-8', 'replace')


def memory_status():
    try:
        total = int(_read('/usr/sbin/sysctl', '-n', 'hw.memsize'))
        vm = _read('/usr/bin/vm_stat')
        return core.mac_memory(total, vm)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, OverflowError):
        return None


def local_disks():
    """df исключает сетевые ФС; системные APFS-тома не дублируют пользовательские диски."""
    try:
        disks = core.mac_volumes(_read('/bin/df', '-k', '-l', '-P'))
    except (OSError, subprocess.SubprocessError):
        disks = []
    if not disks or disks[0]['path'] != '/':
        disk = shutil.disk_usage('/')
        disks.insert(0, {'path': '/', 'total': disk.total, 'free': disk.free})
    return disks


def system_data():
    memory = memory_status()
    try:
        ips = core.mac_addresses(_read('/sbin/ifconfig'))
    except (OSError, subprocess.SubprocessError):
        ips = []
    return {'os': 'macOS', 'version': platform.mac_ver()[0], 'internal_ips': ips,
            'memory_total': memory['total'] // 1024 if memory else None,
            'memory_free': memory['available'] // 1024 if memory else None,
            'disks': local_disks()}
