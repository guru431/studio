import pytest

from studio_agent import host, linux_terminal as terminal
from test_agent import make, opened, req


async def test_one_local_terminal_grant_is_bound_to_owner_and_dies_on_link_loss(home, tmp_path, monkeypatch):
    from unittest.mock import Mock
    from test_agent import Clock, PinStore
    monkeypatch.setattr(host, "platform_id", lambda: "linux")
    clock = Clock()
    PinStore(home).set_pin("2468")
    agent = make(home, tmp_path, clock=clock)
    create = Mock()
    create.return_value.exchange.return_value = (b"ok", False)
    monkeypatch.setattr(terminal, "Pty", create)
    frame = dict(action="start", control="a" * 32, rows=24, cols=80, data="", seq=0)

    async def send(**changes):
        return (await agent.handle(req("terminal_io", **(frame | changes))))[0]

    assert agent.hello()["bridge_terminal"]
    assert (await send())["code"] == "closed"
    await agent.handle(req("open", pin="2468"))
    assert (await send())["code"] == "unsupported"
    agent.console.allow(True)
    assert (await send(shared_projects=["a" * 16]))["code"] == "closed"
    assert (await send(cols=0))["code"] == "invalid"
    assert (await send())["data"] == {"seq": 0, "data": "b2s=", "done": False}
    assert (await send(action="io", control="b" * 32, seq=1))["code"] == "gone"
    assert (await send(action="io", seq=1, data="YQ=="))["ok"]
    assert (await send(action="io", seq=1, data="YQ=="))["code"] == "conflict"
    assert create.return_value.exchange.call_count == 2
    agent.new_link(reconnect=True)
    create.return_value.close.assert_called_once()
    assert not (await send())["ok"]
    agent.console.allow(True)
    clock.t += 121
    assert not (await send())["ok"]


@pytest.mark.parametrize("port", [0, 65536, 99999])
def test_console_port_has_localized_error(port):
    with pytest.raises(ValueError, match="Недопустимый порт веб-консоли"):
        terminal.addresses(dict(host="", user="", port=22, web_url=f"https://example.org:{port}"))


async def test_terminal_settings_are_local_and_session_scoped(home, tmp_path, monkeypatch):
    monkeypatch.setattr(host, 'platform_id', lambda: 'linux')
    agent = make(home, tmp_path)
    assert agent.hello()['terminal'] and 'ssh_uri' not in agent.hello()
    assert (await agent.handle(req('terminal_info')))[0]['code'] == 'closed'
    await opened(agent)
    assert (await agent.handle(req('terminal_info')))[0]['data'] == {'ssh_uri': None, 'web_url': None}
    terminal.save(home, dict(host='2001:db8::1', port=2200, user='operator', web_url=''))
    assert (await agent.handle(req('terminal_info')))[0]['data']['ssh_uri'] == 'ssh://operator@[2001:db8::1]:2200'
    assert (await agent.handle(req('terminal_info', shared_projects=['a' * 16])))[0]['code'] == 'closed'
    with pytest.raises(ValueError):
        terminal.save(home, dict(host='-oProxyCommand', port=22, user='', web_url=''))
    assert terminal.load(home)['port'] == 2200
    (home / 'terminal.json').write_text('{"bad": true}', encoding='utf-8')
    assert (await agent.handle(req('terminal_info')))[0]['code'] == 'invalid'


@pytest.mark.parametrize('bad', [b'{', b'\xff'])
def test_invalid_terminal_file_explains_how_to_fix_it(home, bad):
    (home / 'terminal.json').write_bytes(bad)
    with pytest.raises(ValueError, match='Проверьте настройки терминала'):
        terminal.load(home)
