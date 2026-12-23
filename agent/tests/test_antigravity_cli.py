"""Привязка к бинарнику из комплекта и вход из локального окна."""
import asyncio
import hashlib
import io
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from studio_agent import antigravity, antigravity_cli, software, store


@pytest.fixture
def component(home, monkeypatch):
    binary = b'fixture-CLI'
    monkeypatch.setattr(antigravity_cli.host, 'MACOS', False)
    monkeypatch.setattr(antigravity_cli.host, 'LINUX', False)
    monkeypatch.setattr(antigravity_cli, 'SIZE', len(binary))
    monkeypatch.setattr(antigravity_cli, 'SHA256', hashlib.sha256(binary).hexdigest())
    return home / 'antigravity-cli' / 'agy.exe', binary


def test_runner_uses_only_verified_component_and_ignores_path(home, component, monkeypatch):
    path, binary = component
    external = home / 'agy.exe'
    external.write_bytes(binary)
    monkeypatch.setenv('PATH', str(home))
    runner = antigravity.AntigravityRunner(lambda _: None, home=home)
    assert runner.find_acp() is None
    assert 'antigravity' not in software.PROGRAMS
    path.parent.mkdir()
    path.write_bytes(binary[::-1])
    assert runner.find_acp() is None
    # Как в restore, заменяем файл целиком. Две записи той же длины поверх одного
    # файла на Windows могут иметь одинаковые времена и неотличимы для кэша.
    replacement = path.with_name("pending.exe")
    replacement.write_bytes(binary)
    replacement.replace(path)
    assert runner.find_acp() == path
    replacement.write_bytes(binary[::-1])
    replacement.replace(path)
    assert runner.find_acp() is None
    path.unlink()
    assert runner.find_acp() is None


async def test_component_for_zip_update_requires_device_key_and_matching_digest(home, component, monkeypatch):
    path, binary = component
    downloaded = []

    def open_component(request, timeout):
        assert request.full_url == 'https://studio.example.com/api/agent/package?platform=antigravity'
        assert request.get_header('Authorization') == 'Bearer device'
        downloaded.append(request.full_url)
        return io.BytesIO(binary if len(downloaded) == 2 else binary[::-1])

    monkeypatch.setattr(antigravity_cli.updater.urllib.request, 'build_opener',
                        lambda handler: SimpleNamespace(open=open_component))
    monkeypatch.setattr(store, 'load_key', lambda h: None)
    assert await antigravity_cli.ensure(home) is None and not downloaded
    monkeypatch.setattr(store, 'load_key', lambda h: 'device')
    with pytest.raises(ValueError, match='checksum'):
        await antigravity_cli.ensure(home)
    assert not list(path.parent.iterdir())
    assert await antigravity_cli.ensure(home) == path and path.read_bytes() == binary


async def test_sign_in_and_status_use_same_local_binary_without_cli_output(component, monkeypatch):
    path, _ = component
    monkeypatch.setenv('AGY_CLI_DISABLE_AUTO_UPDATE', 'false')
    child = SimpleNamespace(wait=AsyncMock(return_value=0), returncode=0)
    spawn = AsyncMock(return_value=child)
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
    assert await antigravity_cli.login(path, interactive=True)
    assert await antigravity_cli.login(path)
    assert os.environ['AGY_CLI_DISABLE_AUTO_UPDATE'] == 'false'
    assert [call.args for call in spawn.await_args_list] == [(str(path), 'login'), (str(path), 'login', '--status')]
    for call in spawn.await_args_list:
        assert call.kwargs['cwd'] == str(path.parent)
        assert call.kwargs['env']['AGY_CLI_DISABLE_AUTO_UPDATE'] == 'true'
        assert call.kwargs['env']['STUDIO_AGENT_HOME'] == os.environ['STUDIO_AGENT_HOME']
        assert all(call.kwargs[k] == subprocess.DEVNULL for k in ('stdin', 'stdout', 'stderr'))


async def test_acp_and_session_cleanup_disable_cli_auto_update(home, component, monkeypatch):
    path, binary = component
    path.parent.mkdir()
    path.write_bytes(binary)
    runner = antigravity.AntigravityRunner(lambda _: None, home=home)
    monkeypatch.setattr(antigravity.acp.Client, 'connect', AsyncMock())
    rpc = await runner._connect(home)
    assert rpc.env['AGY_CLI_DISABLE_AUTO_UPDATE'] == 'true'

    runner.aliases.put(home, 'chat', '11111111-2222-4333-8444-555555555555')
    runner._row = AsyncMock(side_effect=[{}, None])
    run = Mock(return_value=SimpleNamespace(returncode=0))
    monkeypatch.setattr(subprocess, 'run', run)
    await runner.delete_chat(home, 'chat')
    assert run.call_args.kwargs['env']['AGY_CLI_DISABLE_AUTO_UPDATE'] == 'true'


async def test_lost_login_clears_catalog_without_opening_an_acp_session(home, monkeypatch):
    runner = antigravity.AntigravityRunner(lambda _: None, home=home, find_cli=lambda: home / 'agy.exe')
    runner.catalog = {'models': [{'id': 'old'}], 'efforts': ['high']}
    runner.models, runner.efforts = runner.catalog['models'], runner.catalog['efforts']
    monkeypatch.setattr(antigravity_cli, 'login', AsyncMock(return_value=False))
    monkeypatch.setattr(runner, '_connect', AsyncMock())
    assert not await runner.probe(home)
    runner._connect.assert_not_awaited()
    assert runner.unavailable == 'login' and runner.catalog is None
    assert runner.models == [] and runner.efforts == []
