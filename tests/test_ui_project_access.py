"""Выдать доступ, открыть общий проект другой учёткой, отозвать: три движка и два экрана."""
import re

import httpx
import pytest
from playwright.sync_api import expect
from pypdf import PdfReader

from fake_bridge import FakeMachine, pid
from fakes import PNG_REAL
from test_ui_browser import CODE_CHAT_A, code_online, code_session, live
from test_ui_desktop import desktop_browser

pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]


def signed(live, login):
    response = httpx.post(live.url + '/login', data={'login': login, 'password': 'password-123'}, verify=False)
    assert response.status_code == 303
    return response.cookies


def context(browser, live, cookies, width):
    engine = browser.browser_type.name
    ctx = browser.new_context(viewport={'width': width, 'height': 850}, has_touch=width == 320,
        is_mobile=width == 320 and engine != 'firefox',
        extra_http_headers={'Cookie': '; '.join(f'{k}={v}' for k, v in cookies.items())})
    if engine == 'firefox':
        ctx.add_cookies([{'name': k, 'value': v, 'url': live.url, 'secure': True,
            'httpOnly': True, 'sameSite': 'Lax'} for k, v in cookies.items()])
    return ctx


@pytest.mark.parametrize('width', [1280, 320])
def test_editor_downloads_current_markdown_as_pdf_without_saving(desktop_browser, live, width, tmp_path):
    engine = desktop_browser.browser_type.name
    login = f'editor-pdf-{engine}-{width}'
    live.add_user(login, theme='dark' if width == 1280 else 'light')
    name = 'Notes.v2.MD'
    original = b'# Original'
    machine = FakeMachine({'alpha': {'files': {name: original}}})
    aid, channel = code_online(live, login, machine)
    try:
        with context(desktop_browser, live, signed(live, login), width) as session:
            page = session.new_page()
            if engine == 'firefox':
                page.add_init_script("localStorage.setItem('studio-language', 'en')")
            page.goto(live.url + f'/#/code/{aid}/{pid("alpha")}?tab=files')
            page.locator('#code-files').get_by_text(name, exact=True).click()
            pdf = page.locator('#code-export-pdf')
            expect(pdf).to_have_text('Download PDF' if engine == 'firefox' else 'Скачать PDF')
            expect(page.locator('#code-md h1')).to_have_text('Original')
            if width == 320:
                page.set_viewport_size({'width': 393, 'height': 850})
                assert pdf.bounding_box()['y'] == page.locator('#code-open-file-actions').bounding_box()['y']
                page.set_viewport_size({'width': width, 'height': 850})
            page.locator('#code-md-view [data-mode="text"]').click()
            draft = ('# Черновик\n\nТекст с **выделением** и `кодом`.\n\n'
                     '| Колонка | Значение |\n|---|---|\n| Тест | Работает |\n\n'
                     '## Проверка\n\n- Один\n- Два\n\n```python\nprint(42)\n```')
            page.locator('#code-editor').fill(draft)
            if width == 1280:
                page.locator('#code-md-view [data-mode="view"]').click()
                expect(page.locator('#code-md h1')).to_have_text('Черновик')
            page.screenshot(path=str(tmp_path / 'editor.png'))
            # У маленьких кнопок ::after расширяет касание. Измеряем саму надпись или значок.
            assert page.locator('.code-file-bar button').evaluate_all("""buttons => buttons.every(b => {
                const r = b.getBoundingClientRect();
                const range = document.createRange();
                range.selectNodeContents(b);
                const label = (b.querySelector('svg') || range).getBoundingClientRect();
                return r.left >= 0 && r.right <= innerWidth && label.left >= r.left && label.right <= r.right &&
                    [r.left + 2, r.x + r.width / 2, r.right - 2].every(x =>
                        b.contains(document.elementFromPoint(x, r.y + r.height / 2)));
            })""")
            with page.expect_download(timeout=80000) as saved:
                pdf.tap() if width == 320 and engine != 'firefox' else pdf.click()
            assert saved.value.suggested_filename == 'Notes.v2.pdf'
            target = tmp_path / 'editor.pdf'
            saved.value.save_as(target)
            content = '\n'.join(p.extract_text() for p in PdfReader(target).pages)
            assert 'Черновик' in content and 'Работает' in content and 'print(42)' in content
            assert 'Original' not in content and '**' not in content and '# ' not in content
            expect(pdf).to_be_enabled()
            assert machine.projects['alpha']['files'][name] == original
            page.locator('#code-path button').first.click()
            expect(page.locator('#code-unsaved')).to_be_visible()
    finally:
        channel.stop()


@pytest.mark.parametrize('width', [1280, 320])
def test_project_description_renders_readme(desktop_browser, live, width):
    engine = desktop_browser.browser_type.name
    login = f'readme-{engine}-{width}'
    live.add_user(login)
    readme = (
        '<h1 align="center" onclick="window.readmeClicked = true">Пример проекта</h1>\n\n'
        '<p align="center"><img src="assets/logo.svg" alt="Логотип" width="48"></p>\n\n'
        '[К разделу](#подробности) · [Руководство](docs/guide.md#настройка)\n\n'
        '![Скриншот](assets/screen%20shot.png)\n\n'
        '![Внешний значок](https://img.shields.io/badge/example-readme-blue)\n\n'
        '<a href="javascript:void(0)">Недопустимый адрес</a>\n\n'
        + ('Обычный текст для длинного README.\n\n' * 250)
        + '## Подробности\n\n<details><summary>Примечание</summary>Строка</details>\n'
    )
    machine = FakeMachine({'alpha': {'files': {
        'README.md': readme.encode(),
        'assets/logo.svg': b'<svg xmlns="http://www.w3.org/2000/svg" width="88" height="88"><rect width="88" height="88"/></svg>',
        'assets/screen shot.png': PNG_REAL,
        'docs/guide.md': '# Руководство\n\n## Настройка\n\n![Встроенный скриншот](../assets/screen%20shot.png)'.encode(),
    }, 'git': {'branch': 'main', 'files': []}}, 'empty': {}})
    aid, channel = code_online(live, login, machine)
    try:
        with context(desktop_browser, live, signed(live, login), width) as session:
            page = session.new_page()
            page.goto(live.url + f'/#/code/{aid}/{pid("alpha")}?tab=new')
            info = page.get_by_role('button', name='Описание проекта')
            expect(page.locator('#code-repo-status')).to_have_text('main')
            assert page.locator('.code-project-tools button').evaluate_all('(buttons) => buttons.slice(0, 3).map(b => b.id)') == [
                'code-repo-status', 'code-project-readme', 'code-project-mirror']
            assert info.evaluate('(button) => { const r = button.getBoundingClientRect();'
                                 ' return button.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)); }')
            info.tap() if width == 320 and engine != 'firefox' else info.click()
            rendered = page.locator('#code-md')
            title = rendered.get_by_role('heading', name='Пример проекта')
            expect(title).to_have_css('text-align', re.compile(r'^(?:-moz-|-webkit-)?center$'))
            assert title.get_attribute('onclick') is None
            assert rendered.get_by_text('Недопустимый адрес', exact=True).get_attribute('href') is None
            expect(rendered.get_by_role('link', name='Внешний значок')).to_have_attribute('rel', 'noopener noreferrer')
            expect(rendered.locator('img')).to_have_count(2)
            page.wait_for_function('''() => ['Логотип', 'Скриншот'].every(alt => {
                const image = document.querySelector(`#code-md img[alt="${alt}"]`);
                return image?.complete && image.naturalWidth > 0;
            })''')
            jump = rendered.get_by_role('link', name='К разделу')
            expect(rendered.locator('summary')).to_have_text('Примечание')
            files_url = page.url
            jump.click()
            expect(rendered.get_by_role('heading', name='Подробности')).to_be_in_viewport()
            assert page.url == files_url
            rendered.get_by_role('link', name='Руководство').click()
            expect(rendered.get_by_role('heading', name='Настройка')).to_be_in_viewport()
            expect(rendered.get_by_role('img', name='Встроенный скриншот')).to_have_attribute('src', re.compile(r'^blob:'))
            info.click()
            expect(title).to_be_visible()
            page.locator('#code-md-view [data-mode="text"]').click()
            expect(page.locator('#code-editor')).to_have_value(readme)
            page.goto(live.url + f'/#/code/{aid}/{pid("empty")}?tab=new')
            info.click()
            expect(page.locator('#code-status')).to_have_text('В корне проекта нет README')
    finally:
        channel.stop()


@pytest.mark.parametrize('width', [1280, 320])
def test_project_membership_workflow(desktop_browser, live, width, tmp_path):
    engine = desktop_browser.browser_type.name
    owner, friend = f'share-owner-{engine}-{width}', f'share-friend-{engine}-{width}'
    live.add_user(owner)
    live.add_user(friend)
    machine = FakeMachine({'alpha': {}, 'private': {}})
    machine.project_create = True
    aid, channel = code_online(live, owner, machine)
    owner_cookie, friend_cookie = signed(live, owner), signed(live, friend)
    try:
        with context(desktop_browser, live, owner_cookie, width) as owner_context:
            page = owner_context.new_page()
            page.set_default_timeout(10000)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(live.url + '/#/code')
            page.locator(f'li[data-pid="{pid("alpha")}"] .code-project-name').wait_for()
            list_badge = page.locator(f'li[data-pid="{pid("alpha")}"] .code-project-shared')
            header_badge = page.locator('#code-project-shared')
            expect(list_badge).to_have_attribute('hidden', '')
            expect(page.locator('#code-place .code-project-pin')).to_be_hidden()
            page.locator(f'li[data-pid="{pid("alpha")}"] .code-project-name').click()
            expect(page.locator('#code-place .code-project-pin')).to_be_visible()
            button = page.locator('#code-project-access')
            access_count = button.locator('.code-access-count')
            button.wait_for()
            assert page.locator('.code-views button').all_text_contents() == ['', 'Зеркало', 'Доступ', 'Файлы', 'Чат']
            files_tab = page.locator('#code-tab-files').bounding_box()
            chat_tab = page.locator('#code-tab-chat').bounding_box()
            assert chat_tab['x'] >= files_tab['x'] + files_tab['width'] and abs(chat_tab['y'] - files_tab['y']) < 2
            initial_hash = page.url
            button.tap() if width == 320 and engine != 'firefox' else button.click()
            popup = page.locator('.project-members:popover-open')
            popup.get_by_text('Доступ есть только у владельца').wait_for()
            expect(header_badge).to_be_hidden()
            expect(access_count).to_be_hidden()
            if width == 320:
                assert page.evaluate('document.activeElement?.getAttribute("placeholder")') != 'Логин или email пользователя Студии'
            page.screenshot(path=str(tmp_path / f'access-{engine}-{width}.png'))
            box = popup.bounding_box()
            assert box['x'] >= 0 and box['x'] + box['width'] <= width + 1
            popup.get_by_label('Логин или email пользователя Студии').fill('missing@example.com')
            popup.get_by_role('button', name='Дать доступ', exact=True).click()
            popup.get_by_text('Укажите логин или email другого активного пользователя Студии', exact=True).wait_for()
            identity = ' ' + friend.upper() + '@EXAMPLE.COM ' if width == 320 else friend
            popup.get_by_label('Логин или email пользователя Студии').fill(identity)
            popup.get_by_role('button', name='Дать доступ', exact=True).click()
            popup.get_by_text('Доступ предоставлен', exact=True).wait_for()
            expect(header_badge).to_be_visible()
            expect(access_count).to_be_visible()
            expect(access_count).to_have_text('1')
            expect(button).to_have_accessible_name('Доступ к проекту · alpha · участников: 1')
            expect(list_badge).not_to_have_attribute('hidden', '')
            expect(page.locator(f'li[data-pid="{pid("private")}"] .code-project-shared')).to_have_attribute('hidden', '')
            assert page.url == initial_hash
            popup.get_by_role('button', name=f'Отозвать доступ · {friend}').wait_for()
            page.keyboard.press('Escape')
            assert button.evaluate('(node) => node === document.activeElement')
            page.reload(wait_until='commit')
            expect(header_badge).to_be_visible()
            expect(access_count).to_have_text('1')
            expect(list_badge).not_to_have_attribute('hidden', '')
            button.press('Enter')
            popup.get_by_role('button', name=f'Отозвать доступ · {friend}').wait_for()
            page.evaluate("document.documentElement.dataset.theme = 'dark'; document.documentElement.style.setProperty('--font-scale', '1.5')")
            assert page.evaluate('''() => {
                const row = document.querySelector('.code-views');
                const buttons = [...row.querySelectorAll('button')];
                const boxes = buttons.map(button => button.getBoundingClientRect());
                const center = box => box.top + box.height / 2;
                const inline = boxes.every((box, index) => Math.abs(center(box) - center(boxes[0])) < 2
                    && (!index || box.left >= boxes[index - 1].right));
                if (!inline || boxes[0].width < 28) return false;
                if (row.scrollWidth <= row.clientWidth) {
                    return boxes.every(box => box.left >= 0 && box.right <= innerWidth);
                }
                const start = row.scrollLeft;
                row.scrollLeft = row.scrollWidth;
                const last = buttons.at(-1).getBoundingClientRect();
                const viewport = row.getBoundingClientRect();
                row.scrollLeft = start;
                return last.left >= viewport.left && last.right <= viewport.right + 1;
            }''')
            assert page.evaluate('''() => {
                const badge = document.querySelector('#code-project-shared').getBoundingClientRect();
                const name = document.querySelector('.code-place-project').getBoundingClientRect();
                return badge.left >= 0 && badge.right <= innerWidth && name.width > 0
                    && document.documentElement.scrollWidth <= innerWidth;
            }''')
            page.screenshot(path=str(tmp_path / f'access-dark-scaled-{engine}-{width}.png'))
            box = popup.bounding_box()
            assert box['x'] >= 0 and box['x'] + box['width'] <= width + 1
            with context(desktop_browser, live, friend_cookie, width) as member_context:
                member_page = member_context.new_page()
                member_page.goto(live.url + '/#/code')
                member_page.locator(f'li[data-pid="{pid("alpha")}"]').wait_for()
                expect(member_page.locator('#code-projects .code-project-shared')).to_have_text('Общий доступ')
                assert member_page.locator('#code-projects > li').count() == 1
                assert member_page.locator('#code-project-access').count() == 0
                assert member_page.locator('.code-agent-info, .code-agent-desktop, .code-agent-update').count() == 0
                assert not member_page.locator('#code-project-create').is_visible()
                member_page.reload(wait_until='commit')
                member_page.locator(f'li[data-pid="{pid("alpha")}"]').wait_for()
                member_page.locator(f'li[data-pid="{pid("alpha")}"] .code-project-name').click()
                member_page.locator('#code-new-chat').click()
                member_page.locator('#code-chat[data-loaded="1"]').wait_for()
                expect(member_page.locator('#code-project-shared')).to_be_visible()
                assert member_page.evaluate("""async () => {
                    const {accessChoices} = await import('/static/js/code-options.js');
                    const full = ([id]) => id === 'danger-full-access';
                    return ['codex', 'deepseek', 'antigravity', 'pi'].every(engine =>
                      accessChoices(engine, true, false).some(full) && !accessChoices(engine, true, true).some(full));
                }""")
                assert not member_page.locator('#code-project-access').is_visible()
                assert not member_page.locator('#code-project-mirror').is_visible()
                # лимиты подписки — только владельцу: у участника нет кнопки с советом «обновить мост»
                assert member_page.locator('#code-usage').count() == 1
                assert not member_page.locator('#code-usage').is_visible()
                popup.get_by_role('button', name=f'Отозвать доступ · {friend}').click()
                popup.get_by_text('Доступ отозван', exact=True).wait_for()
                expect(header_badge).to_be_hidden()
                expect(access_count).to_be_hidden()
                expect(button).to_have_accessible_name('Доступ к проекту · alpha')
                expect(list_badge).to_have_attribute('hidden', '')
                member_page.reload(wait_until='commit')
                member_page.locator('html[data-ready="1"]').wait_for(state='attached')
                assert member_page.locator('#code-projects > li').count() == 0
            page.keyboard.press('Escape')
            page.locator('#code-tab-files').click()
            page.locator('#code-files').wait_for()
            files_url = page.url
            button.click()
            popup.get_by_text('Доступ есть только у владельца').wait_for()
            assert page.url == files_url
            page.keyboard.press('Escape')
            if width == 320:
                page.locator('#code-panel-toggle').click()
            page.locator(f'li[data-pid="{pid("private")}"] .code-project-name').click()
            page.locator('#code-project-access').wait_for()
            page.locator('#code-project-access').click()
            page.get_by_role('dialog', name='Доступ к проекту private', exact=True).wait_for()
            assert page.locator('.project-members').count() == 1
            assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
            assert not errors, errors
    finally:
        channel.stop()


@pytest.mark.parametrize('width', [1280, 320])
def test_viewer_role_and_term(desktop_browser, live, width):
    """Выдача наблюдателю на неделю: дата в окне «Доступ»; у наблюдателя чат без поля ввода и без «Нового чата»,
    файл — только для чтения; владелец делает его соавтором, не пересоздавая выдачу."""
    engine = desktop_browser.browser_type.name
    owner, viewer = f'view-owner-{engine}-{width}', f'view-viewer-{engine}-{width}'
    live.add_user(owner)
    live.add_user(viewer)
    history = [{"id": "m-1", "role": "assistant", "text": "Отчёт готов.", "steps": [], "time": 0}]
    machine = FakeMachine({'alpha': {'files': {'a.txt': b'hello'},
                                     'chats': {CODE_CHAT_A: code_session('Отчёт', messages=history)}}})
    machine.file_operations = machine.file_upload = machine.file_search = True
    aid, channel = code_online(live, owner, machine)
    owner_cookie, viewer_cookie = signed(live, owner), signed(live, viewer)
    try:
        with context(desktop_browser, live, owner_cookie, width) as owner_context:
            page = owner_context.new_page()
            page.set_default_timeout(10000)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(live.url + f'/#/code/{aid}/{pid("alpha")}')
            button = page.locator('#code-project-access')
            button.wait_for()
            button.click()
            popup = page.locator('.project-members:popover-open')
            popup.get_by_text('Доступ есть только у владельца').wait_for()
            popup.get_by_label('Логин или email пользователя Студии').fill(viewer)
            popup.get_by_label('Роль участника').select_option('viewer')
            popup.get_by_label('Срок доступа').select_option('week')
            popup.get_by_role('button', name='Дать доступ', exact=True).click()
            popup.get_by_text('Доступ предоставлен', exact=True).wait_for()
            expect(popup.get_by_label(f'Роль · {viewer}')).to_have_value('viewer')
            expect(popup.locator('.project-member-term')).to_contain_text('до ')
            box = popup.bounding_box()
            assert box['x'] >= 0 and box['x'] + box['width'] <= width + 1
            with context(desktop_browser, live, viewer_cookie, width) as viewer_context:
                member = viewer_context.new_page()
                member.set_default_timeout(10000)
                member.on('pageerror', lambda error: errors.append(str(error)))
                member.goto(live.url + f'/#/code/{aid}/{pid("alpha")}')
                member.locator('#code-chats li[data-chat]').first.wait_for()
                assert member.locator('#code-new-chat').count() == 0
                assert member.locator('#code-chats .code-chat-state').count() == 0
                member.goto(live.url + f'/#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
                member.locator('#code-chat[data-loaded="1"]').wait_for()
                expect(member.locator('#code-readonly-note')).to_be_visible()
                expect(member.locator('#code-composer')).to_be_hidden()
                answer = member.locator('#code-feed .code-msg.assistant .md')
                expect(answer).to_have_text('Отчёт готов.')
                answer.evaluate("""node => {
                  document.getSelection().selectAllChildren(node);
                  document.dispatchEvent(new Event('selectionchange'));
                  node.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true}));
                }""")
                expect(member.locator('#quote-float')).to_have_count(0)
                expect(member.get_by_role('menuitem', name='Копировать')).to_be_visible()
                expect(member.get_by_role('menuitem', name='Цитировать')).to_have_count(0)
                member.goto(live.url + f'/#/code/{aid}/{pid("alpha")}?tab=files')
                member.locator('#code-files').get_by_text('a.txt').click()
                editor = member.locator('#code-editor')
                expect(editor).to_have_value('hello')
                assert editor.evaluate('(node) => node.readOnly')
                assert member.locator('#code-save, #code-export-pdf').count() == 0
                # «Загрузить файл» наблюдателю скрыт, поиск по содержимому и «Скачать» — есть
                expect(member.locator('#code-upload')).to_be_hidden()
                expect(member.locator('#code-files-search')).to_be_visible()
                member.locator('#code-open-file-actions').click()
                actions = member.locator('#code-file-actions [data-action]')
                expect(actions).to_have_count(1)
                expect(actions.first).to_have_attribute('data-action', 'download')
                member.locator('#code-file-actions .dialog-close').click()
                popup.get_by_label(f'Роль · {viewer}').select_option('editor')
                popup.get_by_text('Роль изменена', exact=True).wait_for()
                member.goto(live.url + f'/#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
                member.reload()
                member.locator('#code-chat[data-loaded="1"]').wait_for()
                expect(member.locator('#code-composer')).to_be_visible()
                assert member.locator('#code-readonly-note').count() == 0
            assert not errors, errors
    finally:
        channel.stop()
