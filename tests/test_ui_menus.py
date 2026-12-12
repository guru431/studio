"""Общий компонент меню (menu.js), реестр разделов на рельсе и переходы оболочки в Chromium и WebKit:
роли и клавиатура меню, Escape закрывает только верхнее меню, заголовок вкладки и фокус после смены раздела."""
import pytest

from test_ui_browser import live
from test_ui_design_tokens import cookie, engine, shell
from test_ui_owui import toolbar_button
from test_ui_webkit import pw

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]

NEW_CHAT = """async () => {
  const { api } = await import('/static/js/api.js');
  const chat = await api('POST', '/api/chats', {});
  location.hash = '#/chat/' + chat.id;
  return chat.id;
}"""
FOCUS = "() => [document.activeElement.getAttribute('role'), document.activeElement.textContent.trim()]"


@pytest.mark.parametrize("width", [320, 393, 1280])
def test_chat_menu_keys_and_escape_closes_only_the_top_menu(engine, live, cookie, width):
    context, page = shell(engine, live, cookie, width=width, touch=width < 760)
    with context:
        chat = page.evaluate(NEW_CHAT)
        item = page.locator(f'.chat-item[data-id="{chat}"]')
        item.locator('[aria-current=page]').wait_for(state='attached')
        pw.expect(item.locator('button[aria-haspopup="menu"]')).to_have_count(1)
        more = toolbar_button(page, '#chat-title-actions', 'chat')
        overflowed = more.evaluate("button => !!button.closest('#chat-status-menu')")
        assert more.get_attribute('aria-haspopup') == 'menu' and more.get_attribute('aria-expanded') == 'false'
        more.focus()
        page.keyboard.press('Enter')
        menu = page.locator('#chat-title-menu')
        pw.expect(menu).to_be_visible()
        assert menu.get_attribute('role') == 'menu' and more.get_attribute('aria-expanded') == 'true'
        assert page.evaluate(FOCUS) == ['menuitem', 'Переименовать']
        for label in ('Переместить в проект', 'Закрепить', 'Удалить'):
            page.keyboard.press('ArrowDown')
            assert page.evaluate(FOCUS)[1] == label
        page.keyboard.press('End')
        assert page.evaluate(FOCUS)[1] == 'Скопировать адрес'
        page.keyboard.press('ArrowDown')                       # по кругу
        assert page.evaluate(FOCUS)[1] == 'Переименовать'
        page.keyboard.press('ArrowUp')
        page.keyboard.press('Home')
        assert page.evaluate(FOCUS)[1] == 'Переименовать'
        inside = menu.evaluate("m => { const b = m.getBoundingClientRect();"
                               " return b.left >= 0 && b.top >= 0 && b.right <= innerWidth && b.bottom <= innerHeight; }")
        heights = menu.evaluate("m => [...m.children].map(c => c.getBoundingClientRect().height)")
        page.keyboard.press('Escape')
        pw.expect(menu).to_be_hidden()
        pw.expect(more).to_be_focused()
        assert more.get_attribute('aria-expanded') == 'false'
        if overflowed:
            pw.expect(page.locator('#chat-status-menu')).to_be_visible()
            page.keyboard.press('Escape')
            pw.expect(page.locator('#chat-status-menu')).to_be_hidden()
    assert inside, width
    assert all(h >= (44 if width < 760 else 36) for h in heights), heights


@pytest.mark.parametrize("width", [393, 1280])
def test_model_menu_is_a_radio_menu(engine, live, cookie, width):
    context, page = shell(engine, live, cookie, width=width, touch=width < 760)
    with context:
        chat = page.evaluate(NEW_CHAT)
        page.locator(f'.chat-item[data-id="{chat}"] [aria-current=page]').wait_for(state='attached')
        chip = page.locator('#model-chip')
        assert chip.get_attribute('aria-haspopup') == 'menu'
        chip.click()
        menu = page.locator('#model-menu')
        pw.expect(menu).to_be_visible()
        roles = menu.evaluate("m => [m.getAttribute('role'), [...m.querySelectorAll('.model-option')].map(o =>"
                              " [o.getAttribute('role'), o.getAttribute('aria-checked')])]")
        focused = page.evaluate("document.activeElement.getAttribute('aria-checked')")
        page.keyboard.press('Escape')
        pw.expect(menu).to_be_hidden()
        assert page.evaluate("document.activeElement.id") == 'model-chip'
    assert roles[0] == 'menu'
    if roles[1]:                                               # у учётки есть отмеченные модели
        assert all(role == 'menuitemradio' for role, _ in roles[1])
        assert [checked for _, checked in roles[1]].count('true') <= 1
        assert focused in ('true', 'false')


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1280])
def test_rail_groups_title_and_heading_focus(engine, live, cookie, width, scheme, tmp_path):
    context, page = shell(engine, live, cookie, width=width, touch=width < 760, scheme=scheme)
    with context:
        assert page.title() == 'Проекты — Студия'
        assert page.locator('#view .view-loading').count() == 0
        tabs = page.evaluate("[...document.querySelectorAll('#rail a.tab')].map(t => [t.dataset.section,"
                             " t.getAttribute('aria-label').split(' · ')[0]])")
        page.evaluate("location.hash = '#/speech'")
        pw.expect(page).to_have_title('Аудио — Студия')
        group = page.get_by_role('navigation', name='Генерация')
        assert group.get_by_role('link').all_text_contents() == ['Фото', 'Видео', 'Аудио']
        page.locator('#view .section-tabs a[data-section=video]').click()
        pw.expect(page).to_have_title('Видео — Студия')
        pw.expect(page.locator('#view h1')).to_be_focused()
        heading = page.evaluate("document.activeElement.textContent")
        page.screenshot(path=str(tmp_path / f'rail-{width}-{scheme}.png'))
    expected = [['chat', 'Проекты'], ['generation', 'Генерация'], ['recognition', 'Распознавание'],
                ['media', 'Медиа'], ['translate', 'Перевод'], ['cleaner', 'Очистка'],
                ['owui', 'Open WebUI'], ['code', 'Агенты']]
    if width < 760:
        expected.insert(2, expected.pop())
    assert tabs == expected
    assert heading == 'Видео'


@pytest.mark.parametrize('width', [320, 820, 1280])
def test_group_headers_and_last_tabs(engine, live, cookie, width):
    phone = width == 320
    context, page = shell(engine, live, cookie, width=width, touch=phone)

    def open_group(group):
        rail = page.locator(f'#rail a[data-section={group}]')
        if rail.is_visible():
            rail.click()
        else:
            page.locator('#mobile-more').click()
            page.locator(f'#mobile-section-links a[data-section={group}]').click()

    def header(active):
        tab = page.locator(active)
        pw.expect(tab).to_be_visible()
        return tab.evaluate("""tab => {
          const {left, right, bottom} = tab.parentElement.getBoundingClientRect();
          const view = document.querySelector('#view').getBoundingClientRect();
          const icons = document.querySelector('#avatar').getBoundingClientRect();
          return {center: Math.abs(left + right - view.left - view.right) <= 1,
            width: right - left, bottom, belowIcons: tab.getBoundingClientRect().top >= icons.bottom};
        }""")

    with context:
        open_group('generation')
        page.locator('#view .section-tabs [data-section=speech]').click()
        pw.expect(page).to_have_title('Аудио — Студия')
        open_group('chat')
        open_group('generation')
        pw.expect(page).to_have_title('Аудио — Студия', timeout=2500)
        generation = header('.section-tabs [data-section=speech][aria-current]')

        open_group('recognition')
        page.locator('#view .section-tabs [data-section=ocr]').click()
        recognition = header('.section-tabs [data-section=ocr][aria-current]')
        if phone:
            toggle = page.get_by_role('button', name='История сканов')
            toggle.click()
            pw.expect(toggle).to_have_attribute('aria-expanded', 'true')
            page.locator('.ocr .split-backdrop').click(position={'x': 305, 'y': 60})
        else:
            assert page.locator('#ocr-aside').bounding_box()['y'] >= recognition['bottom']

        open_group('media')
        page.locator('#media-tab-edit').click()
        media = header('#media-tab-edit[aria-selected=true]')
        assert not page.locator('#view h1:not(.sr)').is_visible()
        assert [item['width'] for item in (generation, recognition, media)] == [generation['width']] * 3
        assert all(item['center'] and (not phone or item['belowIcons']) for item in (generation, recognition, media))

        open_group('chat')
        page.reload()
        page.locator('html[data-ready="1"]').wait_for(state='attached')
        open_group('recognition')
        pw.expect(page).to_have_url(live.url + '/#/ocr')
        open_group('media')
        pw.expect(page.locator('#media-tab-edit')).to_have_attribute('aria-selected', 'true')
        page.goto(live.url + '/#/photo')
        pw.expect(page).to_have_title('Фото — Студия')
        page.go_back()
        pw.expect(page.locator('#media-tab-edit')).to_have_attribute('aria-selected', 'true')
