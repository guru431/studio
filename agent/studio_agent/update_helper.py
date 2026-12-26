"""Самостоятельный stdlib-хелпер: дождаться штатного выхода и запустить подготовленную копию."""
import atexit
import ctypes
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

MACOS = sys.platform == 'darwin'
LINUX = sys.platform == 'linux'
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
OLD_WAIT_ROUNDS = 720  # по 120 с `wait_old` — до суток ожидания выхода прежнего моста
LAUNCHER = 'Studio Agent.exe'  # запускатель Windows в копии из пакета студии (`deploy/agent-launcher.cs`)
PROBE_SEC = 10
READY_POLLS = 1800  # по 0,5 с — до 15 минут на готовность новой копии, пока она жива
# Итоги перехода, о которых сообщает уже работающая копия (`failed_update`).
FAILED_RESULTS = ('rolled_back', 'unconfirmed', 'old_running', 'failed')


def install_home():
    if LINUX:
        from .host import install_home as linux_home
        return linux_home()
    return (Path.home() / 'Library/Application Support/Studio Agent/app' if MACOS else
            Path(os.environ['LOCALAPPDATA']) / 'Programs/studio-agent')


def python(stage):
    return stage / ('.venv/bin/python' if MACOS or LINUX else '.venv/Scripts/pythonw.exe')


def _macos_startup():
    if __package__:
        from . import macos_autostart
    else:
        import runpy
        from types import SimpleNamespace
        # Читаем именно доверенный исходник: не импортируем пакет обновления или его __pycache__.
        data = runpy.run_path(str(Path(__file__).with_name('_macos_autostart.py')))
        macos_autostart = SimpleNamespace(arguments=data['arguments'], open_arguments=data['open_arguments'])
    return macos_autostart


def launcher(repo, run=subprocess.run):
    """Windows: `Studio Agent.exe` копии, если он прошёл пробу (`--probe` → 0: запускатель исполняется — антивирус его
    не убрал и не запретил, рядом среда и скрипт), иначе None — тогда запускают `pythonw.exe`, как до 0.47.0."""
    exe = Path(repo) / LAUNCHER
    if MACOS or LINUX or not exe.is_file():
        return None
    try:
        result = run([str(exe), '--probe'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=PROBE_SEC)
    except (OSError, subprocess.SubprocessError):
        return None
    return exe if result.returncode == 0 else None


def launch_arguments(stage, env=None):
    if MACOS:
        return _macos_startup().open_arguments(Path(stage), env)
    if (exe := launcher(stage)) is not None:
        return [str(exe)]
    return [str(python(Path(stage))), str(Path(stage) / 'studio_agent.pyw')]


def wait_old(pid: int, timeout: int = 120000) -> bool:
    if MACOS or LINUX:
        deadline = time.monotonic() + timeout / 1000
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            except PermissionError:
                return False
            time.sleep(0.1)
        return False
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE, без прав завершения процесса
    if not handle:
        return ctypes.get_last_error() == 87  # процесс уже вышел
    try:
        return kernel.WaitForSingleObject(handle, timeout) == 0
    finally:
        kernel.CloseHandle(handle)


RELEASE_NAME = re.compile(r'release-[A-Za-z0-9_-]{1,64}')
LEASE_NAME = re.compile(r'lease-[0-9]+-[0-9a-f]{32}')
_RUNTIME_LEASES = []


class ProcessReleases(set):
    def __init__(self, names=(), *, complete=True):
        super().__init__(names)
        self.complete = complete


def _lock_file(path, *, create=False, gate=False):
    if MACOS or LINUX:
        import fcntl
        flags = os.O_RDWR | os.O_NOFOLLOW
        if create or gate:
            flags |= os.O_CREAT
        if create:
            flags |= os.O_EXCL
        fd = os.open(path, flags, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            os.close(fd)
            raise
        return _PosixHandles, fd
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    # FILE_SHARE_NONE; OPEN_REPARSE_POINT не позволяет открыть цель подставленной ссылки.
    disposition = 1 if create else 4 if gate else 3  # CREATE_NEW / OPEN_ALWAYS / OPEN_EXISTING
    handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, disposition, 0x00200080, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    return kernel, handle


class _PosixHandles:
    CloseHandle = staticmethod(os.close)


def release_runtime_lease(token):
    kernel, handle = token
    kernel.CloseHandle(handle)
    if token in _RUNTIME_LEASES:
        _RUNTIME_LEASES.remove(token)


def _close_runtime_leases():
    for token in list(_RUNTIME_LEASES):
        release_runtime_lease(token)


atexit.register(_close_runtime_leases)


def acquire_runtime_lease(stage):
    """Каждый новый runtime держит собственный Windows-lock до выхода процесса, без прав администратора."""
    if _managed_location(stage) is None:
        return None
    base = _managed_base(stage)
    if base is None:
        raise OSError('managed release unavailable')
    identity = _identity(stage)
    if identity is None:
        raise OSError('managed release changed')
    gate = _gate_lock(base, stage, identity)
    try:
        if _managed_base(stage) != base or _identity(stage) != identity:
            raise OSError('managed release changed')
        folder = stage / '_runtime_leases'
        folder.mkdir(exist_ok=True)
        if _identity(folder) is None:
            raise OSError('invalid lease directory')
        token = _lock_file(folder / f'lease-{os.getpid()}-{uuid.uuid4().hex}', create=True)
        try:
            marker = stage / '_runtime_lease_version'
            if marker.exists():
                info = marker.lstat()
                if _reparse(info) or not stat.S_ISREG(info.st_mode) or info.st_size != 1 or marker.read_text('ascii') != '1':
                    raise OSError('invalid lease marker')
            else:
                with marker.open('x', encoding='ascii') as output:
                    output.write('1')
        except BaseException:
            release_runtime_lease(token)
            raise
        _RUNTIME_LEASES.append(token)
        return token
    finally:
        release_runtime_lease(gate)


def _leases_inactive(item, *, partial=False):
    """Проверяется сам OS-lock, а не PID: закрытый процесс и повторно выданный PID не путаются."""
    marker = item / '_runtime_lease_version'
    try:
        try:
            info = marker.lstat()
            if _reparse(info) or not stat.S_ISREG(info.st_mode) or info.st_size != 1 or marker.read_text('ascii') != '1':
                return False
        except FileNotFoundError:
            if not partial:
                return False
        folder = item / '_runtime_leases'
        try:
            if _identity(folder) is None:
                return False
        except FileNotFoundError:
            return partial
        leases = list(folder.iterdir())
        if not leases or len(leases) > 512:
            return partial and not leases
        for lease in leases:
            if not LEASE_NAME.fullmatch(lease.name) or not _empty_regular(lease):
                return False
            token = _lock_file(lease)
            token[0].CloseHandle(token[1])
        return True
    except (OSError, ValueError):
        return False


def _reparse(info):
    return bool(stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _managed_location(stage):
    local = str(Path.home()) if MACOS or LINUX else os.environ.get('LOCALAPPDATA')
    if not local or not Path(local).is_absolute() or not RELEASE_NAME.fullmatch(stage.name):
        return None
    base = install_home() / 'releases'
    if os.path.normcase(os.path.abspath(stage.parent)) != os.path.normcase(os.path.abspath(base)):
        return None
    return base


def _managed_base(stage):
    base = _managed_location(stage)
    if base is None:
        return None
    return _checked_base(base, stage)


def _checked_base(base, stage=None):
    """`releases/` и его родители — настоящие каталоги, без ссылок; `stage` (если есть) — прямо в нём."""
    try:
        if LINUX:
            parents = (stage, base, base.parent, base.parent.parent)
        else:
            local = Path.home() if MACOS else Path(os.environ['LOCALAPPDATA'])
            parents = (local, local / 'Library', local / 'Library/Application Support', base.parent.parent,
                       base.parent, base, stage) if MACOS else (local, local / 'Programs', base.parent, base, stage)
        for path in parents:
            if path is None:
                continue
            info = path.lstat()
            if _reparse(info) or not stat.S_ISDIR(info.st_mode):
                return None
        return base.resolve() if stage is None or stage.resolve().parent == base.resolve() else None
    except OSError:
        return None


def _cleanup_base(stage):
    """`releases/` для уборки: `stage` — выпуск в нём или подписанное приложение macOS (`_signed_repo`), которое
    работает вне `releases/`, но оставляет там папки своих переходов (`macos_signed._finish`)."""
    if _signed_repo(stage):
        return _checked_base(install_home() / 'releases')
    return _managed_base(stage)


def _identity(path):
    info = path.lstat()
    if _reparse(info) or not stat.S_ISDIR(info.st_mode) or not info.st_ino:
        return None
    return info.st_dev, info.st_ino


def _intent(base, item, identity):
    # Отдельный пустой файл переживает частичный rmtree; file id не разрешает удалить подменённый каталог.
    return base / f'.prune-{item.name}.{identity[0]:x}.{identity[1]:x}'


def _gate_path(base, item, identity):
    return base / f'.gate-{item.name}.{identity[0]:x}.{identity[1]:x}'


def _gate_lock(base, item, identity):
    path = _gate_path(base, item, identity)
    token = _lock_file(path, gate=True)
    if not _empty_regular(path):
        release_runtime_lease(token)
        raise OSError('invalid cleanup gate')
    return token


def _empty_regular(path):
    try:
        info = path.lstat()
        return not _reparse(info) and stat.S_ISREG(info.st_mode) and info.st_size == 0
    except OSError:
        return False


def _confirmed(item):
    marker = item / '_update_result'
    try:
        info = marker.lstat()
        if _reparse(info) or not stat.S_ISREG(info.st_mode) or info.st_size > 32:
            return False
        return marker.read_text(encoding='ascii').strip() == 'complete'
    except (OSError, ValueError):
        return False


def _finished(item):
    """Выпуск можно убирать: переход подтверждён (`complete`) или неудачный (`FAILED_RESULTS`) и уже сообщён студии
    (`_update_reported`, `failed_update`) — иначе папки откатов и неудач копились бы в `releases/` без срока."""
    return _confirmed(item) or (_result(item) in FAILED_RESULTS and _empty_regular(item / '_update_reported'))


def _safe_tree(root):
    """Не удаляем даже саму ссылку/junction внутри выпуска; нечитаемое дерево также сохраняем."""
    pending = [root]
    try:
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    info = entry.stat(follow_symlinks=False)
                    if (MACOS or LINUX) and stat.S_ISLNK(info.st_mode) and shutil.rmtree.avoids_symlink_attacks:
                        continue  # POSIX rmtree удаляет саму ссылку, не её цель (включая symlink venv).
                    if _reparse(info):
                        return False
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(Path(entry.path))
    except OSError:
        return False
    return True


def running_releases(base):
    """CIM только читает процессы; наружу выходят имена выпусков, без команд, путей или аргументов."""
    if MACOS or LINUX:
        try:
            result = subprocess.run(['/bin/ps', '-axww', '-o', 'command='], capture_output=True,
                                    timeout=10, check=True)
            if len(result.stdout) > 4 * 1024 * 1024:
                return None
            pattern = re.escape(str(base)) + r'/(release-[A-Za-z0-9_-]{1,64})(?:/|\s|$)'
            return ProcessReleases((name.casefold() for name in re.findall(pattern, result.stdout.decode('utf-8', 'replace'))),
                               complete=not LINUX)
        except (OSError, subprocess.SubprocessError):
            return None
    script = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$releaseBase = ([Console]::In.ReadToEnd() | ConvertFrom-Json).Replace('/', '\').TrimEnd('\')
$releasePattern = [regex]::Escape($releaseBase) + '\\(release-[A-Za-z0-9_-]{1,64})(?:\\|$)'
$releaseNames = @()
$unknown = $false
foreach ($processInfo in @(Get-CimInstance Win32_Process -ErrorAction Stop)) {
    if ($processInfo.Name -in @('python.exe', 'pythonw.exe') -and -not $processInfo.CommandLine) { $unknown = $true }
    foreach ($value in @($processInfo.ExecutablePath, $processInfo.CommandLine)) {
        if (-not $value) { continue }
        foreach ($releaseMatch in [regex]::Matches($value.Replace('/', '\'), $releasePattern, 'IgnoreCase')) {
            $releaseNames += $releaseMatch.Groups[1].Value.ToLowerInvariant()
        }
    }
}
[Console]::Write((@{ unknown = $unknown; releases = @($releaseNames | Sort-Object -Unique) } | ConvertTo-Json -Compress))
'''
    try:
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                                input=json.dumps(str(base), ensure_ascii=True), encoding='utf-8', capture_output=True,
                                timeout=15, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if len(result.stdout) > 8192:
            return None
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            return None
        names = data.get('releases')
        if type(data.get('unknown')) is not bool or not isinstance(names, list) or not all(
                isinstance(name, str) and RELEASE_NAME.fullmatch(name) for name in names):
            return None
        return ProcessReleases((name.casefold() for name in names), complete=not data['unknown'])
    except (OSError, ValueError, subprocess.SubprocessError):
        return None  # отсутствие достоверного снимка процессов запрещает уборку


def _candidates(stage: Path, plan: dict, autostart: str | None = '', *, active=None):
    """План без удаления: только подтверждённые или ранее помеченные для повторной уборки выпуски."""
    base = _cleanup_base(stage)
    if (base is None or autostart is None or not isinstance(plan, dict)
            or not isinstance(plan.get('old_repo'), str) or not Path(plan['old_repo']).is_absolute()):
        return []
    active = running_releases(base) if active is None else active
    if active is None:
        return []
    keep = {os.path.normcase(os.path.realpath(path)) for path in (stage, plan['old_repo'])}
    command = os.path.normcase(os.path.expandvars(autostart).replace('/', os.sep))
    candidates = []
    for item in sorted(base.iterdir()):
        try:
            identity = _identity(item) if RELEASE_NAME.fullmatch(item.name) else None
            if (identity is None or os.path.normcase(os.path.realpath(item)) in keep
                    or item.name.casefold() in active or os.path.normcase(str(item)) + os.sep in command
                    or not (_finished(item) or _empty_regular(_intent(base, item, identity)))
                    or not _safe_tree(item)):
                continue
            intent = _intent(base, item, identity)
            leased_intent = intent.with_name(intent.name + '.leased')
            if not getattr(active, 'complete', True) and not _leases_inactive(item, partial=_empty_regular(leased_intent)):
                continue
            candidates.append((item, identity))
        except OSError:
            continue
    return candidates


def prune_candidates(stage: Path, plan: dict, autostart: str | None = '', *, active=None) -> list[Path]:
    """Read-only план с теми же проверками, что непосредственно перед уборкой."""
    return [item for item, _ in _candidates(stage, plan, autostart, active=active)]


def prune(stage: Path, plan: dict, autostart: str | None = '', *, processes=None) -> list[Path]:
    """Текущий выпуск, old_repo, автозапуск и живые процессы сохраняем; частичная ошибка допускает повтор."""
    base = _cleanup_base(stage)
    if base is None or autostart is None:
        return []
    processes = processes or running_releases
    active = processes(base)
    if active is None:
        return []
    removed = []
    for item, expected_identity in _candidates(stage, plan, autostart, active=active):
        gate = None
        gate_path = _gate_path(base, item, expected_identity)
        try:
            gate = _gate_lock(base, item, expected_identity)
            active = processes(base)  # перед удалением — свежий снимок, после возможного долгого обхода
            if active is None:
                break
            identity = _identity(item)
            if (item.name.casefold() in active or identity != expected_identity or _cleanup_base(stage) != base
                    or item.resolve().parent != base or not _safe_tree(item)):
                continue
            intent = _intent(base, item, identity)
            leased_intent = intent.with_name(intent.name + '.leased')
            leased = _leases_inactive(item, partial=_empty_regular(leased_intent))
            tracked = (item / '_runtime_lease_version').exists() or (item / '_runtime_leases').exists() or _empty_regular(leased_intent)
            if (not getattr(active, 'complete', True) or tracked) and not leased:
                continue
            if leased and not leased_intent.exists():
                with leased_intent.open('xb'):
                    pass
            if intent.exists():
                if not _empty_regular(intent):
                    continue
            else:
                with intent.open('xb'):
                    pass
            # Абсолютная цель проверена внутри управляемого releases; ошибок удаления не скрываем.
            shutil.rmtree(item)
            removed.append(item)
            if _empty_regular(intent):
                intent.unlink()
            if _empty_regular(leased_intent):
                leased_intent.unlink()
        except OSError:
            continue  # intent остаётся вне частично удалённой папки для следующего обновления
        finally:
            if gate is not None:
                release_runtime_lease(gate)
            if item in removed and _empty_regular(gate_path):
                try:
                    gate_path.unlink()
                except OSError:
                    pass
    return removed


def _autostart():
    if LINUX:
        try:
            return str((install_home() / 'current').resolve(strict=True)) + '/'
        except OSError:
            return None
    if MACOS:
        import plistlib
        try:
            with (Path.home() / 'Library/LaunchAgents/com.studio.agent.plist').open('rb') as source:
                data = plistlib.load(source)
            args = data.get('ProgramArguments') if isinstance(data, dict) else None
            return json.dumps(args) if isinstance(args, list) and all(isinstance(arg, str) for arg in args) else None
        except FileNotFoundError:
            return ''
        except (OSError, ValueError, plistlib.InvalidFileException):
            return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Run',
                            0, winreg.KEY_QUERY_VALUE) as key:
            value, _ = winreg.QueryValueEx(key, 'StudioAgent')
            return value if isinstance(value, str) else None
    except FileNotFoundError:
        return ''
    except OSError:
        return None


def cleanup_started(stage: Path) -> bool:
    """Новая версия повторяет уборку после подтверждения старого helper; False — подтверждение ещё ожидается."""
    if _signed_repo(stage):
        # Подписанное приложение: удачный переход `macos_signed` убирает свою папку сам, неудачный оставляет
        # `_update_result` — те же правила уборки, сохраняемых выпусков в `releases/` у него нет.
        try:
            prune(stage, {'old_repo': str(stage)}, _autostart())
        except (OSError, ValueError):
            pass
        return True
    if _managed_base(stage) is None:
        return True
    try:
        if not (stage / '_update_result').exists():
            return False
        unconfirmed = (not LINUX and _result(stage) == 'unconfirmed' and (stage / '_update_ready').is_file())
        if not unconfirmed and not _confirmed(stage):
            return True
        path = stage / '_update_plan.json'
        info = path.lstat()
        if _reparse(info) or not stat.S_ISREG(info.st_mode) or info.st_size > 8192:
            return True
        plan = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(plan, dict):
            return True
        if unconfirmed:
            # Хелпер не дождался готовности, но эта копия работает: переключение довершает она сама —
            # иначе после перезагрузки автозапуск молча вернул бы прежнюю версию.
            if not isinstance(plan.get('old_repo'), str):
                return True
            _switch(stage, plan)
            (stage / '_update_result').write_text('complete', encoding='ascii')
        else:
            _shortcut(stage)  # и переход, который вёл хелпер без ярлыка (до 0.43.0)
            prune(stage, plan, _autostart())
    except (OSError, ValueError):
        pass
    return True


def _shortcut(stage: Path) -> None:
    """Ярлык «Studio Agent» меню «Пуск» — на подтверждённый выпуск (Windows, только управляемый `releases/`).
    Хелпер читает доверенную копию `_shortcut.py`, а не пакет обновления; сбой ярлыка переходу не мешает."""
    if MACOS or LINUX or _managed_location(stage) is None:
        return
    try:
        ready = launcher(stage) is not None  # ярлык — на запускатель, только если он прошёл пробу
        if __package__:
            from . import shortcut
            shortcut.ensure(stage, launcher=ready)
        else:
            import runpy
            source = Path(__file__).with_name('_shortcut.py')
            if source.is_file():
                runpy.run_path(str(source))['ensure'](stage, launcher=ready)
    except Exception:
        pass


def _result(item):
    """Итог хелпера `_update_result` (до 32 байт, обычный файл) или None."""
    marker = item / '_update_result'
    try:
        info = marker.lstat()
        if _reparse(info) or not stat.S_ISREG(info.st_mode) or info.st_size > 32:
            return None
        return marker.read_text(encoding='ascii').strip()
    except (OSError, ValueError):
        return None


def _signed_repo(repo):
    """Подписанное приложение macOS (`Studio Agent.app/Contents/Resources/agent` в /Applications или ~/Applications)
    — тоже установленная копия: итог своего перехода `macos_signed.py --update` оставляет в общем `releases/`."""
    repo = Path(repo)
    if not MACOS or repo.parts[-3:] != ('Contents', 'Resources', 'agent'):
        return False
    app = repo.parents[2]
    return app.name == 'Studio Agent.app' and app.parent in (Path('/Applications'), Path.home() / 'Applications')


def failed_update(repo: Path):
    """Неудачный переход к соседнему выпуску, о котором ещё не сообщали (`FAILED_RESULTS`), — код итога или None.
    Читает работающая копия (прежняя после отката или после перезагрузки); каждый итог сообщается один раз
    (`_update_reported`). Только для установленной копии: корень установки, её `releases/release-*` или
    подписанное приложение macOS (`_signed_repo`)."""
    home = install_home()
    if (os.path.normcase(os.path.abspath(repo)) != os.path.normcase(os.path.abspath(home))
            and _managed_location(repo) is None and not _signed_repo(repo)):
        return None
    base = home / 'releases'
    own = os.path.normcase(os.path.realpath(repo))
    found = []
    try:
        items = sorted(base.iterdir())
    except OSError:
        return None
    for item in items:
        try:
            if (not RELEASE_NAME.fullmatch(item.name) or _identity(item) is None
                    or os.path.normcase(os.path.realpath(item)) == own or (item / '_update_reported').exists()):
                continue
            result = _result(item)
            if result in FAILED_RESULTS:
                found.append(((item / '_update_result').lstat().st_mtime, result, item))
        except OSError:
            continue
    for _, _, item in found:
        try:
            with (item / '_update_reported').open('xb'):
                pass
        except OSError:
            pass
    return max(found)[1] if found else None


def startup_commands(repo: Path) -> tuple[str, str]:
    """Команды автозапуска Windows копии `repo`: запускатель (с 0.47.0) и `pythonw.exe` (прежняя и запасная)."""
    return f'"{repo / LAUNCHER}"', f'"{repo / ".venv/Scripts/pythonw.exe"}" "{repo / "studio_agent.pyw"}"'


def _switch_windows(stage: Path, old: Path):
    """Автозапуск прежней копии (запускателем или `pythonw.exe`) → новая: её запускатель, если прошёл пробу, иначе
    `pythonw.exe`; чужое значение не перезаписываем. Итог — значение автозапуска для prune:
    `''` — его нет, None — неизвестно (prune откажется от удаления)."""
    import winreg
    key = r'Software\Microsoft\Windows\CurrentVersion\Run'
    autostart = None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as k:
            value, _ = winreg.QueryValueEx(k, 'StudioAgent')
            autostart = value if isinstance(value, str) else None
            if isinstance(value, str) and os.path.normcase(value.strip()) in {
                    os.path.normcase(command) for command in startup_commands(old)}:
                exe, pythonw = startup_commands(stage)
                command = exe if launcher(stage) is not None else pythonw
                winreg.SetValueEx(k, 'StudioAgent', 0, winreg.REG_SZ, command)
                autostart = command
    except FileNotFoundError:
        autostart = ''
    except OSError:
        pass
    return autostart


def _switch(stage: Path, plan: dict) -> None:
    """Новая копия подтвердила запуск: автозапуск, ярлык меню «Пуск» (Windows) и `current` — на неё, затем уборка
    прежних выпусков."""
    if MACOS:
        switch_macos(stage, Path(plan['old_repo']))
        prune(stage, plan, _autostart())
        return
    autostart = _switch_windows(stage, Path(plan['old_repo']))
    _shortcut(stage)
    try:
        prune(stage, plan, autostart)
    except OSError:
        pass  # уборка не мешает подтверждённому обновлению


def wait_exit(pid: int, wait=wait_old, rounds: int = OLD_WAIT_ROUNDS) -> bool:
    """Прежний процесс может выходить дольше 120 с (интерпретатор ждёт поток сравнения зеркала): не сдаёмся, а
    ждём дальше — иначе, когда он всё же выйдет, не будет запущена ни одна копия."""
    return any(wait(pid) for _ in range(rounds))


def activate(stage: Path, plan: dict, *, wait=wait_old, start=subprocess.Popen, sleep=time.sleep,
             rounds: int = OLD_WAIT_ROUNDS) -> str:
    if not wait_exit(plan['pid'], wait, rounds):
        return 'old_running'
    env = os.environ.copy()
    env['STUDIO_AGENT_HOME'] = plan['home']
    env['STUDIO_AGENT_UPDATE_READY'] = str(stage / '_update_ready')

    def rollback():
        fallback = env.copy()
        fallback.pop('STUDIO_AGENT_UPDATE_READY', None)
        start(launch_arguments(plan['old_repo'], fallback) if MACOS else [plan['old_python'], str(Path(plan['old_repo']) / 'studio_agent.pyw')],
              cwd=plan['old_repo'], env=fallback, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
        return 'rolled_back'

    try:
        new = start(launch_arguments(stage, env),
                    cwd=stage, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
    except OSError:
        return rollback()
    # Пока новая копия жива, ждём её готовности до READY_POLLS × 0,5 с (холодный диск, антивирус); упала — откат.
    for _ in range(READY_POLLS):
        if (stage / '_update_ready').is_file():
            _switch(stage, plan)
            return 'complete'
        if new.poll() is not None:
            return rollback()
        sleep(0.5)
    return 'unconfirmed'  # новая копия сама довершит переключение, когда будет готова (`cleanup_started`)


def switch_macos(stage, old):
    """Переключить лишь ссылки и автозапуск прежней копии, после подтверждённого запуска новой."""
    import plistlib
    target = Path.home() / 'Library/LaunchAgents/com.studio.agent.plist'
    try:
        with target.open('rb') as source:
            data = plistlib.load(source)
        startup = _macos_startup()
        variables = data.get('EnvironmentVariables') if isinstance(data, dict) else None
        home = variables.get('STUDIO_AGENT_HOME') if isinstance(variables, dict) else None
        env = {'STUDIO_AGENT_HOME': home} if isinstance(home, str) else None
        if isinstance(data, dict) and data.get('ProgramArguments') in (
                [str(python(old)), str(old / 'studio_agent.pyw')], startup.arguments(old),
                startup.open_arguments(old, env)):
            data['ProgramArguments'] = startup.open_arguments(stage, env)
            data['WorkingDirectory'] = str(stage)
            temp = target.with_name(target.name + '.' + uuid.uuid4().hex)
            try:
                with temp.open('xb') as output:
                    plistlib.dump(data, output)
                os.replace(temp, target)
            finally:
                temp.unlink(missing_ok=True)
    except FileNotFoundError:
        pass
    current = install_home() / 'current'
    if current.is_symlink() and current.resolve() == old.resolve():
        temp = current.with_name('current-' + uuid.uuid4().hex)
        try:
            temp.symlink_to(stage, target_is_directory=True)
            os.replace(temp, current)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == '__main__':
    folder = Path(__file__).resolve().parent
    try:
        plan = json.loads((folder / '_update_plan.json').read_text(encoding='utf-8'))
        result = activate(folder, plan)
    except Exception:
        result = 'failed'
    (folder / '_update_result').write_text(result, encoding='ascii')
