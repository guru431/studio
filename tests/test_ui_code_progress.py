"""Хронология, команды, правки и восстановление живого хода в трёх браузерах."""

import json
import httpx
import pytest

from fake_bridge import FakeMachine, T0, pid
from test_codex import CATALOG
from test_ui_browser import CODE_CHAT_A, code_online, code_session, live
from test_ui_desktop import desktop_browser

pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]
PATCH = "diff --git a/src/a.py b/src/a.py\n--- a/src/a.py\n+++ b/src/a.py\n@@ -1 +1,2 @@\n-old = 1\n+new = 2\n+extra = 3\n"
CHILD = "01999999-2222-7333-8444-888888888888"


def test_selecting_own_message_keeps_mobile_chat_in_place(desktop_browser, live):
    engine = desktop_browser.browser_type.name
    login = f'mobile-selection-{engine}'
    live.add_user(login)
    words = 'Проверь последние изменения в проекте и запусти проверки'
    session = code_session('Выделение сообщения', messages=[{'id': 'user', 'role': 'user', 'text': words, 'time': T0}])
    session['engine'] = 'codex'
    machine = FakeMachine({'alpha': {'files': {}, 'chats': {CODE_CHAT_A: session}}})
    machine.codex = CATALOG
    aid, channel = code_online(live, login, machine)
    signed = httpx.post(live.url + '/login', data={'login': login, 'password': 'password-123'})
    cookie = '; '.join(f'{key}={value}' for key, value in signed.cookies.items())
    try:
        with desktop_browser.new_context(viewport={'width': 393, 'height': 850},
                                         is_mobile=engine != 'firefox', has_touch=True,
                                         extra_http_headers={'Cookie': cookie}) as context:
            if engine == 'firefox':
                context.add_cookies([{'name': key, 'value': value, 'url': live.url, 'secure': True,
                    'httpOnly': True, 'sameSite': 'Lax'} for key, value in signed.cookies.items()])
            context.add_init_script("localStorage.setItem('studio-ui-scale', '75'); localStorage.setItem('studio-font-size', '150');")
            page = context.new_page()
            page.goto(f'{live.url}/#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
            message = page.locator('#code-chat[data-loaded="1"] .code-user-text')
            message.wait_for()
            measure = """() => ({ viewport: [innerWidth, innerHeight, visualViewport.width, visualViewport.scale],
              boxes: ['#view', '.code-top', '#code-chat-scroll', '#code-composer']
                .map(selector => document.querySelector(selector).getBoundingClientRect().toJSON()) })"""
            before = page.evaluate(measure)
            message.evaluate("""node => {
              const selection = getSelection(); selection.removeAllRanges();
              const range = document.createRange(); range.selectNodeContents(node); selection.addRange(range);
            }""")
            quote = page.locator('#quote-float')
            quote.wait_for()
            assert page.evaluate(measure) == before
            assert page.evaluate('getSelection().toString()') == words
            assert quote.evaluate("""node => {
              const {right, bottom, left, top} = node.getBoundingClientRect();
              return left >= 0 && top >= 0 && right <= visualViewport.width && bottom <= visualViewport.height;
            }""")
            quote.click()
            assert words in page.locator('#code-quote').inner_text()
    finally:
        channel.stop()


@pytest.mark.parametrize('width', [320, 1280])
def test_long_completed_timeline_keeps_all_text_and_toggles_commands(desktop_browser, live, width, tmp_path):
    login = f'long-timeline-{desktop_browser.browser_type.name}-{width}'
    live.add_user(login)
    session = code_session('Длинный ответ', messages=[])
    session['engine'] = 'codex'
    machine = FakeMachine({'alpha': {'files': {}, 'chats': {CODE_CHAT_A: session}}})
    machine.codex = CATALOG
    expected = [f'Пояснение {index} 🛠' for index in range(7)]
    powershell = r'C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe'
    long_argument = '"' + 'x' * 320 + '"'
    commands = [powershell + ' -NoProfile -Command Get-Date',
                f'& "{powershell}" -NoProfile -Command Get-Date',
                f'{json.dumps(powershell)} -Command {long_argument}',
                'pytest tests/очень_длинное_название_проверки.py ' * 20,
                f'"{powershell}" -File script.ps1 -Command Get-Date']
    edited_path = 'src/' + 'very-long-directory/' * 45 + 'a.py'
    search_query = ('sqlite query planner ' * 45).strip()
    machine.script = []
    for index, value in enumerate(expected):
        tool, inputs = {
            3: ('Edit', {'file_path': edited_path}),
            4: ('WebSearch', {'query': search_query}),
            6: ('Shell', {'command': commands[4]}),
        }.get(index, ('Shell', {'command': commands[min(index, 3)]}))
        machine.script.extend([
            {'k': 'text', 'text': value, 'block': f'text-{index}'},
            {'k': 'step', 'id': f'cmd-{index}', 'tool': tool, 'input': inputs},
            {'k': 'result', 'id': f'cmd-{index}', 'text': 'passed', 'status': 'completed',
             'duration_ms': 1220, **({'exit_code': 0} if tool == 'Shell' else {})},
        ])
    machine.script.extend([{'k': 'text', 'text': 'Все проверки завершены', 'block': 'final'},
                           {'k': 'done', 'status': 'done'}])
    aid, channel = code_online(live, login, machine)
    signed = httpx.post(live.url + '/login', data={'login': login, 'password': 'password-123'})
    cookie = '; '.join(f'{key}={value}' for key, value in signed.cookies.items())
    try:
        with desktop_browser.new_context(viewport={'width': width, 'height': 850}, has_touch=width == 320,
                                         extra_http_headers={'Cookie': cookie}) as context:
            if desktop_browser.browser_type.name == 'firefox':
                context.add_cookies([{'name': key, 'value': value, 'url': live.url, 'secure': True,
                    'httpOnly': True, 'sameSite': 'Lax'} for key, value in signed.cookies.items()])
            page = context.new_page()
            page.set_default_timeout(10000)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'{live.url}/#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
            page.locator('#code-chat[data-loaded="1"]').wait_for()
            toggle = page.locator('#code-toggle-steps')
            assert toggle.is_disabled()
            page.locator('#code-text').fill('Проверь проект')
            page.locator('#code-send').click()
            page.wait_for_function("() => document.querySelector('#code-chat').dataset.running === '0' && document.querySelectorAll('.code-step').length === 7")
            page.get_by_text('Все проверки завершены', exact=True).wait_for()
            expected.append('Все проверки завершены')
            assert [value.strip() for value in page.locator('.code-timeline-text').all_text_contents()] == expected
            assert page.locator('.code-step[open]').count() == 0
            page.reload()
            page.locator('#code-chat[data-loaded="1"]').wait_for()
            assert [value.strip() for value in page.locator('.code-timeline-text').all_text_contents()] == expected
            assert page.locator('.code-step').count() == 7
            assert page.locator('.code-step[open]').count() == 0
            spacing = page.locator('.code-timeline').evaluate("""timeline => {
              const [text, card] = timeline.children;
              return [card.getBoundingClientRect().top - text.getBoundingClientRect().bottom,
                parseFloat(getComputedStyle(card.querySelector('summary')).paddingBlockStart)];
            }""")
            assert spacing == ([8, 4] if width == 320 else [12, 6]), spacing
            assert page.locator('.code-step-input').count() == 0
            assert [value.strip() for value in page.locator('.code-step-launcher').all_text_contents()] == [
                'powershell -NoProfile -c', 'powershell -NoProfile -c', 'powershell -c', '', '', '', '',
            ]
            assert page.locator('.code-step-head').all_text_contents() == [
                'Get-Date', 'Get-Date', long_argument, edited_path, search_query,
                commands[3].strip(), 'powershell -File script.ps1 -Command Get-Date',
            ]
            for index in (2, 4):
                unused_width = page.locator(f'.code-step[data-id="cmd-{index}"] .code-step-head').evaluate("""node => {
                  const range = document.createRange();
                  range.selectNodeContents(node);
                  return node.getBoundingClientRect().right - range.getClientRects()[0].right;
                }""")
                assert unused_width < 12, unused_width
            command = page.locator('.code-step').first
            assert command.locator('.code-step-state').inner_text() == 'Готово'
            assert command.locator('.code-step-duration').inner_text() == '1,22 с · код 0'
            layout = page.locator('.code-step[data-id="cmd-2"]').evaluate("""node => {
              const title = node.querySelector('.code-step-tool');
              const label = title.querySelector('b').getBoundingClientRect();
              const launcher = title.querySelector('.code-step-launcher').getBoundingClientRect();
              const command = node.querySelector('.code-step-head').getBoundingClientRect();
              const titleRight = title.getBoundingClientRect().right;
              const fits = launcher.left >= label.right - 1 && launcher.top < label.bottom
                && launcher.right <= titleRight + 1
                && command.top >= Math.max(label.bottom, launcher.bottom) && Math.abs(command.left - label.left) < 1;
              return { fits, available: titleRight - label.left, used: launcher.right - label.left };
            }""")
            assert layout['fits'], layout
            edit = page.locator('.code-step[data-id="cmd-3"]')
            assert edit.locator('.code-step-file').inner_text() == 'Открыть файл'
            assert edit.evaluate("""node => {
              const rect = part => node.querySelector(`.code-step-${part}`).getBoundingClientRect();
              const tool = rect('tool'), link = rect('file'), preview = rect('head');
              const path = node.querySelector('.code-step-head'), style = getComputedStyle(path);
              return link.top < tool.bottom && link.bottom > tool.top
                && link.bottom <= preview.top && Math.abs(preview.left - tool.left) < 1
                && Math.abs(preview.right - rect('duration').right) < 1
                && Math.abs(preview.height - parseFloat(style.lineHeight)) < 1
                && style.textOverflow === 'ellipsis' && path.scrollWidth > path.clientWidth;
            }""")
            for step in (command, page.locator('.code-step[data-id="cmd-3"]'), page.locator('.code-step[data-id="cmd-4"]')):
                assert step.evaluate("""node => {
                  const rect = part => node.querySelector(`.code-step-${part}`).getBoundingClientRect();
                  const tool = rect('tool'), state = rect('state'), duration = rect('duration'), preview = rect('preview');
                  const separate = duration.top >= preview.bottom - 1;
                  if (separate) return !!node.querySelector('.code-step-launcher:not(:empty)')
                    && state.top >= preview.bottom - 1 && preview.top >= tool.bottom - 1
                    && Math.abs(preview.left - tool.left) < 1 && Math.abs(preview.right - duration.right) < 1;
                  return Math.max(tool.top, state.top, duration.top) < Math.min(tool.bottom, state.bottom, duration.bottom)
                    && preview.top >= Math.max(tool.bottom, state.bottom, duration.bottom)
                    && Math.abs(preview.left - tool.left) < 1 && Math.abs(preview.right - duration.right) < 1;
                }""")
            for index in (2, 4, 5):
                head = page.locator(f'.code-step[data-id="cmd-{index}"] .code-step-head')
                assert head.evaluate("""node => {
                  const line = parseFloat(getComputedStyle(node).lineHeight);
                  return Math.abs(node.getBoundingClientRect().height - 2 * line) < 1;
                }""")
            assert page.locator('.code-message-nav').evaluate('node => [...node.children].map(child => child.id)') == [
                'code-find', 'code-read', 'code-message-up', 'code-toggle-steps', 'code-message-down']
            measure_navigation = """node => {
              const bounds = element => element.getBoundingClientRect().toJSON();
              const boxes = [...node.children].map(bounds);
              const scroll = bounds(document.querySelector('#code-chat-scroll'));
              const status = bounds(document.querySelector('.code-status-bar'));
              const navigation = bounds(node);
              const epsilon = 0.1; // Firefox can round adjacent subpixel edges differently.
              const fits = boxes.every(box => Math.abs(box.left - boxes[0].left) < 1
                && box.top >= scroll.top - epsilon && box.bottom <= scroll.bottom + epsilon
                && box.right <= status.right + epsilon && box.right <= innerWidth && box.left >= status.left - epsilon)
                && boxes.every((box, i) => (!i || boxes[i-1].bottom < box.top)
                  && node.children[i].contains(document.elementFromPoint(box.x + box.width/2, box.y + box.height/2)))
                && navigation.bottom <= status.top + epsilon;
              return { fits, boxes, scroll, navigation, status, hits: boxes.map(box =>
                document.elementFromPoint(box.x + box.width/2, box.y + box.height/2)?.outerHTML.slice(0, 100)) };
            }"""
            def assert_navigation_fits():
                nav = page.locator('.code-message-nav')
                geometry = nav.evaluate(measure_navigation)
                assert geometry['fits'], str(geometry)
                assert nav.evaluate('node => [getComputedStyle(node).overflowX, getComputedStyle(node).scrollbarWidth]') == [
                    'hidden', 'none']

            preview_fits = """node =>
              node.getBoundingClientRect().height <= 2 * parseFloat(getComputedStyle(node).lineHeight) + 1"""
            assert_navigation_fits()
            assert page.locator('.code-step-head').first.evaluate(preview_fits)
            assert toggle.get_attribute('aria-label') == 'Развернуть все команды'
            if width == 320:
                toggle.tap()
            else:
                toggle.focus()
                toggle.press('Enter')
            page.wait_for_function("() => document.querySelectorAll('.code-step[open] .code-step-result').length === 7")
            assert toggle.get_attribute('aria-pressed') == 'true'
            assert toggle.get_attribute('aria-label') == 'Свернуть все команды'
            assert page.locator('.code-step-result').all_text_contents() == ['passed'] * 7
            assert page.locator('.code-step-input').all_text_contents()[:3] == commands[:3]
            page.locator('.code-step summary').first.click()
            page.wait_for_function("() => document.querySelector('#code-toggle-steps').getAttribute('aria-pressed') === 'false'")
            toggle.click()
            assert page.locator('.code-step[open]').count() == 7
            toggle.click()
            assert page.locator('.code-step[open]').count() == 0
            page.evaluate("document.documentElement.style.setProperty('--font-scale', '1.5')")
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert_navigation_fits()
            assert page.locator('.code-step-head').first.evaluate(preview_fits)
            page.screenshot(path=str(tmp_path / f'commands-{desktop_browser.browser_type.name}-{width}.png'))
            assert toggle.get_attribute('aria-label') == 'Скрыть все команды'
            if width == 320:
                toggle.tap()
            else:
                toggle.press('Enter')
            assert page.locator('.code-step:visible').count() == 0
            assert page.locator('.code-timeline-text:visible').count() == len(expected)
            assert_navigation_fits()
            toggle.click()
            assert page.locator('.code-step[open]:visible').count() == 7
            page.reload()
            page.locator('#code-chat[data-loaded="1"]').wait_for()
            assert page.locator('.code-step[open]').count() == 0
            assert [value.strip() for value in page.locator('.code-timeline-text').all_text_contents()] == expected
            assert not errors
    finally:
        channel.stop()


@pytest.mark.parametrize('width', [320, 1280])
def test_changed_files_include_script_writes_from_git(desktop_browser, live, width, tmp_path):
    import subprocess
    import sys

    def git(*args):
        return subprocess.check_output(['git', *args], cwd=tmp_path, timeout=10)

    git('init', '-q')
    (tmp_path / 'base.py').write_bytes(b'old')
    git('add', 'base.py')
    subprocess.run([sys.executable, '-c', "from pathlib import Path; Path('base.py').write_bytes(b'new'); "
                    "Path('made #1.py').write_bytes(b'script')"], cwd=tmp_path, check=True, timeout=10)
    files = [{'path': row[3:], 'status': row[:2].strip()} for row in
             git('status', '--porcelain', '-z', '--untracked-files=all').decode().split('\0') if row]
    assert {row['path'] for row in files} == {'base.py', 'made #1.py'}
    login = f'git-progress-{desktop_browser.browser_type.name}-{width}'
    live.add_user(login)
    answer = {'id': 'answer', 'role': 'assistant', 'text': 'Готово', 'time': T0,
              'steps': [{'id': 'shell', 'tool': 'Shell', 'input': {'command': 'python make.py'}, 'text': ''}],
              'progress': {'changes': {'files': [{'path': './base.py'}, {'path': 'committed.py'}]}}}
    session = code_session('Изменения', messages=[answer])
    session['engine'] = 'codex'
    machine = FakeMachine({'alpha': {'files': {'made #1.py': b'script'}, 'chats': {CODE_CHAT_A: session},
                            'git': {'branch': 'main', 'files': files, 'truncated': width == 320},
                            'git_comparisons': {'made #1.py': {'before': '', 'after': 'script', 'exists': True}}}})
    machine.codex, machine.git_compare = CATALOG, True
    aid, channel = code_online(live, login, machine)
    signed = httpx.post(live.url + '/login', data={'login': login, 'password': 'password-123'})
    cookie = '; '.join(f'{key}={value}' for key, value in signed.cookies.items())
    try:
        with desktop_browser.new_context(viewport={'width': width, 'height': 850}, has_touch=width == 320,
                                         extra_http_headers={'Cookie': cookie}) as context:
            if desktop_browser.browser_type.name == 'firefox':
                context.add_cookies([{'name': key, 'value': value, 'url': live.url, 'secure': True,
                    'httpOnly': True, 'sameSite': 'Lax'} for key, value in signed.cookies.items()])
            page = context.new_page()
            page.set_default_timeout(10000)
            page.goto(f'{live.url}/#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
            page.locator('#code-chat[data-loaded="1"] .code-msg.assistant').wait_for()
            page.wait_for_function("() => document.querySelector('#code-repo-status')?.textContent.includes('main*')")
            button = page.locator('#code-changed-files')
            assert button.inner_text() == ('≥3' if width == 320 else '3')
            if not button.is_visible():
                page.locator('#code-status-more').click()
            button.tap() if width == 320 else button.click()
            dialog = page.locator('#code-changed-dialog')
            assert dialog.locator('.code-changed-file').count() == 3
            assert ('Показана часть изменений' in dialog.inner_text()) == (width == 320)
            assert dialog.evaluate('node => node.scrollWidth <= node.clientWidth')
            dialog.locator('.code-changed-file', has_text='made #1.py').click()
            dialog.locator('.code-changes').wait_for()
            assert 'script' in dialog.inner_text()
            dialog.locator('.code-changed-open').click()
            page.locator('#code-changed-dialog').wait_for(state='detached')
    finally:
        channel.stop()


@pytest.mark.parametrize('width', [320, 1280])
def test_change_windows_close_from_header_after_scrolling(desktop_browser, live, width):
    engine = desktop_browser.browser_type.name
    login = f'close-changes-{engine}-{width}'
    live.add_user(login)
    files = [{'path': f'src/file-{number:02}.py', 'status': 'M'} for number in range(60)]
    session = code_session('Изменения')
    machine = FakeMachine({'alpha': {'chats': {CODE_CHAT_A: session}, 'git': {'branch': 'main', 'files': files}}})
    aid, channel = code_online(live, login, machine)
    try:
        signed = httpx.post(live.url + '/login', data={'login': login, 'password': 'password-123'})
        cookie = '; '.join(f'{key}={value}' for key, value in signed.cookies.items())
        with desktop_browser.new_context(viewport={'width': width, 'height': 740}, has_touch=width == 320,
                                         extra_http_headers={'Cookie': cookie}) as context:
            if engine == 'firefox':
                context.add_cookies([{'name': key, 'value': value, 'url': live.url, 'secure': True,
                    'httpOnly': True, 'sameSite': 'Lax'} for key, value in signed.cookies.items()])
            page = context.new_page()
            page.set_default_timeout(10000)
            page.goto(f'{live.url}/#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
            page.locator('#code-chat[data-loaded="1"]').wait_for()
            for trigger_id, window_id, list_selector in (
                ('#code-repo-status', '#code-git-dialog', '.dialog-content'),
                ('#code-changed-files', '#code-changed-dialog', '.code-changed-list'),
            ):
                trigger = page.locator(trigger_id)
                if trigger_id == '#code-changed-files':
                    page.wait_for_function("document.querySelector('#code-changed-files')?.textContent === '60'")
                    if not trigger.is_visible():
                        page.locator('#code-status-more').click()
                trigger.tap() if width == 320 else trigger.click()
                window = page.locator(window_id)
                window.get_by_text(files[-1]['path'], exact=True).wait_for()
                close = window.locator('.dialog-heading').get_by_role('button', name='Закрыть')
                assert close.count() == 1
                assert window.locator(list_selector).evaluate('list => { list.scrollTop = list.scrollHeight; return list.scrollTop; }') > 0
                assert close.evaluate('''button => {
                  const b = button.getBoundingClientRect();
                  const panel = button.closest('[role="dialog"], dialog').getBoundingClientRect();
                  const hit = document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2);
                  return b.top >= panel.top && b.bottom <= panel.top + 80 && b.right >= panel.right - 40
                    && button.contains(hit);
                }''')
                close.tap() if width == 320 else close.click()
                window.wait_for(state='detached')
                assert trigger.get_attribute('aria-expanded') == 'false'
    finally:
        channel.stop()


@pytest.mark.parametrize('width', [320, 1280])
def test_timeline_changes_agents_and_running_output_survive_reload(desktop_browser, live, width, tmp_path):
    login = f'progress-{desktop_browser.browser_type.name}-{width}'
    live.add_user(login)
    first, last = 'Проверю 🛠', 'Готово'
    second_path = 'src/' + 'very-long-directory/' * 20 + 'b.py'
    outside_path = 'C:/outside/report.txt'
    message = {'id': 'answer', 'role': 'assistant', 'text': first + last, 'time': T0,
        'steps': [{'id': 'edit', 'tool': 'Edit', 'input': {'file_path': 'src/a.py'}, 'text': '', 'status': 'completed',
                   'changes': [{'path': 'src/a.py', 'patch': PATCH},
                               {'path': second_path, 'before': 'old', 'after': 'new'},
                               {'path': outside_path, 'before': 'draft', 'after': 'final'},
                               {'path': 'src/d.py', 'before': '1', 'after': '2'},
                               {'path': 'src/a.py', 'before': 'extra = 2', 'after': 'extra = 3'}]}],
        'timeline': [{'kind': 'text', 'start': 0, 'end': 10, 'block': 'intro'}, {'kind': 'step', 'id': 'edit'},
                     {'kind': 'text', 'start': 10, 'end': 16, 'block': 'final'}],
        'progress': {'changes': {'diff': PATCH, 'files': [{'path': 'src/a.py', 'added': 2, 'removed': 1},
                                                       {'path': 'src/without-diff.py'}]},
            'plan': [{'step': 'Проверить', 'status': 'completed'}],
            'agents': [{'id': CHILD, 'title': 'GPU backend', 'status': 'running', 'task': 'Проверка GPU',
                        'started_at': T0, 'duration_ms': 3000, 'total_tokens': 1500}]}}
    session = code_session('Прогресс', messages=[message])
    session['engine'] = 'codex'
    session['children'] = {CHILD: {'title': 'GPU backend', 'status': 'running', 'started_at': T0,
                                 'duration_ms': 3000, 'total_tokens': 1500, 'messages': [
        {'role': 'assistant', 'text': 'Результат GPU', 'steps': []}]}}
    machine = FakeMachine({'alpha': {'files': {'src/a.py': b'new = 2\nextra = 3'}, 'chats': {CODE_CHAT_A: session}}})
    machine.codex, machine.subagents = CATALOG, True
    aid, channel = code_online(live, login, machine)
    signed = httpx.post(live.url + '/login', data={'login': login, 'password': 'password-123'})
    cookie = '; '.join(f'{key}={value}' for key, value in signed.cookies.items())
    try:
        with desktop_browser.new_context(viewport={'width': width, 'height': 850}, has_touch=width == 320,
                                         extra_http_headers={'Cookie': cookie}) as context:
            if desktop_browser.browser_type.name == 'firefox':
                context.add_cookies([{'name': key, 'value': value, 'url': live.url, 'secure': True,
                    'httpOnly': True, 'sameSite': 'Lax'} for key, value in signed.cookies.items()])
            page = context.new_page()
            page.set_default_timeout(10000)
            errors, requests = [], []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('request', lambda request: requests.append(request.url))
            route = f'{live.url}/#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}'
            page.goto(route)
            page.locator('#code-chat[data-loaded="1"]').wait_for()
            page.wait_for_function("() => document.querySelector('.code-timeline')?.textContent.includes('Готово')")
            parts = page.locator('.code-timeline').evaluate("node => [...node.children].map(e => e.classList.contains('code-step') ? e.dataset.id : e.textContent.trim())")
            assert parts == [first, 'edit', last]
            assert page.locator('.code-step[open]').count() == 0
            assert page.locator('.code-step-file-count').inner_text() == 'Файлов: 4'
            assert page.locator('.code-step-files > *').all_text_contents() == [
                'src/a.py', second_path, outside_path, 'src/d.py']
            assert page.locator('.code-step-file').all_text_contents() == ['src/a.py', second_path, 'src/d.py']
            assert page.locator('.code-step').evaluate("""node => {
              const rect = part => node.querySelector(`.code-step-${part}`).getBoundingClientRect();
              const tool = rect('tool'), count = rect('file-count'), preview = rect('preview');
              const list = node.querySelector('.code-step-files'), rows = [...list.children];
              const boxes = rows.map(row => row.getBoundingClientRect());
              return Math.max(tool.top, count.top) < Math.min(tool.bottom, count.bottom)
                && boxes[0].top >= Math.max(tool.bottom, count.bottom)
                && boxes.every((box, i) => Math.abs(box.left - preview.left) < 1
                  && Math.abs(box.height - parseFloat(getComputedStyle(rows[i]).lineHeight)) < 1
                  && (i === 0 || box.top >= boxes[i - 1].bottom - 1))
                && boxes.at(-1).bottom <= preview.bottom + 1 && list.scrollHeight <= list.clientHeight
                && rows[1].scrollWidth > rows[1].clientWidth && getComputedStyle(rows[1]).textOverflow === 'ellipsis';
            }""")
            page.locator('.code-step-tool').click()
            page.locator('.code-step .code-changes').wait_for()
            assert page.locator('.code-diff-split').first.is_visible() == (width == 1280)
            assert page.locator('.code-diff-unified').first.is_visible() == (width == 320)
            summary = page.locator('.code-progress-summary').first
            assert 'Файлов:' not in summary.inner_text()
            summary.click()
            page.screenshot(path=str(tmp_path / f'reference-progress-{desktop_browser.browser_type.name}-{width}.png'))
            page.locator('.code-progress-agent').click()
            page.get_by_text('Результат GPU', exact=True).wait_for()
            page.evaluate(f'Date.now = () => {(T0 + 10) * 1000}')
            row = page.locator('.code-subagent-row')
            assert row.get_attribute('data-status') == 'running'
            assert row.evaluate("node => getComputedStyle(node).boxShadow !== 'none'")
            assert 'Токены: 1\u00a0500' in row.inner_text()
            assert 'Запуск:' in row.inner_text() and 'нет данных' not in row.inner_text()
            page.wait_for_function("() => document.querySelector('[data-duration]').textContent === 'Длительность: 10 с'")
            page.evaluate(f'Date.now = () => {(T0 + 11) * 1000}')
            page.wait_for_function("() => document.querySelector('[data-duration]').textContent === 'Длительность: 11 с'")
            for theme in ['light', 'dark']:
                page.evaluate("theme => { document.documentElement.dataset.theme = theme; document.documentElement.style.setProperty('--font-scale', '1.5'); }", theme)
                assert page.locator('#code-subagents-dialog').evaluate('node => node.scrollWidth <= node.clientWidth')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(tmp_path / f'subagents-{desktop_browser.browser_type.name}-{width}-{theme}.png'))
            page.evaluate("document.documentElement.style.setProperty('--font-scale', '1')")
            page.locator('#code-subagents-dialog .dialog-actions button').click()
            changed = page.locator('#code-changed-files')
            assert changed.locator('.code-changed-count').inner_text() == '2'
            assert changed.evaluate("node => !!node.closest('.code-status-bar, #code-status-menu')")
            def open_changed():
                if not changed.is_visible():
                    page.locator('#code-status-more').click()
                if width == 320:
                    changed.tap()
                else:
                    changed.focus()
                    changed.press('Enter')
            assert page.locator('.code-progress-file').count() == 0
            for theme in ['light', 'dark']:
                page.evaluate("theme => { document.documentElement.dataset.theme = theme; document.documentElement.style.setProperty('--font-scale', '1.5'); }", theme)
                open_changed()
                dialog = page.locator('#code-changed-dialog')
                assert dialog.locator('.code-changed-file').count() == 2
                assert dialog.locator('.code-changes').count() == 0
                dialog.locator('.code-changed-file').nth(1).click()
                assert 'Помощник не передал изменения' in dialog.inner_text()
                dialog.locator('.code-changed-back').click()
                dialog.locator('.code-changed-file').first.click()
                assert '+2' in dialog.inner_text() and '−1' in dialog.inner_text()
                assert 'old = 1' in dialog.inner_text() and 'new = 2' in dialog.inner_text()
                assert dialog.locator('.code-diff-split').is_visible() == (width == 1280)
                assert dialog.locator('.code-diff-unified').is_visible() == (width == 320)
                assert dialog.evaluate('node => node.scrollWidth <= node.clientWidth')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                assert changed.evaluate('node => node.getBoundingClientRect().right <= innerWidth')
                page.screenshot(path=str(tmp_path / f'changed-files-{desktop_browser.browser_type.name}-{width}-{theme}.png'))
                if theme == 'light':
                    page.keyboard.press('Escape')
                    dialog.wait_for(state='detached')
                    assert changed.get_attribute('aria-expanded') == 'false'
            page.locator('.code-changed-open').click()
            page.locator('#code-editor').wait_for()
            assert page.locator('#code-changed-dialog').count() == 0
            assert 'src/a.py' not in page.url
            page.goto(route)
            page.locator('#code-chat[data-loaded="1"]').wait_for()
            assert changed.locator('.code-changed-count').inner_text() == '2'
            machine.script = [
                {'k': 'text', 'text': 'Проверка началась 🛠', 'block': 'intro'},
                {'k': 'step', 'id': 'cmd', 'tool': 'Shell', 'input': {'command': 'pytest'}, 'status': 'running', 'process_id': '123'},
                {'k': 'step_update', 'id': 'cmd', 'text': '12 passed\n<img src=x onerror="window.unsafe=true">'},
                {'k': 'progress', 'plan': [{'step': 'Проверить тесты', 'status': 'inProgress'}]},
            ]
            page.locator('#code-text').fill('Запусти проверку')
            page.locator('#code-send').click()
            page.locator('.code-step[data-id="cmd"]').wait_for()
            assert changed.locator('.code-changed-count').inner_text() == '0'
            open_changed()
            assert 'Изменённых файлов нет' in page.locator('#code-changed-dialog').inner_text()
            page.locator('#code-changed-dialog .dialog-close').click()
            page.locator('#code-toggle-steps').click()
            assert page.locator('.code-step[open]').count() == 2
            page.get_by_text('12 passed', exact=False).wait_for()
            assert page.locator('.code-step[data-id="cmd"]').get_attribute('data-state') == 'running'
            open_changed()
            run = machine.running[CODE_CHAT_A]
            run['rest'] = [{'k': 'step', 'id': 'next-cmd', 'tool': 'Shell', 'input': {'command': 'check'},
                            'status': 'running'},
                           {'k': 'progress', 'changes': {'diff': PATCH, 'files': [{'path': 'src/a.py'}], 'truncated': True}}]
            frames = []
            machine._play(CODE_CHAT_A, frames)
            for frame in frames:
                channel._send(frame)
            page.wait_for_function("() => document.querySelector('#code-changed-files').textContent === '≥1'")
            page.locator('.code-changed-file').click()
            assert 'показана часть' in page.locator('#code-changed-dialog').inner_text()
            page.keyboard.press('Escape')
            page.locator('#code-changed-dialog').wait_for(state='detached')
            page.locator('.code-step[data-id="next-cmd"][open] .code-step-input').wait_for()
            page.locator('#code-toggle-steps').click()
            assert page.locator('.code-step[open]').count() == 0
            page.reload()
            page.locator('#code-chat[data-loaded="1"]').wait_for()
            # после перезагрузки счёт сперва из истории, затем — из живого снимка хода (неполный список — «≥»)
            page.wait_for_function("() => document.querySelector('#code-changed-files .code-changed-count')"
                                   "?.textContent === '≥1'")
            page.locator('.code-step[data-id="cmd"]').wait_for()
            assert page.locator('.code-step[open]').count() == 0
            page.locator('.code-step[data-id="cmd"] summary').click()
            page.get_by_text('12 passed', exact=False).wait_for()
            assert page.locator('#code-active-commands .code-active-count').inner_text() == '2'
            assert page.locator('.code-progress-processes').count() == 0
            assert page.evaluate('window.unsafe !== true')
            run = machine.running[CODE_CHAT_A]
            run['rest'] = [
                {'k': 'result', 'id': 'cmd', 'text': '1 failed', 'error': True, 'status': 'failed', 'duration_ms': 1220, 'exit_code': 1},
                {'k': 'result', 'id': 'next-cmd', 'text': 'passed', 'status': 'completed'},
                {'k': 'text', 'text': 'Проверка завершена', 'block': 'final'},
                {'k': 'done', 'status': 'done'},
            ]
            frames = []
            machine._play(CODE_CHAT_A, frames)
            for frame in frames:
                channel._send(frame)
            page.wait_for_function("() => document.querySelector('#code-chat').dataset.running === '0'")
            page.wait_for_function("() => document.querySelector('#code-feed').textContent.includes('Проверка завершена')")
            command = page.locator('.code-step[data-id="cmd"]')
            assert command.get_attribute('data-state') == 'failed'
            assert '1,22 с' in command.inner_text() and 'код 1' in command.inner_text()
            page.reload()
            page.locator('#code-chat[data-loaded="1"]').wait_for()
            page.wait_for_function("() => document.querySelector('#code-feed').textContent.includes('Проверка завершена')")
            assert page.locator('.code-step[data-id="cmd"]').get_attribute('data-state') == 'failed'
            for theme in ['light', 'dark']:
                page.evaluate("theme => { const control = document.querySelector('#menu-theme-' + theme); control.checked = true; control.dispatchEvent(new Event('change', {bubbles: true})); document.documentElement.style.setProperty('--font-scale', '1.5'); }", theme)
                page.wait_for_function("theme => document.querySelector(theme === 'dark' ? '#hl-graphite' : '#hl-paper').media === 'all'", arg=theme)
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(tmp_path / f'progress-{desktop_browser.browser_type.name}-{width}-{theme}.png'))
            assert not errors, errors
            assert not any('src/a.py' in url or 'window.unsafe' in url for url in requests)
    finally:
        channel.stop()


@pytest.mark.parametrize('width', [320, 1551])
def test_web_search_updates_in_place_and_long_chat_scrolls_above_composer(desktop_browser, live, width):
    login = f'search-scroll-{desktop_browser.browser_type.name}-{width}'
    live.add_user(login)
    earlier = {'id': 'earlier', 'role': 'assistant', 'text': 'Предыдущий поиск', 'time': T0, 'steps': [
        {'id': 'old-search', 'tool': 'WebSearch', 'input': {'query': 'PWA', 'queries': ['PWA', 'PWA']}},
        {'id': 'old-page', 'tool': 'WebSearch', 'input': {'action': 'openPage', 'url': 'https://example.com/pwa'}},
        {'id': 'bad-page', 'tool': 'WebFetch', 'input': {'url': 'javascript:alert(1)'}},
    ]}
    fillers = [{'id': f'earlier-{n}', 'role': 'user', 'text': f'Вопрос {n}', 'time': T0} for n in range(43)]
    recent = {'id': 'recent', 'role': 'assistant', 'text': 'Следующий поиск', 'time': T0, 'steps': [
        {'id': 'repeat-search', 'tool': 'WebSearch', 'input': {'query': 'PWA'}},
        {'id': 'recent-page', 'tool': 'WebFetch', 'input': {'url': 'https://example.com/recent'}},
    ]}
    session = code_session('Поиск', messages=[earlier, *fillers, recent])
    session['engine'] = 'codex'
    machine = FakeMachine({'alpha': {'files': {}, 'chats': {CODE_CHAT_A: session}}})
    machine.codex = CATALOG
    aid, channel = code_online(live, login, machine)
    signed = httpx.post(live.url + '/login', data={'login': login, 'password': 'password-123'})
    cookie = '; '.join(f'{key}={value}' for key, value in signed.cookies.items())
    try:
        with desktop_browser.new_context(viewport={'width': width, 'height': 850},
                                         extra_http_headers={'Cookie': cookie}) as context:
            if desktop_browser.browser_type.name == 'firefox':
                context.add_cookies([{'name': key, 'value': value, 'url': live.url, 'secure': True,
                    'httpOnly': True, 'sameSite': 'Lax'} for key, value in signed.cookies.items()])
            page = context.new_page()
            page.set_default_timeout(10000)
            page.goto(f'{live.url}/#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
            page.locator('#code-chat[data-loaded="1"]').wait_for()
            sources = page.locator('#code-sources')
            sources.get_by_text('3', exact=True).wait_for(timeout=4000)
            assert page.get_by_text('Предыдущий поиск', exact=True).count() == 0
            machine.script = [{'k': 'step', 'id': 'search', 'tool': 'WebSearch', 'input': {'query': ''}}]
            page.locator('#code-text').fill('Запрос')
            page.locator('#code-send').click()
            search = page.locator('.code-step[data-id="search"]')
            search.locator('summary').click()
            assert sources.locator('.code-changed-count').inner_text() == '3'
            run = machine.running[CODE_CHAT_A]
            run['rest'] = [
                {'k': 'result', 'id': 'search', 'input': {'query': 'Codex caching'},
                 'text': 'Prompt caching\nhttps://example.com/caching'},
                {'k': 'step', 'id': 'linked', 'tool': 'web_run', 'input': {'open': [{'ref_id': 'turn0search0'}]}},
                {'k': 'result', 'id': 'linked', 'text': 'Opened article (https://example.com/opened)\n'
                 '【turn1view0】 [wordlim: 200] Crawled: today; Source: open({"ref_id":"turn0search0"}); Total lines: 1'},
                {'k': 'text', 'text': 'Длинный ответ.\n\n' * 55 + 'Конец ответа.', 'block': 'final'},
            ]
            frames = []
            machine._play(CODE_CHAT_A, frames)
            for frame in frames:
                channel._send(frame)
            sources.get_by_text('5', exact=True).wait_for()
            sources.click()
            dialog = page.locator('#code-sources-dialog')
            dialog.get_by_role('link', name='Opened article').wait_for()
            dialog.get_by_text('Codex caching', exact=True).wait_for()
            assert dialog.get_by_text('PWA', exact=True).count() == 1
            assert dialog.get_by_role('link', name='https://example.com/pwa').count() == 1
            assert dialog.get_by_role('link').count() == 3
            assert dialog.get_by_role('link', name='Opened article').get_attribute('rel') == 'noopener noreferrer'
            dialog.get_by_role('button', name='Закрыть').click()
            run['rest'] = [{'k': 'done', 'status': 'done'}]
            frames = []
            machine._play(CODE_CHAT_A, frames)
            for frame in frames:
                channel._send(frame)
            page.get_by_text('Конец ответа.', exact=True).wait_for(state='attached')
            assert search.locator('.code-step-head').inner_text() == 'Codex caching'
            assert 'Codex caching' in search.locator('.code-step-input').inner_text()
            assert 'https://example.com/caching' in search.locator('.code-step-result').inner_text()
            assert page.evaluate('''() => {
              const scroll = document.querySelector('#code-chat-scroll');
              const composer = document.querySelector('.code-compose-area');
              const bottom = composer.getBoundingClientRect().bottom;
              scroll.scrollTop = 0;
              const scrolls = scroll.scrollHeight > scroll.clientHeight;
              const separated = scroll.getBoundingClientRect().bottom <= composer.getBoundingClientRect().top;
              scroll.scrollTop = scroll.scrollHeight;
              const end = document.querySelector('.code-timeline-text p:last-child').getBoundingClientRect();
              return scrolls && separated && composer.getBoundingClientRect().bottom === bottom
                && end.bottom <= scroll.getBoundingClientRect().bottom + 1 && bottom <= innerHeight;
            }''')
    finally:
        channel.stop()


@pytest.mark.parametrize('width', [320, 1280])
def test_followups_stay_between_commands_and_split_streamed_text_after_reload(desktop_browser, live, width):
    login = f'followup-order-{desktop_browser.browser_type.name}-{width}'
    live.add_user(login)
    session = {**code_session('Уточнения'), 'engine': 'codex'}
    machine = FakeMachine({'alpha': {'chats': {CODE_CHAT_A: session}}})
    machine.codex = CATALOG
    machine.script = [{'k': 'text', 'text': 'До 🛠', 'block': 'intro'},
                      {'k': 'step', 'id': 'before', 'tool': 'Shell', 'input': {'command': 'first'}, 'status': 'running'}]
    aid, channel = code_online(live, login, machine)
    signed = httpx.post(live.url + '/login', data={'login': login, 'password': 'password-123'})
    cookie = '; '.join(f'{key}={value}' for key, value in signed.cookies.items())
    try:
        with desktop_browser.new_context(viewport={'width': width, 'height': 850}, has_touch=width == 320,
                                         extra_http_headers={'Cookie': cookie}) as context:
            if desktop_browser.browser_type.name == 'firefox':
                context.add_cookies([{'name': key, 'value': value, 'url': live.url, 'secure': True,
                    'httpOnly': True, 'sameSite': 'Lax'} for key, value in signed.cookies.items()])
            page = context.new_page()
            page.set_default_timeout(10000)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'{live.url}/#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
            page.locator('#code-chat[data-loaded="1"]').wait_for()
            page.locator('#code-text').fill('Начни')
            page.locator('#code-send').click()
            page.locator('.code-step[data-id="before"]').wait_for()

            def play(*events):
                machine.running[CODE_CHAT_A]['rest'] = list(events)
                frames = []
                machine._play(CODE_CHAT_A, frames)
                for frame in frames:
                    channel._send(frame)

            def clarify(text):
                page.locator('#code-text').fill(text)
                page.locator('#code-send').click()
                page.get_by_text(text, exact=True).wait_for()

            clarify('Уточнение №1')
            play({'k': 'text', 'text': 'После первого 🛠', 'block': 'reply'})
            page.get_by_text('После первого 🛠', exact=True).wait_for()
            clarify('Уточнение №2')
            play({'k': 'text', 'text': 'После второго', 'block': 'reply'},
                 {'k': 'result', 'id': 'before', 'text': 'done', 'status': 'completed'},
                 {'k': 'step', 'id': 'after', 'tool': 'Shell', 'input': {'command': 'last'}, 'status': 'running'})
            page.locator('.code-step[data-id="after"]').wait_for()
            order = """() => [...document.querySelectorAll('.code-timeline > *')].map(node =>
                node.classList.contains('code-step') ? node.dataset.id : (node.querySelector('.code-user-text') || node).textContent.trim()).filter(Boolean)"""
            expected = ['До 🛠', 'before', 'Уточнение №1', 'После первого 🛠', 'Уточнение №2', 'После второго', 'after']
            page.wait_for_function("() => document.querySelector('#code-feed').textContent.includes('После второго')")
            assert page.evaluate(order) == expected
            page.reload()
            page.locator('#code-chat[data-loaded="1"]').wait_for()
            page.locator('.code-step[data-id="after"]').wait_for()
            page.get_by_text('После первого 🛠', exact=True).wait_for()
            page.get_by_text('После второго', exact=True).wait_for()
            assert page.evaluate(order) == expected
            assert page.locator('[data-followup]').count() == 2
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors
    finally:
        channel.stop()
