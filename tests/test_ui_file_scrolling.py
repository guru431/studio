"""Дерево, редактор и предпросмотр файлов прокручиваются независимо."""
from pathlib import Path
import re

import httpx
import pytest

from browser import CHROMIUM_ARGS, find_browser, run_playwright

from fake_bridge import FakeMachine, pid
from scans import scan_pdf
from test_ui_browser import live, code_online

pw = pytest.importorskip('playwright.sync_api')
pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]


@pytest.mark.parametrize('engine', ['chromium', 'webkit'])
@pytest.mark.parametrize('width', [320, 1280])
def test_file_tree_and_content_keep_independent_scroll_positions(live, engine, width, tmp_path):
    login = f'file-scroll-{engine}-{width}'
    live.add_user(login, theme='dark' if width == 320 else 'light')
    files = {f'file-{number:03}.txt': b'line\n' * 400 for number in range(100)}
    files['preview.md'] = ('# Preview\n\n' + 'A paragraph.\n\n' * 200).encode()
    files['preview.pdf'] = scan_pdf('first page', 'second page')
    machine = FakeMachine({'alpha': {'files': files}})
    aid, bridge = code_online(live, login, machine)
    try:
        signed = httpx.post(live.url + '/login', data={'login': login, 'password': 'password-123'})
        assert signed.status_code == 303
        cookie = '; '.join(f'{key}={value}' for key, value in signed.cookies.items())
        with run_playwright(pw) as driver:
            kind = getattr(driver, engine)
            executable = find_browser() if engine == 'chromium' else kind.executable_path
            if not executable or not Path(executable).exists():
                pytest.skip(f'{engine} is not installed')
            browser = kind.launch(executable_path=executable, args=CHROMIUM_ARGS if engine == 'chromium' else [])
            try:
                with browser.new_context(viewport={'width': width, 'height': 800},
                        is_mobile=width == 320, has_touch=width == 320,
                        extra_http_headers={'Cookie': cookie}) as context:
                    page = context.new_page()
                    page.set_default_timeout(10000)
                    errors = []
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    page.goto(f'{live.url}/#/code/{aid}/{pid("alpha")}?tab=files')
                    pw.expect(page.locator('#code-files > li')).to_have_count(len(files))
                    tree = page.locator('.code-file-table')
                    header = page.locator('.code-file-columns')
                    header_top = header.bounding_box()['y']
                    tree.evaluate('(node) => { node.scrollTop = 300; }')
                    before = tree.evaluate('(node) => node.scrollTop')
                    assert before > 0, 'The tree must scroll within the available height'
                    assert abs(header.bounding_box()['y'] - header_top) <= 1
                    page.locator('#code-files li[data-name="file-012.txt"] > button.code-file-item').click()
                    page.locator('#code-editor').wait_for()
                    assert page.locator('#view').evaluate('(node) => node.scrollTop') == 0
                    if width == 1280:
                        assert abs(tree.evaluate('(node) => node.scrollTop') - before) <= 1
                        page.locator('#code-editor').evaluate('(node) => { node.scrollTop = 300; }')
                        assert tree.evaluate('(node) => node.scrollTop') == before
                        assert page.locator('#code-editor').evaluate('(node) => node.scrollTop') > 0
                        tree.evaluate('(node) => { node.scrollTop += 200; }')
                        assert page.locator('#code-editor').evaluate('(node) => node.scrollTop') == 300
                    else:
                        assert not tree.is_visible()
                        page.locator('#code-path button').first.click()
                        assert tree.is_visible()
                        assert abs(tree.evaluate('(node) => node.scrollTop') - before) <= 1
                    page.locator('#code-files li[data-name="preview.md"] > button.code-file-item').click()
                    pw.expect(page.locator('#code-editor')).to_be_hidden()
                    pw.expect(page.locator('#code-md-view button')).to_have_text(['Разметка', 'Исходный'])
                    # разметка строится кадрами: прокрутка — когда вся (иначе высоты ещё нет)
                    pw.expect(page.locator('#code-md p')).to_have_count(200)
                    tree_before_preview = tree.evaluate('(node) => node.scrollTop')
                    page.locator('#code-file').evaluate('(node) => { node.scrollTop = 300; }')
                    assert page.locator('#code-file').evaluate('(node) => node.scrollTop') > 0
                    if width == 1280:
                        assert tree.evaluate('(node) => node.scrollTop') == tree_before_preview
                    assert page.locator('#view').evaluate('(node) => node.scrollTop') == 0
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    page.screenshot(path=str(tmp_path / f'file-scroll-{engine}-{width}.png'))
                    page.locator('#code-path button').first.click()
                    page.set_viewport_size({'width': width, 'height': 500})
                    page.evaluate("document.documentElement.style.setProperty('--font-scale', '1.5')")
                    page.locator('#code-files li[data-name="preview.pdf"] > button.code-file-item').click()
                    image = page.locator('#code-pdf img')
                    pw.expect(image).to_have_attribute('src', re.compile(r'^blob:'))
                    pw.expect(image).to_have_js_property('complete', True)
                    assert image.evaluate('(node) => node.naturalWidth') > 0
                    pdf_tree = tree.evaluate('(node) => node.scrollTop')
                    document = page.locator('#code-file')
                    navigation = page.locator('.code-pdf-nav')
                    nav_top = navigation.bounding_box()['y']
                    document.evaluate('(node) => { node.scrollTop = 200; }')
                    assert document.evaluate('(node) => node.scrollTop') > 0
                    assert abs(navigation.bounding_box()['y'] - nav_top) <= 1
                    page.locator('#code-pdf-next').click()
                    pw.expect(page.locator('#code-pdf-page')).to_have_text('Страница 2 из 2')
                    page.locator('#code-pdf-prev').click()
                    pw.expect(page.locator('#code-pdf-page')).to_have_text('Страница 1 из 2')
                    if width == 1280:
                        assert tree.evaluate('(node) => node.scrollTop') == pdf_tree
                    assert page.locator('#view').evaluate('(node) => node.scrollTop') == 0
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    assert not errors
            finally:
                browser.close()
    finally:
        bridge.stop()
