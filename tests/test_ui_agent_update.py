"""Версия и обновление в панели на телефоне и компьютере."""
import zipfile

import httpx
import pytest

import agents
import bridge
from fake_bridge import FakeMachine
from test_ui_browser import READY, browser, code_online, go, live, problems, signin
from test_ui_desktop import desktop_browser
from test_ui_webkit import webkit

pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]


@pytest.fixture
def update_zip(tmp_path, monkeypatch):
    path = tmp_path / 'studio-agent.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('studio_agent/__init__.py', 'VERSION = "0.10.1"\n')
    monkeypatch.setattr(agents, 'AGENT_ZIP', path)
    setup = tmp_path / 'studio-agent-setup.exe'
    setup.write_bytes(b'MZ-test-installer')
    monkeypatch.setattr(agents, 'AGENT_SETUP', setup)


def machine_for_update():
    machine = FakeMachine({'alpha': {}})
    machine.agent_version, machine.agent_update = '0.10.0', True
    return machine


@pytest.mark.parametrize('width', [320, 1280])
def test_update_shows_running_version_waits_and_observes_new_version(browser, live, update_zip, width, tmp_path):
    login = f'agent-update-{width}'
    live.add_user(login)
    machine = machine_for_update()
    aid, server = code_online(live, login, machine, name='Компьютер с очень длинным именем')
    row = f'#code-agents li[data-id="{aid}"]'
    original = machine._op_agent_update_status
    polls = []

    def progress(req, events):
        polls.append(req['op'])
        if len(polls) == 2:
            machine.update_state = 'waiting'
        elif len(polls) >= 3:
            machine.update_state = 'restarting'
            bridge.LINKS[aid].hello['agent_version'] = '0.10.1'
        return original(req, events)

    machine._op_agent_update_status = progress
    geometry = f'''(() => {{
      const row = document.querySelector('{row}'), panel = row.getBoundingClientRect(),
        controls = ['.code-agent-version', '.code-agent-update', '.code-agent-info', '.code-agent-desktop']
          .map(selector => row.querySelector(selector).getBoundingClientRect());
      return controls.every((bounds, i) => bounds.width > 0 && bounds.right <= panel.right + 1
          && (!i || controls[i - 1].right <= bounds.left && Math.abs(controls[0].y + controls[0].height / 2 - bounds.y - bounds.height / 2) < 1))
        && document.documentElement.scrollWidth <= innerWidth;
    }})()'''
    try:
        result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), *go('code'),
            ('wait', "!!document.querySelector('#code-projects li')"),
            ('eval', 'overscroll', """['html', '.code-panel-agents', '.code-panel-body']
              .map(selector => getComputedStyle(document.querySelector(selector)).overscrollBehavior)"""),
            ('eval', 'before', f"document.querySelector('{row} .code-agent-version').textContent"),
            ('eval', 'available', f"document.querySelector('{row} .code-agent-update').title"),
            ('eval', 'noNote', f"document.querySelector('{row} .code-agent-update-status') === null"),
            ('eval', 'geometry', geometry), ('screenshot', str(tmp_path / f'computer-row-{width}.png')),
            ('click', row + ' .code-agent-update'),
            ('wait', f"document.querySelector('{row} .code-agent-update-status')?.textContent.includes('Ждём')"),
            ('eval', 'disabled', f"document.querySelector('{row} .code-agent-update').disabled"),
            ('wait', f"document.querySelector('{row} .code-agent-version').textContent === '0.10.1'"),
            ('eval', 'complete', f"document.querySelector('{row} .code-agent-update-status') === null"),
            ('eval', 'installer', f"document.querySelector('{row} .code-agent-update').getAttribute('download')"),
            ('click', row + ' .code-agent-update'),
            ('eval', 'current', f"document.querySelector('{row} .code-agent-update-status')?.textContent")],
            width=width, mobile=width == 320)
    finally:
        server.stop()
    assert not result.get('failed'), result
    assert result['values'] == {'go': '#/code', 'overscroll': ['none' if width == 320 else 'auto'] * 3,
                                'before': '0.10.0', 'geometry': True, 'disabled': True,
                                'available': 'Обновить мост до 0.10.1', 'noNote': True,
                                'complete': True, 'installer': None,
                                'current': 'Уже установлена последняя версия моста'}
    assert [req['op'] for req in machine.requests].count('agent_update') == 1
    assert not problems(result), problems(result)


def test_computer_split_snaps_to_rows_and_offline_offers_download(desktop_browser, live, update_zip):
    login = f"agent-split-{desktop_browser.browser_type.name}"
    live.add_user(login)
    servers = []
    try:
        for n in range(5):
            _, server = code_online(live, login, machine_for_update(), name=f"Компьютер {n}")
            servers.append(server)
        offline_aid, server = code_online(live, login, machine_for_update(), name="Последний компьютер")
        server.stop()
        signed = httpx.post(live.url + "/login", data={"login": login, "password": "password-123"})
        cookie = "; ".join(f"{key}={value}" for key, value in signed.cookies.items())
        with desktop_browser.new_context(viewport={"width": 1280, "height": 850},
                                         extra_http_headers={"Cookie": cookie}) as context:
            if desktop_browser.browser_type.name == "firefox":
                context.add_cookies([{"name": key, "value": value, "url": live.url, "secure": True,
                                      "httpOnly": True, "sameSite": "Lax"} for key, value in signed.cookies.items()])
            page = context.new_page()
            page.goto(live.url + "/#/code")
            offline = page.locator(f'#code-agents li[data-id="{offline_aid}"] a.code-agent-update')
            offline.wait_for(state="attached")
            assert offline.get_attribute("download") == "studio-agent-setup.exe"
            assert offline.locator("svg path").get_attribute("d") == "M12 4v11m-5-5 5 5 5-5M5 20h14"
            grip = page.get_by_role("separator", name="Высота списка компьютеров")
            pane = page.locator(".code-panel-agents")
            grip.focus()
            grip.press("End")
            assert grip.get_attribute("aria-valuenow") == "6"
            position = grip.bounding_box()
            target = page.locator("#code-agents li").nth(1).bounding_box()
            padding = pane.evaluate("e => parseFloat(getComputedStyle(e).paddingBottom)")
            x = position["x"] + position["width"] / 2
            page.mouse.move(x, position["y"] + 5)
            page.mouse.down()
            page.mouse.move(x, target["y"] + target["height"] + padding + 5)
            page.mouse.up()
            assert grip.get_attribute("aria-valuenow") == "2"
            assert pane.evaluate("e => e.scrollHeight > e.clientHeight")
            gap = pane.bounding_box()["y"] + pane.bounding_box()["height"] - (target["y"] + target["height"])
            assert abs(gap - padding - 1) <= 1
            page.reload()
            page.locator('.code-panel-split[aria-valuenow="2"]').wait_for()
            assert grip.get_attribute("aria-valuenow") == "2"
    finally:
        for server in servers:
            server.stop()


#: опрос списка компьютеров (code-panel.js: 30 с) — коротко; window.agentReads — сколько раз прочитан список
FAST_AGENT_POLL = """(() => { const delay = window.setTimeout; window.agentReads = 0;
  window.setTimeout = (fn, ms, ...args) => delay(fn, ms === 30000 ? 150 : ms, ...args);
  const real = window.fetch;
  window.fetch = (u, o) => { if (String(u).split('?')[0].endsWith('/api/agents')) window.agentReads++; return real(u, o); };
})();"""


@pytest.mark.parametrize('width', [320, 1280])
def test_device_order_keeps_project_and_survives_poll_and_reload(desktop_browser, live, width, tmp_path):
    engine = desktop_browser.browser_type.name
    login = f'device-order-{engine}-{width}'
    live.add_user(login)
    servers = []
    try:
        def connect(name, machine=None):
            aid, server = code_online(live, login, machine or machine_for_update(), name=name)
            servers.append(server)
            return aid

        phone = machine_for_update()
        phone.platform = 'android'
        one = connect('Рабочий компьютер')
        two = connect('Телефон', phone)
        three = connect('Ноутбук с длинным названием')
        servers.pop().stop()
        signed = httpx.post(live.url + '/login', data={'login': login, 'password': 'password-123'})
        cookie = '; '.join(f'{key}={value}' for key, value in signed.cookies.items())
        with desktop_browser.new_context(viewport={'width': width, 'height': 850}, has_touch=width == 320,
                is_mobile=width == 320 and engine != 'firefox', extra_http_headers={'Cookie': cookie}) as context:
            if engine == 'firefox':
                context.add_cookies([{'name': k, 'value': v, 'url': live.url, 'secure': True, 'httpOnly': True}
                                     for k, v in signed.cookies.items()])
            page = context.new_page()
            page.set_default_timeout(5000)
            page.add_init_script(FAST_AGENT_POLL)
            page.goto(live.url + '/#/code')
            page.locator('#code-projects li').first.wait_for()
            rows = page.locator('#code-agents li[data-id]')
            def order():
                return rows.evaluate_all('rs => rs.map(r => Number(r.dataset.id))')

            def device(aid):
                return page.locator(f'#code-agents li[data-id="{aid}"] .code-agent')

            def action(node):
                node.tap() if width == 320 else node.click()

            assert order() == [one, two, three]
            page.evaluate("window.original = document.querySelector('#code-projects')")
            device(two).press('Shift+ArrowUp')
            assert order() == [two, one, three]
            assert device(two).evaluate('n => n === document.activeElement')
            toggle = page.locator('#code-agent-order')
            assert page.locator('.code-panel-divider').evaluate("""d => {
                const r = d.getBoundingClientRect();
                return r.height <= (matchMedia('(pointer: coarse)').matches ? 30 : 22)
                  && [...d.children].every(c => c.scrollHeight <= c.clientHeight + 1);
            }""")
            action(toggle)
            assert rows.first.locator('.code-agent-up').is_disabled()
            assert rows.last.locator('.code-agent-down').is_disabled()
            assert rows.evaluate_all("""rs => rs.every(r => {
                const controls = [...r.querySelectorAll('button')].map(b => b.getBoundingClientRect());
                return r.scrollWidth <= r.clientWidth && controls.every((b, i) => b.width > 0
                  && (!i || controls[i-1].right <= b.left + 1));
            })""")
            page.locator('#code-panel').screenshot(path=str(tmp_path / f'device-order-{engine}-{width}.png'))
            assert rows.last.locator('.code-agent-up').evaluate("""button => {
                const r = button.getBoundingClientRect();
                return [3, r.width / 2, r.width - 3].every(x =>
                  button.contains(document.elementFromPoint(r.left + x, r.top + r.height / 2)));
            }""")
            action(rows.last.locator('.code-agent-up'))
            assert order() == [two, three, one]
            action(toggle)
            if width == 1280:
                device(three).drag_to(device(two))
            else:
                device(two).press('Shift+ArrowDown')
            assert order() == [three, two, one]
            assert device(one).get_attribute('aria-current') == 'true'
            assert not any(req['op'] == 'open' for req in phone.requests)
            assert page.evaluate("window.original === document.querySelector('#code-projects')")
            fourth = connect('Новое устройство')
            page.locator(f'#code-agents li[data-id="{fourth}"]').wait_for()
            assert order() == [three, two, one, fourth]
            page.reload()
            toggle.wait_for()
            assert order() == [three, two, one, fourth]
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    finally:
        for server in servers:
            server.stop()


def test_computer_list_poll_keeps_keyboard_focus(browser, live, update_zip):
    """Опрос раз в 30 с не перестраивает неизменный список: фокус на «Сведениях» остаётся на том же узле."""
    login = 'agent-list-focus'
    live.add_user(login)
    aid, server = code_online(live, login, machine_for_update())
    info = f'#code-agents li[data-id="{aid}"] .code-agent-info'
    try:
        result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), *go('code'),
            ('wait', "!!document.querySelector('#code-projects li')"),
            ('eval', 'focus', f"window.focused = document.querySelector('{info}'); window.focused.focus();"
                              " window.reads = window.agentReads; true"),
            ('wait', 'window.agentReads >= window.reads + 3'),
            ('eval', 'kept', "document.activeElement === window.focused && window.focused.isConnected")],
            init=FAST_AGENT_POLL)
    finally:
        server.stop()
    assert not result.get('failed'), result
    assert result['values']['kept'] is True, result['values']
    assert not problems(result), problems(result)


def test_waiting_update_names_what_holds_it_and_can_be_cancelled(browser, live, update_zip):
    login = 'agent-update-cancel'
    live.add_user(login)
    machine = machine_for_update()
    machine.agent_update_cancel = True
    original = machine._op_agent_update

    def waiting(req, events):
        original(req, events)
        machine.update_state = 'waiting'
        machine.update_holds = {'tasks': 2, 'asking': 1, 'desktop': False, 'requests': 0}
        return machine._op_agent_update_status(req, events)

    machine._op_agent_update = waiting
    aid, server = code_online(live, login, machine)
    row = f'#code-agents li[data-id="{aid}"]'
    try:
        result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), *go('code'),
            ('wait', "!!document.querySelector('#code-projects li')"), ('click', row + ' .code-agent-update'),
            ('wait', f"document.querySelector('{row} .code-agent-update-status')?.textContent.includes('идёт заданий: 2')"),
            ('eval', 'words', f"document.querySelector('{row} .code-agent-update-status [role=status]').textContent"),
            ('click', row + ' .code-agent-update-cancel'),
            ('wait', f"document.querySelector('{row} .code-agent-update-status') === null"),
            ('eval', 'enabled', f"!document.querySelector('{row} .code-agent-update').disabled")])
    finally:
        server.stop()
    assert not result.get('failed'), result
    assert result['values']['words'] == 'Ждём завершения — идёт заданий: 2, ждут вашего ответа: 1'
    assert result['values']['enabled'] and machine.update_state == 'idle'
    assert [req['op'] for req in machine.requests].count('agent_update_cancel') == 1
    assert not problems(result), problems(result)


def test_update_continues_after_pin_and_failure_can_be_retried(browser, live, update_zip):
    login = 'agent-update-pin'
    live.add_user(login)
    machine = machine_for_update()
    machine.pin = '2468'
    original = machine._op_agent_update

    def fail(req, events):
        original(req, events)
        machine.update_state = 'failed'
        return {'state': 'failed', 'version': '0.10.1'}

    machine._op_agent_update = fail
    aid, server = code_online(live, login, machine)
    try:
        result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), *go('code'),
            ('wait', "!!document.querySelector('#code-pin-input')"), ('click', '.code-agent-update'),
            ('wait', "document.querySelector('.code-agent-update-status')?.textContent.includes('Введите PIN')"),
            ('type', '#code-pin-input', '2468'), ('click', '#code-pin-open'),
            ('wait', "document.querySelector('.code-agent-update-status')?.textContent.includes('Не удалось')"),
            ('eval', 'retry', "!document.querySelector('.code-agent-update').disabled")])
    finally:
        server.stop()
    assert not result.get('failed'), result
    assert result['values']['retry']
    assert [req['op'] for req in machine.requests].count('agent_update') == 1


@pytest.mark.parametrize('width', [320, 393])
def test_agent_update_geometry_and_old_agent_in_webkit(webkit, live, update_zip, width):
    login = f'agent-update-webkit-{width}'
    live.add_user(login)
    machine = machine_for_update()
    aid, server = code_online(live, login, machine, name='Очень длинное имя компьютера')
    old = FakeMachine({'demo': {}})
    old_aid, old_server = code_online(live, login, old, name='Старый агент')
    signed = httpx.post(live.url + '/login', data={'login': login, 'password': 'password-123'})
    cookie = '; '.join(f'{key}={value}' for key, value in signed.cookies.items())
    try:
        with webkit.new_context(viewport={'width': width, 'height': 852}, is_mobile=True, has_touch=True,
                                extra_http_headers={'Cookie': cookie}) as context:
            page = context.new_page()
            page.set_default_timeout(10000)
            page.goto(live.url + '/#/code')
            row = page.locator(f'#code-agents li[data-id="{aid}"]')
            row.locator('.code-agent-version').wait_for()
            assert row.locator('.code-agent-version').inner_text() == '0.10.0'
            version, button, bounds = [row.locator(selector).bounding_box() for selector in
                                       ('.code-agent-version', '.code-agent-update', '.code-agent')]
            assert version['x'] + version['width'] <= button['x']
            assert button['x'] + button['width'] <= width
            assert version['y'] >= bounds['y']
            assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
            old_row = page.locator(f'#code-agents li[data-id="{old_aid}"]')
            assert old_row.locator('.code-agent-version').inner_text() == '—'
            assert old_row.locator('.code-agent-update').evaluate('e => e.tagName') == 'A'
            assert old_row.locator('.code-agent-update-status').count() == 0
            assert '0.10.1' in old_row.locator('.code-agent-update').get_attribute('title')
            assert old_row.locator('.code-agent-update').get_attribute('href') == '/api/agent/download'
            assert old_row.locator('.code-agent-update').get_attribute('download') == 'studio-agent-setup.exe'
            with page.expect_download() as downloaded:
                old_row.locator('.code-agent-update').tap()
            assert downloaded.value.suggested_filename == 'studio-agent-setup.exe'
            assert downloaded.value.failure() is None
            row.locator('.code-agent-update').tap()
            page.wait_for_function("document.querySelector('.code-agent-update-status')?.textContent.includes('Скачивание')")
            assert row.locator('.code-agent-update').is_disabled()
    finally:
        server.stop()
        old_server.stop()
