"""Версии локальных CLI и обновление штатным установщиком; адреса и команды задаёт только мост."""
import asyncio
import contextlib
import functools
import http.client
import json
import logging
import os
import plistlib
import re
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

from . import cli, cli_paths, codex_rpc, deepseek_rpc, deepseek_settings, host, jobs, limits, opencode_rpc, pi_agent
from .errors import Refused
from .native import core

log = logging.getLogger(__name__)

TOOLS = {'codex': '@openai/codex', 'claude': '@anthropic-ai/claude-code', 'opencode': '@opencode/cli',
         'deepseek': deepseek_rpc.PACKAGE, 'pi': pi_agent.PACKAGES[0]}
INSTALL_GUIDES = {
    'claude': 'https://code.claude.com/docs/en/overview#get-started',
    'codex': 'https://github.com/openai/codex#installing-and-running-codex-cli',
    'opencode': 'https://opencode.ai/docs/',
    'deepseek': 'https://www.deepseek.com/harness/en/',
    'pi': 'https://pi.dev/',
}
EDITORS = ('vscode', 'vscode-insiders')
PROGRAMS = (*TOOLS, *EDITORS)
STORE_CODEX = '9PLM9XGG6VKS'
WINGET = {'codex': (STORE_CODEX, 'msstore'), 'vscode': ('Microsoft.VisualStudioCode', 'winget'),
          'vscode-insiders': ('Microsoft.VisualStudioCode.Insiders', 'winget')}
PYTHON_PACKAGES = ('deepseek-harness-sdk', 'deepseek-harness-runtime-bin')
PACKAGES = {tool: (package,) for tool, package in TOOLS.items() if package}
PACKAGES['opencode'] = ('opencode-ai', '@opencode/cli', '@opencode-ai/cli')
PACKAGES['pi'] = pi_agent.PACKAGES
EXTENSIONS = {'codex': 'openai.chatgpt', 'claude': 'anthropic.claude-code'}
OPENCODE_EXTENSIONS = ('sst-dev.opencode', 'sst-dev.opencode-v2')
HOMEBREW = {'codex': ('codex',), 'claude': ('claude-code', 'claude-code@latest'),
            'opencode': ('opencode-desktop',), 'vscode': ('visual-studio-code',),
            'vscode-insiders': ('visual-studio-code@insiders',)}
CLAUDE_RELEASES = f"https://{limits.HOSTS['claude_releases']}/claude-code-releases"
NPM = f"https://{limits.HOSTS['npm']}"
VERSION = re.compile(core.SOFTWARE_VERSION_PATTERN)
INSTALLED_VERSION = re.compile(core.INSTALLED_VERSION_PATTERN)
APP_VERSION = re.compile(r'[0-9]{1,6}(?:\.[0-9]{1,6}){2,3}')
INSTALLATION = re.compile(r'[0-9a-f]{24}')
UPDATE_SEC = 300
CACHE_SEC = 600
WINGET_NO_UPDATE = 0x8A15002B
APP_LICENSE = 0xC0EA0001
FILES_IN_USE = {(-4082) & 0xFFFFFFFF, 0x80073D02, 0x8A150101, 0x8A150103, 32, 33}


class UpdateError(Exception):
    def __init__(self, reason, code=None):
        super().__init__(reason)
        self.reason, self.code = reason, code


def _failure(code, fallback):
    code = (code & 0xFFFFFFFF) if type(code) is int else None
    reason = ('license' if code == APP_LICENSE else 'files_in_use' if code in FILES_IN_USE
              else 'access_denied' if code in (5, 0x80070005) else fallback)
    return UpdateError(reason, code)


version = core.software_version
newer = core.software_newer
_python_version = core.software_python_version


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _payload(request, limit):
    with urllib.request.build_opener(NoRedirect).open(request, timeout=4) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('size')
    return raw


def _json(request):
    return json.loads(_payload(request, 4 * 1024 * 1024))


def latest(tool, source, package=None):
    if source == 'python':
        if tool != 'deepseek' or package not in PYTHON_PACKAGES:
            raise ValueError('package')
        value = _json(f"https://{limits.HOSTS['pypi']}/pypi/{package}/json")['info'].get('version')
        return _python_version(value)
    if source == 'homebrew':
        if package not in HOMEBREW.get(tool, ()):
            raise ValueError('package')
        data = _json(f"https://{limits.HOSTS['homebrew']}/api/cask/" + package + '.json')
        value = data.get('version')
        return value if isinstance(value, str) and VERSION.fullmatch(value) else None
    if tool == 'claude' and source == 'native':
        config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
        channel = 'stable' if _manifest(config / 'settings.json').get('autoUpdatesChannel') == 'stable' else 'latest'
        value = _payload(f'{CLAUDE_RELEASES}/{channel}', 64).decode('ascii').strip()
        return value if VERSION.fullmatch(value) else None
    if source in ('vscode', 'vscode_insiders'):
        extension = _extension_id(tool, package)
        body = {'filters': [{'criteria': [{'filterType': 7, 'value': extension}]}], 'flags': 17}
        request = urllib.request.Request(
            f"https://{limits.HOSTS['marketplace']}/_apis/public/gallery/extensionquery",
            data=json.dumps(body).encode(), headers={'Content-Type': 'application/json',
                'Accept': 'application/json;api-version=7.2-preview.1'})
        releases = _json(request)['results'][0]['extensions'][0]['versions']
        return core.software_extension_version(releases, host.vscode_platform())
    package = package or TOOLS[tool]
    if package not in PACKAGES[tool]:
        raise ValueError('package')
    data = _json(NPM + '/' + package.replace('/', '%2F') + '/latest')
    value = data.get('version')
    # У DeepSeek Harness пока только предварительные выпуски: тег `latest` указывает на `-rc.N`.
    pattern = INSTALLED_VERSION if tool == 'deepseek' else VERSION
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _manifest(path):
    try:
        data = json.loads(path.read_text('utf-8-sig'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_extension_id = core.software_extension


def _vscode(insiders=False):
    product = 'Visual Studio Code' + (' - Insiders' if insiders else '')
    name = 'code-insiders' if insiders else 'code'
    if host.MACOS:
        for root in (Path('/Applications'), Path.home() / 'Applications'):
            app = root / f'{product}.app/Contents'
            exe = app / 'MacOS' / ('Code - Insiders' if insiders else 'Electron')
            script = app / 'Resources/app/out/cli.js'
            if exe.is_file() and script.is_file():
                return [str(exe), str(script)]
        return None
    if host.LINUX:
        code = host.find_tool(name)
        return [str(code)] if code else None
    command = shutil.which(name + '.cmd')
    roots = [Path(command).parent.parent] if command else []
    if local := os.environ.get('LOCALAPPDATA'):
        roots.append(Path(local) / 'Programs' / f'Microsoft VS Code{" Insiders" if insiders else ""}')
    if program := os.environ.get('ProgramFiles'):
        roots.append(Path(program) / f'Microsoft VS Code{" Insiders" if insiders else ""}')
    for root in dict.fromkeys(roots):
        shim = root / 'bin' / (name + '.cmd')
        exe = root / ('Code - Insiders.exe' if insiders else 'Code.exe')
        script = root / 'resources/app/out/cli.js'
        if not script.is_file():
            # Новые установки VS Code держат resources в каталоге текущего commit hash.
            try:
                match = re.search(r'%~dp0\.\.[\\/]([0-9a-f]{6,40})[\\/]resources[\\/]app[\\/]out[\\/]cli\.js',
                                  shim.read_text('utf-8-sig'))
                if match:
                    script = root / match[1] / 'resources/app/out/cli.js'
            except (OSError, ValueError):
                pass
        if exe.is_file() and script.is_file():
            return [str(exe), str(script)]
    return None


def _winget_path():
    exe = shutil.which('winget.exe')
    path = Path(exe) if exe else None
    return path if path and path.is_absolute() and path.name.casefold() == 'winget.exe' else None


@functools.lru_cache(maxsize=4)
def _winget_problem(exe, bucket):
    try:
        outcome = subprocess.run([str(exe), '--version'], stdin=subprocess.DEVNULL, capture_output=True,
                                 timeout=4, creationflags=host.NO_WINDOW)
        return None if outcome.returncode == 0 else _failure(outcome.returncode, 'manager').reason
    except OSError as error:
        return _failure(getattr(error, 'winerror', None), 'manager').reason
    except subprocess.SubprocessError:
        return 'manager'


def _winget():
    exe = _winget_path()
    return exe if exe and _winget_problem(exe, int(time.monotonic() // 60)) is None else None


def _unavailable_winget():
    exe = _winget_path()
    return (_winget_problem(exe, int(time.monotonic() // 60)) or 'manager') if exe else 'manager'


def _capture_version(args, env=None):
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=4,
                                creationflags=host.NO_WINDOW, env=env)
        if result.returncode == 0:
            return version(result.stdout.decode('utf-8', 'replace').splitlines()[0]) if result.stdout else None
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _brew_cask(tool):
    for root in (Path('/opt/homebrew'), Path('/usr/local')):
        brew = root / 'bin/brew'
        for package in HOMEBREW.get(tool, ()):
            if brew.is_file() and (root / 'Caskroom' / package / '.metadata').is_dir():
                return package, brew
    return None, None


def _editor(tool):
    launch = _vscode(True) if tool == 'vscode-insiders' else _vscode()
    if not launch:
        return _missing(tool)
    path = Path(launch[0])
    installed = version(_manifest(Path(launch[1]).parents[1] / 'package.json').get('version')) if len(launch) > 1 else None
    installed = installed or _capture_version([*launch, '--version'], {**os.environ, 'ELECTRON_RUN_AS_NODE': '1'})
    package, brew = _brew_cask(tool) if host.MACOS else (None, None)
    installed_dir = 'microsoft vs code insiders' if tool == 'vscode-insiders' else 'microsoft vs code'
    windows_product = not (host.MACOS or host.LINUX) and path.parent.name.lower() == installed_dir
    manager = _winget() if windows_product else None
    scope = 'user' if path.is_relative_to(Path(os.environ.get('LOCALAPPDATA', ''))) else 'machine'
    return {**_missing(tool), 'installed': True, 'version': installed, '_path': path,
            'source': 'winget' if windows_product else 'homebrew' if brew else 'native',
            'reason': None if manager or brew else _unavailable_winget() if windows_product else 'manual', '_brew': brew,
            '_package': package, '_manager': manager, '_scope': scope}


def _missing(tool):
    return {'id': tool, 'installed': False, 'version': None, 'cli_version': None, 'source': 'native',
            'reason': 'not_installed', '_path': None, '_prefix': None, '_package': TOOLS.get(tool), '_brew': None}


def _npm():
    if host.MACOS or host.LINUX:
        node, npm = host.find_tool('node'), host.find_tool('npm')
        return [str(node), str(npm.resolve())] if node and npm else None
    node = shutil.which('node.exe')
    if node:
        script = Path(node).parent / 'node_modules/npm/bin/npm-cli.js'
        if script.is_file():
            return [node, str(script)]
    return None


def _npm_prefix(modules):
    # Global npm uses PREFIX/lib/node_modules on Unix and PREFIX/node_modules on Windows.
    parent = modules.parent
    return parent.parent if (host.MACOS or host.LINUX) and parent.name == 'lib' else parent


def _python_install(install, path):
    launcher = install.launcher
    if not launcher:
        return None, None, None
    directory = launcher.resolve().parent
    python = directory / ('python' if host.MACOS or host.LINUX else 'python.exe')
    if not python.is_file() or not (directory.parent / 'pyvenv.cfg').is_file():
        return None, None, None
    for package in PYTHON_PACKAGES:
        prefix = package.replace('-', '_') + '-'
        info = next(path.parents[2].glob(prefix + '*.dist-info'), None)
        if info and (installed := _python_version(info.name[len(prefix):-len('.dist-info')])):
            return package, installed, python
    return None, None, None


def _inspect_deepseek_install(install):
    result = _missing('deepseek')
    path = (install.package_dir or Path(install.command[0])).resolve()
    cli_version = _capture_version([*install.command, '--version'], {**os.environ, **install.env})
    source, installed, prefix, manager = 'native', None, None, None
    package = TOOLS['deepseek']
    modules = path.parent.parent
    if install.kind == 'npm' and modules.name == 'node_modules':
        source, prefix = 'npm', _npm_prefix(modules)
        installed = version(_manifest(path / 'package.json').get('version'))
    elif install.kind == 'python':
        package, installed, manager = _python_install(install, path)
        source = 'python'
    elif install.kind == 'desktop':
        source = 'desktop'
    result.update(installed=True, version=installed or cli_version, cli_version=cli_version, source=source,
                  _path=path, _prefix=prefix, _package=package, _manager=manager)
    result['reason'] = ('node' if install.reason == 'node' else 'manager' if source == 'npm' and not _npm()
                        else 'manual' if source in ('native', 'desktop') or source == 'python' and not manager else None)
    return result


_PLATFORM_PACKAGES = {'codex': ('@openai/codex-',), 'claude': ('@anthropic-ai/claude-code-',),
                      'opencode': ('opencode-windows-', 'opencode-darwin-', 'opencode-linux-', '@opencode/cli-')}


def _inspect_cli(tool, path, launch=None):
    original = path
    path = path.resolve()
    source, installed, prefix, package = 'native', None, None, TOOLS[tool]
    anchor, manager = original, None
    desktop = (tool == 'codex' and codex_rpc.is_desktop(original)
               or tool == 'opencode' and opencode_rpc.is_desktop(original))
    if desktop:
        source = 'desktop'
        if not (host.MACOS or host.LINUX):
            anchor = Path.home() / f'.{tool}-desktop'
            if tool == 'codex' and (store_cli := codex_rpc._store_cli(int(time.monotonic() // 60))):
                # Версия приложения MSIX отличается от версии встроенного CLI.
                folder = store_cli[0].parents[2].name.split('_')
                installed = folder[1] if len(folder) > 1 and APP_VERSION.fullmatch(folder[1]) else None
                manager = _winget()
                source = 'store'
    for parent in (() if desktop else path.parents):
        manifest = _manifest(parent / 'package.json')
        if str(manifest.get('publisher', '')).lower() + '.' + str(manifest.get('name', '')).lower() == EXTENSIONS.get(tool):
            anchor = parent.parent
            source = 'vscode_insiders' if '.vscode-insiders' in anchor.parts else 'vscode'
            installed = version(manifest.get('version'))
            break
        candidate = manifest.get('name')
        if not isinstance(candidate, str):
            continue
        scoped = parent.parent.name.startswith('@')
        directory_package = f'{parent.parent.name}/{parent.name}' if scoped else parent.name
        modules = parent.parent.parent if scoped else parent.parent
        if modules.name != 'node_modules':
            continue
        if candidate == directory_package and candidate in PACKAGES[tool]:
            package, installed, prefix = candidate, version(manifest.get('version')), _npm_prefix(modules)
        elif directory_package.startswith(_PLATFORM_PACKAGES.get(tool, ())):
            owners = PACKAGES[tool]
            if tool == 'opencode':
                owners = (TOOLS[tool],) if directory_package.startswith('@opencode/cli-') else ('opencode-ai',)
            primary = next((meta for label in owners if
                            (meta := _manifest(modules / label / 'package.json')).get('name') == label), None)
            if primary is None:
                # Вложенный alias может называться как основной пакет. Его управляющий манифест лежит выше.
                continue
            package, installed, prefix = primary['name'], version(primary.get('version')), _npm_prefix(modules)
        else:
            continue
        source, anchor = 'npm', prefix / package
        break
    cli_version = _capture_version([*(launch or [str(path)]), '--version'])
    brew = None
    if host.MACOS and source == 'native' and path is not None and tool in HOMEBREW:
        for root in (Path('/opt/homebrew'), Path('/usr/local')):
            cask = next((name for name in HOMEBREW[tool] if path.is_relative_to(root / 'Caskroom' / name)), None)
            if cask and (root / 'bin/brew').is_file():
                source, package, brew = 'homebrew', cask, root / 'bin/brew'
                break
    if host.MACOS and source == 'desktop' and path.is_relative_to(Path('/Applications')):
        if (cask := _brew_cask(tool))[0]:
            package, brew = cask
            source = 'homebrew'
    native_claude = tool == 'claude' and (path.is_relative_to(Path.home() / '.local/share/claude/versions')
                                        or original == Path.home() / '.local/bin/claude.exe')
    if native_claude:
        anchor = Path.home() / '.local/share/claude/versions'
    codex_root = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'packages/standalone'
    native_codex = tool == 'codex' and source == 'native' and path.is_relative_to(codex_root / 'releases')
    if native_codex:
        anchor = codex_root
    editor = _vscode(True) if source == 'vscode_insiders' else _vscode() if source == 'vscode' else None
    reason = (_unavailable_winget() if source == 'store' and manager is None else
              'manager' if source in ('vscode', 'vscode_insiders') and not editor or source == 'npm' and not _npm() else
              'manual' if source == 'desktop' or source == 'native' and not (
                  native_claude or native_codex or tool == 'opencode') else None)
    return {'id': tool, 'installed': True, 'version': installed or cli_version,
            'cli_version': cli_version, 'source': source, 'reason': reason,
            '_path': path, '_prefix': prefix, '_package': package, '_brew': brew, '_anchor': anchor,
            '_manager': manager, '_self_update': native_claude or native_codex, 'desktop': desktop}


def _inspect_pi():
    commands = pi_agent.find_clis()
    for index, command in enumerate(commands):
        path = command[-1].resolve()
        item = _inspect_cli('pi', path, list(map(str, command)))
        if item['source'] == 'native':
            marker = _manifest(path.parent.parent / 'install/managed-install.json')
            if path.parent.name == 'bin' and marker.get('kind') == 'pi-managed-install':
                item.update(reason=None, _self_update=True, _launch=command)
        yield item, index == 0


_installation_id = core.software_installation


def _opencode_extensions():
    for editor, source in ((".vscode", "vscode"), (".vscode-insiders", "vscode_insiders")):
        root = Path.home() / editor / 'extensions'
        manager = _vscode(True) if source == 'vscode_insiders' else _vscode()
        for package in OPENCODE_EXTENSIONS:
            found = []
            for path in root.glob(package + '-[0-9]*/package.json'):
                meta = _manifest(path)
                installed = version(meta.get('version'))
                if installed and f"{meta.get('publisher')}.{meta.get('name')}" == package:
                    found.append((installed, path))
            if found:
                installed, path = found[0]
                for candidate, location in found[1:]:
                    if newer(candidate, installed):
                        installed, path = candidate, location
                yield {**_missing('opencode'), 'installed': True, 'version': installed, 'source': source,
                       'reason': None if manager else 'manager', '_path': path, '_anchor': root, '_package': package}


def _variants(tool):
    """Местная установка, приоритет для хода и доступность запуска."""
    if tool in EDITORS:
        item = _editor(tool)
        if item['installed']:
            yield item, False, True
    elif tool == 'deepseek':
        found = deepseek_rpc.find_installs()
        chosen = deepseek_rpc.choose(found, deepseek_settings.source(deepseek_settings.dsh_home()))
        for install in found:
            yield _inspect_deepseek_install(install), install == chosen, True
    elif tool == 'pi':
        for item, used in _inspect_pi():
            yield item, used, True
    else:
        module = {'claude': cli, 'codex': codex_rpc, 'opencode': opencode_rpc}[tool]
        for path in module.find_clis():
            yield _inspect_cli(tool, path), True, tool != 'codex' or codex_rpc.usable(path)
        if tool == 'opencode':
            for item in _opencode_extensions():
                yield item, False, True


def inspect(tool):
    """Инвентарь использует те же пути и порядок выбора, что и ходы."""
    return core.software_catalog(_variants(tool), _missing(tool), OPENCODE_EXTENSIONS)


def command(item, target):
    """Ни shell, ни полученных с сервера адресов, пакетов или аргументов."""
    args, env = core.software_command(item, target)
    return args, {**os.environ, **env}


async def install(item, target):
    try:
        args, env = await asyncio.to_thread(command, item, target)
    except ValueError as error:
        raise UpdateError('manager') from error
    try:
        # npm на Windows переименовывает пакет целиком. Его собственный cwd внутри пакета блокирует rename.
        process = await asyncio.create_subprocess_exec(*args, env=env, cwd=str(host.data_home()),
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=host.NO_WINDOW, **host.process_group())
    except OSError as error:
        raise _failure(getattr(error, 'winerror', None), 'manager') from error
    job = None
    try:
        job = jobs.attach(process.pid)
        try:
            result = await asyncio.wait_for(process.wait(), UPDATE_SEC)
        except TimeoutError as error:
            raise UpdateError('timeout') from error
        if item['source'] in ('winget', 'store') and (result & 0xFFFFFFFF) == WINGET_NO_UPDATE:
            return False
        if result != 0:
            raise _failure(result, 'installer')
        return True
    finally:
        if job is not None:
            job.close()
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()


class Software:
    def __init__(self, agent, *, now=time.monotonic, sleep=asyncio.sleep):
        self.agent, self.now, self.sleep = agent, now, sleep
        self.items, self.cache = {}, {}
        self.checked = None
        self.state, self.tool, self.task = 'idle', None, None
        self.installation = None
        self.results = None
        self.details = []
        self.lock = asyncio.Lock()

    @property
    def busy(self):
        return self.state in ('waiting', 'updating')

    async def _read(self, tool, refresh):
        try:
            item = await asyncio.to_thread(inspect, tool)
        except (OSError, ValueError):
            item = {**_missing(tool), 'reason': 'check'}
        variants = dict(sorted(item.get('_installations', {}).items(), key=lambda pair: not pair[1]['used'])[:12])
        if not variants:
            return await self._check_latest(item, refresh)
        primary = _installation_id(item)
        await asyncio.gather(*(self._check_latest(variant, refresh) for variant in variants.values()))
        return {**variants.get(primary, item), '_installations': variants}

    async def _check_latest(self, item, refresh):
        tool, source = item['id'], item['source']
        if not core.software_needs_release(item):
            return item
        key = (tool, source, item.get('_package', TOOLS.get(tool)))
        saved = self.cache.get(key)
        if refresh or saved is None or self.now() - saved[0] >= CACHE_SEC:
            value = None
            if tool in TOOLS or item['installed']:
                try:
                    value = await asyncio.to_thread(latest, *key)
                except (OSError, ValueError, KeyError, IndexError, TypeError, http.client.HTTPException):
                    pass
            self.cache[key] = (self.now(), value)
        item['latest'] = self.cache[key][1]
        item['update_available'] = newer(item['latest'], item['version'])
        item['can_update'] = bool(item['update_available'] and not item['reason'])
        return item

    def snapshot(self, *, local=False):
        return core.software_snapshot(self, local)

    async def read(self, refresh=False):
        async with self.lock:
            if not self.items or not self.busy and (refresh or self.checked is None or self.now() - self.checked >= 60):
                if refresh:
                    codex_rpc._store_cli.cache_clear()
                    _winget_problem.cache_clear()
                values = await asyncio.gather(*(self._read(tool, refresh) for tool in PROGRAMS))
                self.items = {item['id']: item for item in values}
                self.checked = self.now()
        return self.snapshot()

    def start(self, tool, installation=None):
        if (self.busy or self.task is not None and not self.task.done() or self.agent.local_exit_pending
                or self.lock.locked() or self.agent.updater is not None and self.agent.updater.busy):
            raise Refused('busy')

        if installation is not None and (tool == 'all' or not isinstance(installation, str)
                                         or not INSTALLATION.fullmatch(installation)):
            raise Refused('invalid')
        candidates = core.software_candidates(self.items, TOOLS, tool, installation)
        if not candidates:
            raise Refused('unsupported', 'Сначала проверьте доступные обновления программ')
        self.tool, self.state = tool, 'waiting'
        self.installation = installation
        self.results = {} if tool == 'all' else None
        self.details = []
        self.task = asyncio.create_task(self._run(candidates))
        return self.snapshot()

    def cancel(self):
        if self.state == 'waiting':
            self.task.cancel()
            self.state = 'cancelled'
        return self.snapshot()

    async def _run(self, candidates):
        try:
            while (self.agent._software_requests or getattr(self.agent, "mirror_active", False) or
                    any(backend is not None and backend.live() for backend in self.agent.backends.values())):
                await self.sleep(1)
            self.state = 'updating'
            failed = False
            for candidate in candidates:
                name, _, source, _, installation = candidate
                detail = {'tool': name, 'source': source, 'installation': installation}
                try:
                    detail['state'] = await self._update(*candidate)
                    status = 'done'
                except UpdateError as error:
                    detail.update(state='error', reason=error.reason, code=error.code)
                    status = 'error'
                except Exception as error:
                    log.warning('обновление программы %s: %s', name, type(error).__name__)
                    detail.update(state='error', reason='internal')
                    status = 'error'
                if status == 'error':
                    log.info('обновление программы %s (%s): %s %s', name, source, detail['reason'], detail.get('code'))
                    failed = True
                self.details.append(detail)
                if self.results is not None:
                    if self.results.get(name) != 'error':
                        self.results[name] = status
            self.state = 'error' if failed else 'done'
        except asyncio.CancelledError:
            self.state = 'cancelled'
            raise

    async def _update(self, tool, target, source, package, installation=None):
        item = await asyncio.to_thread(inspect, tool)
        if installation:
            item = item.get('_installations', {}).get(installation, _missing(tool))
        if reason := core.software_preflight(item, source, package, TOOLS.get(tool)):
            raise UpdateError(reason)
        # Автообновление вне моста может опередить очередь.
        previous = item['version']
        backend = self.agent.backends.get(tool)
        if backend is not None:
            await backend.close()
        started = False
        if source in ('winget', 'store') or newer(target, previous):
            started = await install(item, target)
        if source == 'store':
            codex_rpc._store_cli.cache_clear()
        item = await self._read(tool, True)
        self.items[tool] = item
        updated = item.get('_installations', {}).get(installation, _missing(tool)) if installation else item
        if updated['version'] is None or newer(target or previous, updated['version']):
            raise UpdateError('verification')
        if tool == 'claude':
            self.agent.runner.cli_path = await asyncio.to_thread(cli.find_cli)
        if newer(updated['version'], previous):
            return 'updated'
        return 'pending' if started else 'current'

    async def close(self):
        if self.task is not None and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.state = 'cancelled'
