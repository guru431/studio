"""Linux file confinement for a media subprocess and its descendants."""
import ctypes
import errno
import os
import platform
import socket
import sys
from pathlib import Path

if __name__ == "__main__" and sys.flags.isolated:
    # -I omits the trusted application directory as well as the writable job directory.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import media_spool as spool
from studio_native import core

READ_FILE = 1 << 2
READ = (1 << 0) | READ_FILE | (1 << 3)  # execute, read file, read directory
WRITE = 1 << 1
IO = (1 << 15) - 1  # Landlock ABI 3, including truncate and reparent
WORK_FILES = IO & ~sum(1 << bit for bit in (6, 9, 10, 11, 12))  # no devices, sockets, FIFOs or symlinks


class PathRule(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("access", ctypes.c_uint64), ("parent", ctypes.c_int32)]


def libc():
    if platform.machine() not in {"x86_64", "aarch64"}:
        raise OSError("unsupported Linux architecture")
    return ctypes.CDLL(None, use_errno=True)


def checked(result):
    if result < 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))
    return result


def supported():
    try:
        return libc().syscall(444, 0, 0, 1) >= 3
    except OSError:
        return False


class ArgCompare(ctypes.Structure):
    _fields_ = [("arg", ctypes.c_uint), ("op", ctypes.c_int), ("value", ctypes.c_uint64), ("mask", ctypes.c_uint64)]


def restrict_sockets(office):
    """Локальный конвертер офиса использует Unix-сокет. У парсеров и FFmpeg сетевых клиентов нет."""
    seccomp = ctypes.CDLL("libseccomp.so.2")
    seccomp.seccomp_init.restype = ctypes.c_void_p
    ctx = ctypes.c_void_p(seccomp.seccomp_init(0x7fff0000))  # SCMP_ACT_ALLOW
    if not ctx:
        raise OSError("seccomp init")
    try:
        rule = ArgCompare(0, 1, socket.AF_UNIX, 0)  # SCMP_CMP_NE
        for name in (b"socket", b"socketpair"):
            nr = seccomp.seccomp_syscall_resolve_name(name)
            if nr < 0 or seccomp.seccomp_rule_add_array(ctx, 0x00050000 | errno.EACCES, nr,
                                                       int(office), ctypes.byref(rule) if office else None) < 0:
                raise OSError("seccomp rule")
        if seccomp.seccomp_load(ctx) < 0:
            raise OSError("seccomp load")
    finally:
        seccomp.seccomp_release(ctx)


def allowed_paths(work, *, media_tools=True, office=True, document_code=None):
    data = spool.work(work) if media_tools else None
    return core.media_sandbox_rules(work, data, office, document_code, sys.prefix, (READ_FILE, READ, WRITE, WORK_FILES))


def restrict(work, *, media_tools=True, office=True, document_code=None):
    library = libc()
    mask = ctypes.c_uint64(IO)
    rules = checked(library.syscall(444, ctypes.byref(mask), ctypes.sizeof(mask), 0))
    try:
        permissions = allowed_paths(work, media_tools=media_tools, office=office, document_code=document_code)
        for path, rights in permissions.items():
            if not path.exists():
                continue
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                checked(library.syscall(445, rules, 1, ctypes.byref(PathRule(rights, fd)), 0))
            finally:
                os.close(fd)
        checked(library.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
        if not media_tools:
            restrict_sockets(office)
        checked(library.syscall(446, rules, 0))
    finally:
        os.close(rules)


def main(argv, resource):
    launch = core.media_sandbox_command(argv, spool.LIBRARY_MAX, spool.OUTPUT_MAX)
    if launch is None:
        return 125
    work, command, media_tools, office, limit = launch

    # Import trusted code before Landlock blocks access to the application directory.
    helper = None
    if media_tools and command[0] == "--unpack":
        from media_unpack import run as helper
    elif media_tools and command[0] == "--metadata":
        from media_metadata import run as helper

    try:
        restrict(Path(work), media_tools=media_tools, office=office)
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
        if helper is not None:
            try:
                helper(*command[1:])
            except Exception:
                return 1
            return 0
        os.execv(command[0], command)
    except OSError:
        return 125


if __name__ == "__main__":
    import resource

    sys.exit(main(sys.argv, resource))
