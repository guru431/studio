"""Версии локальных CLI и обновление штатным установщиком; адреса и команды задаёт только мост."""
import asyncio
import contextlib
import functools
import hashlib
import http.client
import json
import logging
import os
import platform
import plistlib
import re
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

from . import antigravity, cli, cli_paths, codex_rpc, deepseek_rpc, deepseek_settings, host, jobs, limits, opencode_rpc, pi_agent
from .errors import Refused

log = logging.getLogger(__name__)

TOOLS = {'codex': '@openai/codex', 'claude': '@anthropic-ai/claude-code', 'opencode': '@opencode/cli',
         'deepseek': deepseek_rpc.PACKAGE, 'antigravity': None, 'pi': pi_agent.PACKAGES[0]}
INSTALL_GUIDES = {
    'claude': 'https://code.claude.com/docs/en/overview#get-started',
    'codex': 'https://github.com/openai/codex#installing-and-running-codex-cli',
    'opencode': 'https://opencode.ai/docs/',
    'deepseek': 'https://www.deepseek.com/harness/en/',
    'antigravity': 'https://antigravity.google/docs/cli/getting-started/',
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
VERSION = re.compile(r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}')
INSTALLED_VERSION = re.compile(VERSION.pattern + r'(?:-[A-Za-z0-9][A-Za-z0-9.-]{0,48})?')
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


def version(value):
    if not isinstance(value, str) or len(value) > 128:
        return None
    match = re.search(r'(?<![\w.])v?(' + INSTALLED_VERSION.pattern + r')(?![\w.+-])', value)
    return match[1] if match else None


def newer(left, right):
    if not left or not right:
        return False
    def key(value):
        # Предварительные выпуски (`0.2.2-rc.5` < `0.2.2-rc.6` < `0.2.2`) сравниваются по полям, как в semver.
        core, _, pre = value.partition('-')
        fields = tuple((0, int(part), '') if part.isdigit() else (1, 0, part) for part in pre.split('.')) if pre else ()
        return (tuple(map(int, core.split('.'))), not bool(pre), fields)
    return key(left) > key(right)


def _python_version(value):
    if not isinstance(value, str):
        return None
    # PyPI нормализует предварительные версии: 0.2.2-rc.7 → 0.2.2rc7.
    normalized = re.sub(r'^(\d+\.\d+\.\d+)(a|b|rc)(\d+)$', r'\1-\2.\3', value)
    return normalized if INSTALLED_VERSION.fullmatch(normalized) else None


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


def _antigravity_release():
    arch = {'amd64': 'amd64', 'x86_64': 'amd64', 'arm64': 'arm64', 'aarch64': 'arm64'}.get(platform.machine().lower())
    if not arch:
        return None, None, {}
    system = 'darwin' if host.MACOS else 'linux' if host.LINUX else 'windows'
    data = _json(f"https://{limits.HOSTS['antigravity_releases']}/manifests/{system}_{arch}.json")
    if not isinstance(data, dict):
        raise ValueError('manifest')
    return system, arch, data


def _provision_antigravity(stop):
    """Ставим неизменённый CLI Google в каталог моста по локальному запросу владельца."""
    system, arch, data = _antigravity_release()
    release, address, checksum = (data.get(key) for key in ('version', 'url', 'sha512'))
    if not all(isinstance(field, str) for field in (release, address, checksum)) or not (
            VERSION.fullmatch(release) and re.fullmatch(r'[0-9a-f]{128}', checksum)):
        raise ValueError('manifest')
    platform_dir = f"{system}-{'x64' if arch == 'amd64' else 'arm'}"
    prefix = f"https://{limits.HOSTS['antigravity_download']}/antigravity-public/antigravity-cli/"
    file_arch = 'x64' if arch == 'amd64' else 'arm64'
    file_system = 'mac' if system == 'darwin' else system
    extension = '.exe' if system == 'windows' else '.tar.gz'
    suffix = f'/{platform_dir}/cli_{file_system}_{file_arch}{extension}'
    if not re.fullmatch(re.escape(prefix + release) + r'-[0-9]+' + re.escape(suffix), address):
        raise ValueError('download URL')

    cli = antigravity.managed_cli()
    host.private_dir(cli.parent, parents=True, exist_ok=True)
    maximum = 512 * 1024 * 1024  # agy 1.6.2 для Windows x64 занимает 318 МиБ.
    deadline = time.monotonic() + UPDATE_SEC
    with host.temporary_dir(cli.parent, 'install-') as temporary:
        stage = Path(temporary)
        candidate = stage / cli.name
        payload = candidate if system == 'windows' else stage / 'download.tar.gz'
        digest = hashlib.sha512()
        with urllib.request.build_opener(NoRedirect).open(address, timeout=15) as source, payload.open('xb') as out:
            while part := source.read(1024 * 1024):
                if stop.is_set():
                    raise InterruptedError()
                if out.tell() + len(part) > maximum or time.monotonic() >= deadline:
                    raise ValueError('download limit')
                out.write(part)
                digest.update(part)
        if digest.hexdigest() != checksum:
            raise ValueError('checksum')
        if system != 'windows':
            with tarfile.open(payload, 'r:gz') as package:
                member = package.getmember('antigravity')
                if not member.isfile() or not 0 < member.size <= maximum:
                    raise ValueError('archive')
                with package.extractfile(member) as source, candidate.open('xb') as out:
                    shutil.copyfileobj(source, out)
            candidate.chmod(0o755)
        if _capture_version([str(candidate), '--version']) != release:
            raise ValueError('version')
        if stop.is_set():
            raise InterruptedError()
        candidate.replace(cli)


def latest(tool, source, package=None):
    if tool == 'antigravity' and source == 'native':
        _, _, data = _antigravity_release()
        value = data.get('version')
        return value if isinstance(value, str) and VERSION.fullmatch(value) else None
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
        candidates = [v['version'] for v in releases
            if v.get('targetPlatform', 'universal') in ('universal', host.vscode_platform())
            and VERSION.fullmatch(v.get('version', ''))
            and not any(p.get('key') == 'Microsoft.VisualStudio.Code.PreRelease' and p.get('value') == 'true'
                        for p in v.get('properties', []))]
        return max(candidates, key=lambda v: tuple(map(int, v.split('.')))) if candidates else None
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


def _extension_id(tool, package):
    if tool == 'opencode' and package in OPENCODE_EXTENSIONS:
        return package
    if tool in EXTENSIONS:
        return EXTENSIONS[tool]
    raise ValueError('extension')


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


def _antigravity_desktops():
    if host.LINUX:
        return
    if host.MACOS:
        for app in (Path('/Applications/Antigravity.app'), Path.home() / 'Applications/Antigravity.app'):
            path = app / 'Contents/MacOS/Antigravity'
            if not path.is_file():
                continue
            try:
                with (app / 'Contents/Info.plist').open('rb') as stream:
                    installed = version(plistlib.load(stream).get('CFBundleShortVersionString'))
            except (OSError, ValueError, plistlib.InvalidFileException):
                installed = None
            yield path, installed
        return

    import winreg

    uninstall = r'Software\Microsoft\Windows\CurrentVersion\Uninstall'
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, uninstall) as registry:
                for index in range(winreg.QueryInfoKey(registry)[0]):
                    try:
                        with winreg.OpenKey(registry, winreg.EnumKey(registry, index)) as item:
                            name = winreg.QueryValueEx(item, 'DisplayName')[0]
                            if not re.fullmatch(r'Antigravity(?: IDE)?(?: [0-9][0-9.]*)?', str(name)):
                                continue
                            icon = winreg.QueryValueEx(item, 'DisplayIcon')[0]
                            path = Path(os.path.expandvars(str(icon).rsplit(',', 1)[0].strip('"')))
                            installed = version(winreg.QueryValueEx(item, 'DisplayVersion')[0])
                    except OSError:
                        continue
                    if path.name.lower() == 'antigravity.exe' and path.is_absolute() and path.is_file():
                        yield path, installed
        except OSError:
            continue


def _inspect_antigravity():
    paths = antigravity.find_clis()
    for path in paths:
        installed = _capture_version([str(path), '--version'])
        yield {**_missing('antigravity'), 'installed': True, 'version': installed, 'cli_version': installed,
               'reason': None if installed else 'check', '_path': path, '_self_update': True}, path == paths[0]
    for path, installed in _antigravity_desktops():
        yield {**_missing('antigravity'), 'installed': True, 'version': installed, 'source': 'desktop',
               'reason': 'manual', '_path': path, 'desktop': True}, False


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


def _installation_id(item):
    anchor = item.get('_anchor') or item.get('_prefix') or item['_path']
    key = f"{item['id']}:{item['source']}:{item.get('_package')}:{os.path.normcase(str(anchor))}"
    return hashlib.sha256(key.encode('utf-8', 'surrogatepass')).hexdigest()[:24]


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


def inspect(tool):
    """Инвентарь использует те же пути и порядок выбора, что и ходы."""
    rows = {}
    if tool in EDITORS:
        item = _editor(tool)
        if item['installed']:
            rows[_installation_id(item)] = item
        selected = None
    elif tool == 'deepseek':
        found = deepseek_rpc.find_installs()
        chosen = deepseek_rpc.choose(found, deepseek_settings.source(deepseek_settings.dsh_home()))
        selected = None
        for install in found:
            item = _inspect_deepseek_install(install)
            key = _installation_id(item)
            rows.setdefault(key, item)
            if install == chosen:
                selected = key
    elif tool in ('antigravity', 'pi'):
        selected = None
        for item, used in (_inspect_antigravity() if tool == 'antigravity' else _inspect_pi()):
            key = _installation_id(item)
            rows.setdefault(key, item)
            if used:
                selected = key
    else:
        module = {'claude': cli, 'codex': codex_rpc, 'opencode': opencode_rpc}[tool]
        paths = module.find_clis()
        selected = None
        for path in paths:
            item = _inspect_cli(tool, path)
            key = _installation_id(item)
            usable = tool != 'codex' or codex_rpc.usable(path)
            if key not in rows or usable and rows[key].get('reason') == 'unusable':
                rows[key] = item if usable else {**item, 'reason': item['reason'] or 'unusable'}
            if selected is None and usable:
                selected = key
        if tool == 'opencode':
            for item in _opencode_extensions():
                rows[_installation_id(item)] = item
    primary = rows.get(selected) or next((item for item in rows.values() if item.get('_package') not in OPENCODE_EXTENSIONS),
                                        _missing(tool))
    return {**primary, '_installations': {key: {**item, 'used': key == selected} for key, item in rows.items()}}


def command(item, target):
    """Ни shell, ни полученных с сервера адресов, пакетов или аргументов."""
    tool = item['id']
    env = dict(os.environ)
    if item['source'] in ('winget', 'store') and tool in WINGET and item.get('_manager') == (exe := _winget()) and exe:
        package, source = WINGET[tool]
        scope = ['--scope', item['_scope']] if tool in EDITORS and item.get('_scope') in ('user', 'machine') else []
        return [str(exe), 'upgrade', '--id', package, '--exact', '--source', source, *scope,
                '--disable-interactivity', '--silent'], env
    if tool not in PROGRAMS or not isinstance(target, str) or not (
            INSTALLED_VERSION if tool == 'deepseek' else VERSION).fullmatch(target):
        raise ValueError('target')
    if item['source'] == 'homebrew':
        package = item.get('_package')
        brew = item.get('_brew')
        if package not in HOMEBREW.get(tool, ()) or brew not in (
                Path('/opt/homebrew/bin/brew'), Path('/usr/local/bin/brew')):
            raise ValueError('manager')
        env['HOMEBREW_NO_INSTALL_CLEANUP'] = '1'
        return [str(brew), 'upgrade', '--cask', package], env
    if item['source'] == 'native' and tool in ('claude', 'codex', 'antigravity', 'pi') and item.get('reason') is None:
        if not item.get('_self_update'):
            raise ValueError('manager')
        if tool == 'pi':
            return [*map(str, item['_launch']), 'update', '--self', '--no-approve'], env
        return [str(item['_path']), 'update'], env
    if item['source'] == 'native' and tool == 'opencode':
        return [str(item['_path']), 'upgrade', target], env
    editor = _vscode(True) if item['source'] == 'vscode_insiders' else _vscode() if item['source'] == 'vscode' else None
    if editor:
        env['ELECTRON_RUN_AS_NODE'] = '1'
        extensions = ['--extensions-dir', str(item['_anchor'])] if item.get('_anchor') else []
        return [*editor, *extensions, '--install-extension', _extension_id(tool, item.get('_package')) + '@' + target,
                '--force'], env
    if item['source'] == 'npm' and item['_prefix'] is not None and (launcher := _npm()):
        package = item.get('_package', TOOLS[tool])
        if package not in PACKAGES[tool]:
            raise ValueError('package')
        flags = ['--ignore-scripts'] if tool == 'pi' else []
        return [*launcher, 'install', '--global', '--prefix', str(item['_prefix']),
                package + '@' + target, '--registry=' + NPM, '--no-audit', '--no-fund', *flags], env
    if tool == 'deepseek' and item['source'] == 'python' and item.get('_package') in PYTHON_PACKAGES:
        python = item.get('_manager')
        if python and python.is_file() and (python.parent.parent / 'pyvenv.cfg').is_file():
            return [str(python), '-m', 'pip', '--isolated', 'install', '--upgrade', '--index-url',
                    f"https://{limits.HOSTS['pypi']}/simple", item['_package'] + '==' + target], env
    raise ValueError('manager')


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
        if source in ('winget', 'store'):
            item.update(latest=None, update_available=False,
                        can_update=bool(item.get('_manager') and item['version'] and item['reason'] in (None, 'unusable')))
            return item
        if item['reason'] in ('not_installed', 'manual', 'unusable'):
            item.update(latest=None, update_available=False, can_update=False)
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
        def public(item):
            data = {k: v for k, v in item.items() if not k.startswith('_')}
            if local and item.get('_path'):
                data['path'] = str(item['_path'])
                if item['id'] == 'antigravity' and item['_path'] == antigravity.managed_cli():
                    data['managed'] = True
            return data
        return {'items': [{**public(item), **({'installations': [dict(public(variant), installation=key)
                    for key, variant in item['_installations'].items()]} if item.get('_installations') else {})}
                    for item in self.items.values()],
                'update': {'tool': self.tool, 'state': self.state,
                           **({'installation': self.installation} if self.installation else {}),
                           **({'details': list(self.details)} if self.details else {}),
                           **({'results': dict(self.results)} if self.results is not None else {})}}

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

    def _require_idle(self):
        if (self.busy or self.task is not None and not self.task.done() or self.agent.local_exit_pending
                or self.lock.locked() or self.agent.updater is not None and self.agent.updater.busy):
            raise Refused('busy')

    def start_antigravity_install(self):
        self._require_idle()
        self._queue('antigravity', None, [('antigravity', None, 'native', None, None)], provision=True)

    def start(self, tool, installation=None):
        self._require_idle()
        if installation is not None and (tool == 'all' or not isinstance(installation, str)
                                         or not INSTALLATION.fullmatch(installation)):
            raise Refused('invalid')
        candidates = []
        for name in TOOLS if tool == 'all' else (tool,):
            item = self.items.get(name, {})
            variants = item.get('_installations', {})
            if tool == 'all' and variants:
                selected = variants.items()
            elif installation:
                selected = [(installation, variants.get(installation, {}))]
            else:
                key = _installation_id(item) if variants else None
                selected = [(key, item)]
            for key, candidate in selected:
                if candidate.get('can_update'):
                    candidates.append((name, candidate['latest'], candidate['source'],
                                       candidate.get('_package', TOOLS.get(name)), key))
        if not candidates:
            raise Refused('unsupported', 'Сначала проверьте доступные обновления программ')
        self._queue(tool, installation, candidates)
        return self.snapshot()

    def _queue(self, tool, installation, candidates, *, provision=False):
        self.tool, self.state = tool, 'waiting'
        self.installation = installation
        self.results = {} if tool == 'all' else None
        self.details = []
        self.task = asyncio.create_task(self._run(candidates, provision=provision))

    def cancel(self):
        if self.state == 'waiting':
            self.task.cancel()
            self.state = 'cancelled'
        return self.snapshot()

    async def _run(self, candidates, *, provision=False):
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
                    detail['state'] = await self._install_antigravity() if provision else await self._update(*candidate)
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

    async def _install_antigravity(self):
        stop = threading.Event()
        task = asyncio.create_task(asyncio.to_thread(_provision_antigravity, stop))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            stop.set()
            await asyncio.gather(task, return_exceptions=True)
            raise
        except (OSError, ValueError, KeyError, tarfile.TarError) as error:
            raise UpdateError('verification') from error
        if backend := self.agent.backends.get('antigravity'):
            await backend.close()
        self.items['antigravity'] = await self._read('antigravity', True)
        return 'updated'

    async def _update(self, tool, target, source, package, installation=None):
        item = await asyncio.to_thread(inspect, tool)
        if installation:
            item = item.get('_installations', {}).get(installation, _missing(tool))
        unusable_store = source == 'store' and item['reason'] == 'unusable'
        if (not item['installed'] or item['reason'] and not unusable_store or item['source'] != source
                or item.get('_package', TOOLS.get(tool)) != package or item['version'] is None):
            reason = item['reason'] if item['reason'] in ('license', 'manager') else 'installation'
            raise UpdateError(reason)
        # Автообновление вне моста может опередить очередь.
        previous = item['version']
        if tool == 'antigravity' and item['_path'] == antigravity.managed_cli() and newer(target, previous):
            return await self._install_antigravity()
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
