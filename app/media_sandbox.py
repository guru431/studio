"""Linux file confinement for a media subprocess and its descendants."""
import ctypes
import os
import platform
import sys
from pathlib import Path

import media_spool as spool

READ_FILE = 1 << 2
READ = (1 << 0) | READ_FILE | (1 << 3)  # execute, read file, read directory
WRITE = 1 << 1
IO = (1 << 15) - 1  # Landlock ABI 3, including truncate and reparent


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


def restrict(work, *, media_tools=True, office=True):
    library = libc()
    mask = ctypes.c_uint64(IO)
    rules = checked(library.syscall(444, ctypes.byref(mask), ctypes.sizeof(mask), 0))
    try:
        permissions = {work: IO, Path("/usr"): READ, Path("/etc/fonts"): READ, Path("/etc/ld.so.cache"): READ_FILE,
                       Path("/dev/null"): READ_FILE | WRITE, Path("/dev/urandom"): READ_FILE}
        if media_tools:
            if spool.IDENT.fullmatch(work.name):
                permissions[spool.work(work)] = IO
            permissions.update({Path("/opt/studio/video-tools"): READ, Path("/etc/ssl"): READ,
                                Path("/dev/dri"): READ | WRITE})
        elif office:
            # Debian links share/registry/main.xcd from /usr to this system registry file.
            permissions[Path("/etc/libreoffice/registry/main.xcd")] = READ_FILE
        for path, rights in permissions.items():
            if not path.exists():
                continue
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                checked(library.syscall(445, rules, 1, ctypes.byref(PathRule(rights, fd)), 0))
            finally:
                os.close(fd)
        checked(library.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
        checked(library.syscall(446, rules, 0))
    finally:
        os.close(rules)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(125)
    work, *command = sys.argv[1:]
    media_tools = command[0] not in {"--document", "--audio"}
    office = command[0] == "--document"
    if not media_tools:
        command = command[1:]
    if not command:
        sys.exit(125)

    import resource

    try:
        restrict(Path(work), media_tools=media_tools, office=office)
        limit = spool.LIBRARY_MAX if media_tools else spool.OUTPUT_MAX
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
        os.execv(command[0], command)
    except OSError:
        sys.exit(125)
