"""Headless Linux: Fernet с отдельным ключом, доступным только пользователю моста."""
import hashlib
import os
import secrets
import shutil
import stat
import subprocess

from . import host

_NAME = "secrets.key"
_SYSTEM = b"studio-secret-service-v1\0"


def _private(fd, kind):
    info = os.fstat(fd)
    if not kind(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise PermissionError("unsafe secret storage permissions")


def _read(directory):
    from cryptography.fernet import Fernet

    fd = os.open(_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        _private(fd, stat.S_ISREG)
        key = stream.read(45)
        if len(key) != 44:
            raise OSError("invalid secret storage key")
        try:
            return Fernet(key)
        except ValueError as error:
            raise OSError("invalid secret storage key") from error


def _cipher(*, create):
    from cryptography.fernet import Fernet

    folder = host.xdg_home("XDG_CONFIG_HOME", ".config") / "studio-agent"
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        _private(directory, stat.S_ISDIR)
        try:
            return _read(directory)
        except FileNotFoundError:
            if not create:
                raise
        # Опубликовать целый ключ один раз даже при одновременной первой записи из меню и службы.
        temporary = ".key-" + secrets.token_hex(16)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(Fernet.generate_key())
                stream.flush()
                os.fsync(fd)
            try:
                os.link(temporary, _NAME, src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            except FileExistsError:
                pass
        finally:
            os.unlink(temporary, dir_fd=directory)
        return _read(directory)
    finally:
        os.close(directory)


def protect(data: bytes) -> bytes:
    try:
        cipher = _service(create=True)
    except OSError:
        return _cipher(create=True).encrypt(data)
    return _SYSTEM + cipher.encrypt(data)


def unprotect(blob: bytes) -> bytes:
    from cryptography.fernet import InvalidToken

    try:
        if blob.startswith(_SYSTEM):
            return _service(create=False).decrypt(blob.removeprefix(_SYSTEM))
        return _cipher(create=False).decrypt(blob)
    except InvalidToken as error:
        raise OSError("invalid protected data") from error


def _service(*, create):
    import fcntl
    from cryptography.fernet import Fernet

    tool = shutil.which("secret-tool")
    if not tool or not (os.environ.get("DBUS_SESSION_BUS_ADDRESS") or os.environ.get("XDG_RUNTIME_DIR")):
        raise OSError("Secret Service is unavailable")
    folder = host.xdg_home("XDG_CONFIG_HOME", ".config") / "studio-agent"
    if create:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        _private(directory, stat.S_ISDIR)
        lock = os.open(".secret-service.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600,
                       dir_fd=directory)
        try:
            _private(lock, stat.S_ISREG)
            fcntl.flock(lock, fcntl.LOCK_EX)
            slot = hashlib.sha256(os.fsencode(folder)).hexdigest()
            attrs = ["application", "studio-agent", "installation", slot]
            found = _secret_tool([tool, "lookup", *attrs])
            registered = os.fstat(lock).st_size > 0
            if found.returncode == 1 and not found.stdout and create and not registered:
                key = Fernet.generate_key()
                result = _secret_tool([tool, "store", "--label", "Studio Agent", *attrs], data=key)
                if result.returncode != 0:
                    raise OSError("Secret Service could not store the key")
                found = _secret_tool([tool, "lookup", *attrs])
            if found.returncode != 0 or len(value := found.stdout.rstrip(b"\n")) != 44:
                raise OSError("Secret Service key is unavailable")
            try:
                cipher = Fernet(value)
            except ValueError:
                raise OSError("Secret Service key is invalid") from None
            if not registered:
                os.write(lock, b"1")
                os.fsync(lock)
            return cipher
        finally:
            os.close(lock)
    finally:
        os.close(directory)


def _secret_tool(argv, *, data=None):
    env = {name: os.environ[name] for name in ("PATH", "HOME", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR")
           if name in os.environ}
    try:
        return subprocess.run(argv, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, timeout=5)
    except subprocess.TimeoutExpired:
        raise OSError("Secret Service timed out") from None
