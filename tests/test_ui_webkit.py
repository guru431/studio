"""Раздел «Код» в WebKit: касания и геометрия iPhone, не только узкое окно Chromium."""

import base64
import hashlib
import shutil
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import media_options
import media_spool
import media_workbench
from browser import document_errors, run_playwright

from fake_bridge import pid
from test_codex import CATALOG
from test_project_mirrors import computers
from test_ui_browser import CODE_CHAT_A, CODE_CHAT_B, code_online, code_three, live, visibility_js, wait_for
from test_ui_ocr_page import large_rotated_photo
from test_ui_project_mirrors import group

pw = pytest.importorskip("playwright.sync_api")
pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]


@pytest.fixture(scope="module")
def webkit():
    with run_playwright(pw) as driver:
        if not Path(driver.webkit.executable_path).is_file():
            pytest.skip("нет WebKit: .venv/Scripts/python -m playwright install webkit")
        browser = driver.webkit.launch()
        yield browser
        browser.close()


def test_mirror_folder_dialog_stays_inside_the_project_popup_on_iphone(webkit, live, computers):
    from agent.studio_agent import mirror

    login = "webkit-mirror-folder"
    live.add_user(login)
    source, first, second = computers
    second.pin = None
    second.real_catalog = True
    aid, left = code_online(live, login, first, "Source")
    target, right = code_online(live, login, second, "Destination")
    old_root, new_root = mirror.projects.list_roots(second.roots)
    moved = Path(new_root["path"]) / source.name
    shutil.copytree(source, moved)
    project = mirror.projects.project_id(second.roots, moved.parent, moved.name)
    origin = mirror.projects.list_roots(first.roots)[0]
    group(aid, (aid, pid(source.name), origin, source.name), (target, pid(source.name), old_root, source.name))
    try:
        signed = httpx.post(live.url + "/login", data={"login": login, "password": "password-123"})
        assert signed.status_code == 303
        cookie = "; ".join(f"{key}={value}" for key, value in signed.cookies.items())
        with webkit.new_context(viewport={"width": 320, "height": 680}, is_mobile=True, has_touch=True,
                                extra_http_headers={"Cookie": cookie}) as context:
            page = context.new_page()
            errors = document_errors(page)
            page.set_default_timeout(10000)
            page.goto(f"{live.url}/#/code/{aid}/{pid(source.name)}")
            page.locator('#code-project-mirror').tap()
            copies = page.locator('#code-mirror-copies')
            pw.expect(copies).to_contain_text('Папка не найдена')
            pw.expect(copies).to_contain_text('Найдена папка с тем же именем')
            copies.locator('.mirror-folder-edit').tap()
            dialog = page.locator('#mirror-folder-dialog')
            dialog.locator('select').select_option(project)
            fits(page)
            assert dialog.evaluate('node => node.scrollWidth <= innerWidth')
            dialog.get_by_role('button', name='Сохранить').tap()
            pw.expect(page.locator('#code-project-mirrors .status[aria-live]')).to_have_text('Папка зеркала изменена.')
            pw.expect(copies.locator('.mirror-copy-alert')).to_have_count(0)
            assert not errors
            assert not any(frame["op"] == "mirror_scan" for machine in (first, second) for frame in machine.requests)
    finally:
        left.stop()
        right.stop()


def test_media_resume_requests_fresh_cookies_on_iphone(webkit, live, tmp_path, monkeypatch):
    login = "webkit-media-resume"
    uid = live.add_user(login)
    root = tmp_path / "jobs"
    original = root / ("e" * 32)
    original.mkdir(parents=True)
    monkeypatch.setenv("STUDIO_MEDIA_WORKBENCH", str(root))
    monkeypatch.setattr(media_workbench, "time", SimpleNamespace(time=lambda: 1235))
    options = media_options.Download(urls=["https://example.com/playlist"], cookies=True,
                                     proxy="configured").model_dump(exclude={"proxy_url"})
    media_spool.write(original / "job.json", {"owner": uid, "kind": "download", "created": 1234,
                                              "download": options})
    media_spool.write(original / "status.json", {"state": "failed", "reason": "youtube_login"})
    media_spool.write(root / "worker.json", {"seen": 1235, "ready": True, "versions": {}, "gpu": []})
    signed = httpx.post(live.url + "/login", data={"login": login, "password": "password-123"})
    assert signed.status_code == 303
    cookie = "; ".join(f"{key}={value}" for key, value in signed.cookies.items())
    with webkit.new_context(viewport={"width": 320, "height": 680}, is_mobile=True,
                            has_touch=True, extra_http_headers={"Cookie": cookie}) as context:
        page = context.new_page()
        errors = document_errors(page)
        page.set_default_timeout(10000)
        page.goto(live.url + "/#/media")
        page.get_by_role("button", name="Продолжить загрузку").tap()
        dialog = page.get_by_role("dialog", name="Продолжить загрузку")
        dialog.get_by_role("button", name="Продолжить", exact=True).tap()
        assert dialog.is_visible()
        fits(page)
        dialog.get_by_label("Файл cookies").set_input_files(
            {"name": "cookies.txt", "mimeType": "text/plain", "buffer": b"fresh cookie file"})
        dialog.get_by_text("Без внешнего прокси").tap()
        dialog.get_by_role("button", name="Продолжить", exact=True).tap()
        page.locator("#media-download .media-status[data-state=queued]").wait_for()
        assert not errors
    resumed = media_workbench.continuation(original)
    assert media_spool.read(resumed / "job.json")["download"]["proxy"] == "direct"
    assert (resumed / "cookies.txt").read_bytes() == b"fresh cookie file"


@pytest.fixture
def iphone(webkit, live, request):
    width, height = request.param
    login = "webkit-" + hashlib.sha256(request.node.name.encode()).hexdigest()[:12]
    live.add_user(login)
    machine = code_three()
    machine.projects["alpha"]["files"] = {"README.md": b"# Hello\n\nPreview text", "src/app.py": b"print(1)\n"}
    machine.projects.update({f"project-{n:02}": {} for n in range(40)})
    machine.projects["zulu"] = {}
    aid, bridge = code_online(live, login, machine)
    try:
        signed = httpx.post(live.url + "/login", data={"login": login, "password": "password-123"})
        assert signed.status_code == 303
        # WebKit не отправляет Secure cookie по HTTP localhost. Только тестовый контекст
        # получает заголовок своей действительной сессии; защита cookie приложения прежняя.
        cookie = "; ".join(f"{key}={value}" for key, value in signed.cookies.items())
        with webkit.new_context(viewport={"width": width, "height": height}, is_mobile=True,
                                has_touch=True, device_scale_factor=3,
                                extra_http_headers={"Cookie": cookie}) as context:
            page = context.new_page()
            page.studio_machine = machine
            page.studio_bridge = bridge
            page.studio_cookie = cookie
            page.set_default_timeout(10000)
            errors = document_errors(page)
            page.goto(live.url + "/#/code")
            page.locator("#code-projects li[data-pid]").first.wait_for()
            yield page, aid
            assert not errors
    finally:
        bridge.stop()


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("iphone", [(320, 740), (1280, 800)], indirect=True)
def test_native_tool_forms_accept_taps_and_show_results(iphone):
    page, _ = iphone
    page.goto(page.url.split('/#')[0] + "/#/myfiles")
    page.locator("#myfiles-tools").tap()
    panel = page.locator("#studio-tools")
    panel.locator("#tool-operation").select_option("report")
    panel.locator("input[type=file]").set_input_files({
        "name": "table.csv", "mimeType": "text/csv", "buffer": b"Team,Cost\nRed,1\nBlue,2"})
    panel.locator("select[multiple]").last.select_option("Cost")
    panel.get_by_role("button", name="Добавить условие").tap()
    panel.locator(".table-filter input").fill("Blue")
    panel.get_by_role("button", name="Предпросмотр").tap()
    pw.expect(panel.locator(".tool-table tbody")).to_have_text("Blue2")
    assert panel.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    panel.locator("#tool-operation").select_option("document")
    panel.locator("textarea").fill("# Notes")
    panel.locator("#tool-run").tap()
    pw.expect(panel.locator("a[download]")).to_have_text("document.docx")
    panel.locator(".dialog-close").tap()
    page.goto(page.url.split('/#')[0] + "/#/ocr?pdf=png")
    page.locator("#pdf-dpi").fill("150")
    page.locator("#pdf-pages").fill("2")
    pw.expect(page.locator("#pdf-operation")).to_be_visible()
    page.locator("#pdf-operation").select_option("compress")
    page.locator("#pdf-quality").select_option("screen")
    fits(page)


#: куда пришлись касания: цели touchstart/touchend/click в фазе захвата (журнал — с последнего tap_state)
TAP_LOG = """() => {
  window.__taps = [];
  if (!window.__tapLog) {
    window.__tapLog = true;
    for (const type of ['touchstart', 'touchend', 'click']) addEventListener(type, (event) => {
      const t = event.target instanceof Element ? event.target : null;
      window.__taps?.push([type, t && (t.id || t.tagName), t?.getAttribute('href') || t?.dataset.section || '',
        Math.round(performance.now())]);
    }, true);
  }
  return true;
}"""
#: состояние при сбое: адрес, текущая вкладка, лист «Ещё» и меню, фокус, цель касания и что под её серединой сейчас
TAP_STATE = """(selector) => {
  const node = document.querySelector(selector), box = node?.getBoundingClientRect();
  const under = box && document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
  const name = (n) => n && (n.id || `${n.tagName}.${n.className}`);
  return { hash: location.hash, now: Math.round(performance.now()),
    current: [...document.querySelectorAll('#rail [aria-current=page]')].map(name),
    moreLabel: document.querySelector('#mobile-more-label')?.textContent,
    sheetOpen: !!document.querySelector('#mobile-sections[open]'), menuHidden: document.getElementById('menu')?.hidden,
    modal: [...document.querySelectorAll('dialog[open]')].map(name), active: name(document.activeElement),
    target: box && [box.x, box.y, box.width, box.height].map(Math.round), under: name(under), taps: window.__taps };
}"""


@contextmanager
def tap_state(page, selector):
    """Касание и ожидание его итога; сбой — с состоянием страницы (TAP_STATE), чтобы искать гонку по нему."""
    page.evaluate(TAP_LOG)
    try:
        yield
    except (AssertionError, pw.Error) as error:
        state = page.evaluate(TAP_STATE, selector)
        raise AssertionError(f"{error}\nсостояние после касания {selector}: {state}") from error


def test_webkit_resizes_a_photo_with_its_exif_orientation(webkit, live, large_rotated_photo):
    with webkit.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True) as context:
        page = context.new_page()
        page.goto(live.url + "/login")
        dims = page.evaluate("""async data => {
          const { resizePhoto, DOCUMENT_PHOTO_SIDE } = await import('/static/js/resize-photo.js');
          const photo = new File([Uint8Array.from(atob(data), c => c.charCodeAt(0))], 'portrait.jpg', {type: 'image/jpeg'});
          const resized = await resizePhoto(photo, DOCUMENT_PHOTO_SIDE, true);
          const url = URL.createObjectURL(resized);
          try {
            const image = new Image(); image.src = url; await image.decode();
            return [image.naturalWidth, image.naturalHeight, resized.size < photo.size];
          } finally { URL.revokeObjectURL(url); }
        }""", base64.b64encode(large_rotated_photo).decode("ascii"))
    assert dims == [500, 2200, True]


def device_look(page, *, font=None, scale=None):
    """Шрифт и масштаб этого устройства — касаниями в «Настройки → Оформление»; затем прежний адрес."""
    back = page.url
    page.goto(back.split('/#')[0] + '/#/settings/appearance')
    page.locator('#appearance-scale').wait_for()
    if font is not None:
        page.locator('#appearance-font').evaluate("(slider, v) => {slider.value = v; slider.dispatchEvent(new Event('input'));}",
                                                  str(font))
    if scale is not None:
        page.locator('#appearance-scale').select_option(str(scale))
    page.goto(back)


def open_mobile_nav_editor(page):
    """Настройка нижней панели из «Настройки → Оформление» (в меню аватара её больше нет)."""
    page.goto(page.url.split('/#')[0] + '/#/settings/appearance')
    page.locator('#appearance-mobile-nav-open').tap()


@pytest.mark.parametrize('iphone', [(320, 740), (393, 852)], indirect=True)
def test_mobile_more_keeps_all_sections_reachable_at_large_font(iphone):
    from test_ui_mobile_navigation import NAV_GEOMETRY

    page, _ = iphone
    device_look(page, font=150)
    page.locator("#code-projects li[data-pid]").first.wait_for()
    for theme in ('light', 'dark'):
        page.evaluate('theme => {document.documentElement.dataset.theme = theme;}', theme)
        for section, route in [('recognition', 'transcribe'), ('media', 'media'), ('translate', 'translate'),
                               ('cleaner', 'cleaner'), ('owui', 'owui')]:
            with tap_state(page, '#mobile-more'):
                page.locator('#mobile-more').tap()
                pw.expect(page.locator('#mobile-sections')).to_be_visible()
            link = page.locator(f'#mobile-section-links a[data-section="{section}"]')
            name = link.locator('> span:last-child').evaluate('e => e.firstChild.textContent')
            with tap_state(page, f'#mobile-section-links a[data-section="{section}"]'):
                link.tap()
                pw.expect(page.locator('#mobile-sections')).not_to_be_visible()
                pw.expect(page).to_have_url(page.url.split('/#')[0] + '/#/' + route)
                pw.expect(page.locator('#mobile-more')).to_have_attribute('aria-current', 'page')
                pw.expect(page.locator('#mobile-more-label')).to_have_text('Ещё: ' + name)
                geometry = page.evaluate(NAV_GEOMETRY)
                assert not geometry['overlaps'] and all(label['inside'] and label['hit'] for label in geometry['labels']), \
                    geometry
            fits(page)
    open_mobile_nav_editor(page)
    page.locator('#mobile-nav-mode-all').tap()
    page.locator('#mobile-nav-save').tap()
    pw.expect(page.locator('#mobile-sections')).not_to_be_visible()
    pw.expect(page.locator('#rail a.tab:visible')).to_have_count(8)
    pw.expect(page.locator('#mobile-more')).not_to_be_visible()
    geometry = page.evaluate(NAV_GEOMETRY)
    assert not geometry['overlaps'] and all(label['inside'] for label in geometry['labels'])
    page.locator('#rail a[data-section=generation]').tap()
    page.locator('#view .section-tabs a[data-section=video]').tap()
    pw.expect(page.locator('#view .section-tabs a[data-section=video]')).to_have_attribute('aria-current', 'page')
    page.reload()
    page.locator('#mobile-more').wait_for(state='attached')
    pw.expect(page.locator('#rail a.tab:visible')).to_have_count(8)
    open_mobile_nav_editor(page)
    page.locator('#mobile-nav-mode-compact').tap()
    page.locator('#mobile-nav-save').tap()
    # редактор из настроек: «Сохранить» закрывает окно целиком, листа «Ещё» после него нет (d944002b)
    pw.expect(page.locator('#mobile-sections')).not_to_be_visible()
    pw.expect(page.locator('#rail a.tab:visible')).to_have_count(3)
    pw.expect(page.locator('#appearance-mobile-nav-open')).to_be_focused()
    page.goto(page.url.split('/#')[0] + '/#/ocr')
    pw.expect(page.locator('#mobile-more')).to_have_attribute('aria-current', 'page')
    fits(page)


@pytest.mark.parametrize('iphone', [(852, 393)], indirect=True)
def test_landscape_iphone_keeps_rail_and_content_out_of_the_notch(iphone):
    """Ландшафт iPhone (> 760 px — настольный рельс): вкладки и содержимое не под вырезом.
    Playwright не эмулирует вырез: безопасные поля подставлены в переменные, которые CSS берёт из env()."""
    page, _ = iphone
    page.evaluate("""() => { const s = document.documentElement.style;
      s.setProperty('--safe-left', '59px'); s.setProperty('--safe-right', '59px'); }""")
    geometry = page.evaluate("""() => {
      const rail = document.querySelector('#rail'), view = document.querySelector('#view');
      const boxes = [...rail.querySelectorAll('.tab, #avatar, #jobs, #search-open, .logo')]
        .map(e => e.getBoundingClientRect()).filter(r => r.width);
      const r = view.getBoundingClientRect();
      return {column: getComputedStyle(rail).flexDirection === 'column', railRight: rail.getBoundingClientRect().right,
        left: Math.min(...boxes.map(b => b.left)), viewLeft: r.left,
        contentRight: r.right - parseFloat(getComputedStyle(view).paddingRight), width: innerWidth};
    }""")
    assert geometry['column'], geometry
    assert geometry['left'] >= 59 and geometry['viewLeft'] >= geometry['railRight'] - 1, geometry
    assert geometry['contentRight'] <= geometry['width'] - 59 + 1, geometry
    fits(page)
    page.locator('#avatar').tap()
    menu = page.locator('#menu').bounding_box()
    assert menu['x'] >= geometry['railRight'] - 1, menu
    page.locator('#jobs').tap()
    panel = page.locator('#jobs-panel').bounding_box()
    assert panel['x'] >= geometry['railRight'] - 1 and panel['x'] + panel['width'] <= geometry['width'], panel


@pytest.mark.parametrize('iphone', [(393, 852)], indirect=True)
def test_touch_targets_reach_44px_and_phone_scale_stays_readable(iphone):
    """Касание: значки, «×» вкладки, малые кнопки и ссылки-кнопки ловят палец в квадрате 44 px без
    изменения раскладки; масштаб интерфейса на сенсорном экране — не меньше 75%."""
    page, _ = iphone
    assert page.evaluate("matchMedia('(pointer: coarse)').matches")
    hits = page.evaluate("""() => {
      const host = document.createElement('div');
      host.style.cssText = 'position:fixed;top:300px;left:40px;display:flex;align-items:center;gap:40px;z-index:99';
      host.innerHTML = '<button class="icon-btn" id="h-icon">i</button>'
        + '<span class="code-tab"><button class="code-tab-close" id="h-close">×</button></span>'
        + '<button class="btn btn-sm" id="h-small">s</button><button class="btn-link" id="h-link">l</button>';
      document.body.append(host);
      const out = {};
      for (const b of host.querySelectorAll('button')) {
        const r = b.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
        out[b.id] = [[x, y - 21], [x, y + 21], [x - 21, y], [x + 21, y]]
          .every(([px, py]) => document.elementFromPoint(px, py)?.closest('#' + b.id));
      }
      host.remove(); return out;
    }""")
    assert all(hits.values()), hits
    page.evaluate("localStorage.setItem('studio-ui-scale', '50')")
    page.reload()
    page.locator('#code-projects li[data-pid]').first.wait_for()
    assert page.evaluate("document.documentElement.style.zoom") == '0.75'
    page.goto(page.url.split('/#')[0] + '/#/settings/appearance')
    page.locator('#appearance-scale').wait_for()
    allowed = page.locator('#appearance-scale option:not([disabled])').evaluate_all('o => o.map(e => e.value)')
    assert allowed == ['75', '80', '85', '90', '95', '100'] and page.locator('#appearance-scale').input_value() == '75'
    fits(page)


@pytest.mark.parametrize('iphone', [(320, 740)], indirect=True)
def test_settings_direct_link_and_reload_reveal_inherited_visibility(iphone):
    source, _ = iphone
    with source.context.new_page() as page:
        page.goto(source.url.split('/#')[0] + '/#/settings/other')     # прежний адрес «Прочего» — на «Защиту»
        pw.expect(page).to_have_url(source.url.split('/#')[0] + '/#/settings/security')
        for reload in (False, True):
            if reload:
                page.reload()
            for selector in ('#pw-current', '#lock-timeout-unit'):
                pw.expect(page.locator(selector)).to_be_visible()
                assert page.locator(selector).evaluate('node => getComputedStyle(node).visibility') == 'visible'
            page.locator('#lock-timeout-unit').select_option('60')
            fits(page)
        page.evaluate("""async () => {
          const {api} = await import('/static/js/api.js');
          await api('POST', '/api/me/screen-lock', {enabled:true});
          await api('PUT', '/api/me/pin', {password:'password-123', pin:'2580'});
          await api('POST', '/api/lock/now');
        }""")
        page.reload()
        pw.expect(page.locator('#lock-pin')).to_be_visible()
        pw.expect(page.locator('#pw-current')).not_to_be_visible()
        for digit in '2580':
            page.locator(f'#lock-pin [data-digit="{digit}"]').tap()
        page.locator('#lock-pin-ok').tap()
        pw.expect(page.locator('#pw-current')).to_be_visible()
        pw.expect(page.locator('#lock-timeout-unit')).to_be_visible()


@pytest.mark.parametrize('iphone', [(320, 740)], indirect=True)
def test_large_markdown_worker_keeps_mobile_history_and_bottom_position(iphone):
    page, aid = iphone
    text = ('Paragraph with [reference][ref].\n\n```python\nprint("safe")\n```\n\n' * 150
            + '[ref]: https://example.org/reference\n')
    page.studio_machine.projects['alpha']['chats'][CODE_CHAT_A]['messages'] = [
        {'id': 'large-answer', 'role': 'assistant', 'text': text, 'steps': [], 'time': 1}]
    page.goto(page.url.split('/#')[0] + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}")
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    assert page.locator('.md-part').count() > 1
    assert page.locator('#code-feed pre code .hljs-string').count() == 150
    assert page.locator('#code-feed a[href="https://example.org/reference"]').count() == 150
    assert page.locator('#code-feed pre .copy').count() == 150
    assert page.locator('#view').evaluate('node => node.scrollHeight-node.clientHeight-node.scrollTop < 2')
    fits(page)


@pytest.mark.parametrize('iphone', [(320, 740), (393, 852), (852, 393)], indirect=True)
def test_session_starters_and_search_switch_fit_in_rows(iphone, tmp_path):
    import bridge
    from test_ui_opencode import CATALOG as OPENCODE

    page, aid = iphone
    machine = page.studio_machine
    machine.codex, machine.opencode, machine.chat_search = CATALOG, OPENCODE, True
    bridge.LINKS[aid].hello.update(codex=CATALOG, opencode=OPENCODE, chat_search=True)
    page.evaluate("""async () => {
      const {api} = await import('/static/js/api.js');
      await api('PATCH', '/api/me', {code_defaults: {
        opencode: {priority: 1}, codex: {priority: 2}, claude: {priority: 3}}});
    }""")
    page.reload()
    page.locator('#code-projects li[data-pid]').first.wait_for()
    page.goto(page.url.split('/#')[0] + f"/#/code/{aid}/{pid('alpha')}?tab=new")
    page.locator('#code-new-opencode').wait_for()
    assert page.locator('.code-new-chat').evaluate_all('buttons => buttons.map(b => b.id)') == [
        'code-new-opencode', 'code-new-codex', 'code-new-chat']
    assert page.locator('.code-chat-starters').evaluate("""row => {
      const r = row.getBoundingClientRect(), buttons = [...row.children].map(b => b.getBoundingClientRect());
      return buttons.every(b => Math.abs(b.top-buttons[0].top)<1 && b.left>=r.left && b.right<=r.right+1)
        && row.scrollWidth<=row.clientWidth;
    }""")
    switch = page.get_by_role('switch', name='Поиск по содержимому')
    pw.expect(switch).not_to_be_checked()
    for label in ['По заголовкам', 'По содержимому']:
        pw.expect(switch).to_have_text(label)
        assert page.locator('.code-session-search').evaluate("""row => {
          const input = row.querySelector('input').getBoundingClientRect(), mode = row.querySelector('button').getBoundingClientRect();
          return mode.left>=input.right && Math.abs(mode.top+mode.height/2-input.top-input.height/2)<1
            && input.width>=60 && row.scrollWidth<=row.clientWidth;
        }""")
        fits(page)
        if label == 'По заголовкам':
            switch.tap()
    page.screenshot(path=str(tmp_path / f'session-picker-webkit-{page.viewport_size["width"]}.png'))


@pytest.mark.parametrize("iphone", [(393, 852)], indirect=True)
@pytest.mark.parametrize("resume", ["warm", "cold", "locked"])
def test_push_target_opens_its_project_over_the_saved_workspace(iphone, resume):
    page, aid = iphone
    machine = page.studio_machine
    machine.projects["beta"]["chats"][CODE_CHAT_B] = machine.projects["alpha"]["chats"].pop(CODE_CHAT_B)
    root = page.url.split('/#')[0]
    page.goto(root + f'/#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
    pw.expect(page.locator('#code-chat')).to_have_attribute('data-loaded', '1')
    page.wait_for_function("""pid => fetch('/api/code/workspace').then(r => r.json())
        .then(ws => ws.place?.pid === pid)""", arg=pid('alpha'))
    target = root + f'/#/code/{aid}/{pid("beta")}/{CODE_CHAT_B}'
    if resume == 'locked':
        page.evaluate("""async () => {
          const {api} = await import('/static/js/api.js');
          await api('POST', '/api/me/screen-lock', {enabled: true});
          await api('PUT', '/api/me/pin', {password: 'password-123', pin: '2580'});
          await api('POST', '/api/lock/alive', {touch: true});
          await api('POST', '/api/lock/now');
        }""")
    if resume == 'warm':
        page.evaluate('url => location.assign(url)', target)
    else:
        page.goto(target)
    if resume == 'locked':
        pw.expect(page.locator('#lock-pin')).to_be_visible()
        assert page.url == target
        for digit in '2580':
            page.locator(f'#lock-pin [data-digit="{digit}"]').tap()
        page.locator('#lock-pin-ok').tap()
        pw.expect(page.locator('#lock')).not_to_be_visible()
    pw.expect(page.locator('#code-chat')).to_have_attribute('data-loaded', '1')
    pw.expect(page.locator('#code-chat')).to_have_attribute('data-chat', CODE_CHAT_B)
    pw.expect(page.locator('#code-place .code-place-project')).to_have_text('beta')
    pw.expect(page.locator('.code-tab[aria-selected="true"]')).to_have_attribute('data-chat', CODE_CHAT_B)
    assert page.url == target
    fits(page)


@pytest.mark.parametrize("iphone", [(320, 740), (393, 852)], indirect=True)
def test_file_operations_accept_phone_taps(iphone, tmp_path):
    import bridge

    page, aid = iphone
    page.studio_machine.file_operations = True
    bridge.LINKS[aid].hello["file_operations"] = True
    page.reload()
    page.goto(page.url.split('/#')[0] + f'/#/code/{aid}/{pid("alpha")}?tab=files')
    page.locator('#code-new-folder').tap()
    page.locator('#code-file-operation-path').fill('phone')
    page.locator('#code-file-operation-submit').tap()
    folder = page.locator('#code-files li[data-path="phone"]')
    pw.expect(folder).to_be_visible()
    menu = folder.locator('> .code-file-menu')
    pw.expect(menu).to_be_in_viewport()
    menu.tap()
    page.locator('#code-file-actions [data-action="create_file"]').tap()
    page.locator('#code-file-operation-path').fill('a.txt')
    page.locator('#code-file-operation-submit').tap()
    pw.expect(page.locator('#code-file-operation[open]')).to_have_count(0)
    folder.locator('> .code-file-item').tap()
    child = page.locator('#code-files li[data-path="phone/a.txt"]')
    pw.expect(child).to_be_visible()
    page.locator('.code-file-table').evaluate('table => table.scrollLeft = 0')
    pw.expect(child.locator('> .code-file-menu')).to_be_in_viewport()
    fits(page)
    page.screenshot(path=str(tmp_path / 'file-operations-phone.png'))
    folder.locator('> .code-file-menu').tap()
    page.locator('#code-file-actions [data-action="delete"]').tap()
    pw.expect(page.locator('#code-file-operation')).to_contain_text('всё её содержимое')
    fits(page)
    page.screenshot(path=str(tmp_path / 'file-delete-phone.png'))
    page.locator('#code-file-operation-submit').tap()
    pw.expect(folder).to_have_count(0)
    assert not any(path.startswith('phone/') for path in page.studio_machine.projects['alpha']['files'])


@pytest.mark.parametrize("iphone", [(320, 740), (375, 812), (393, 852)], indirect=True)
def test_code_file_hints_and_held_queue_accept_phone_taps(iphone, tmp_path):
    import bridge

    page, aid = iphone
    machine = page.studio_machine
    machine.file_suggestions = machine.queue_edit = True
    bridge.LINKS[aid].hello.update(file_suggestions=True, queue_edit=True)
    if page.viewport_size["width"] == 375:
        machine.codex = {"version": "1", "models": [{"id": "gpt-6.2-sol", "label": "gpt-6.2-sol"}], "efforts": ["xhigh"]}
        bridge.LINKS[aid].hello["codex"] = machine.codex
        machine.projects["alpha"]["chats"][CODE_CHAT_A].update(engine="codex", settings={
            "model": "gpt-6.2-sol", "effort": "xhigh", "access": "danger-full-access"})
    machine.script = [{"k": "text", "text": "Работаю"}]
    page.reload()
    page.goto(page.url.split('/#')[0] + f'/#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
    pw.expect(page.locator('#code-chat')).to_have_attribute('data-loaded', '1')
    page.locator('#code-text').fill('@app')
    page.locator('#code-file-options button').first.tap()
    pw.expect(page.locator('#code-text')).to_have_value('src/app.py ')
    page.locator('#code-text').fill('Основная задача')
    page.locator('#code-send').tap()
    pw.expect(page.locator('#code-chat')).to_have_attribute('data-running', '1')
    delivery = page.locator('#code-delivery-pick')
    pw.expect(delivery).to_have_accessible_name('Когда передать сообщение: Уточнить сейчас')
    pw.expect(delivery).to_have_text('Сейчас', use_inner_text=True)
    page.locator('#code-composer').screenshot(path=str(tmp_path / 'active-composer.png'))
    delivery.tap()
    page.get_by_role('menuitemradio', name='После текущей задачи').tap()
    pw.expect(delivery).to_have_accessible_name('Когда передать сообщение: После текущей задачи')
    pw.expect(delivery).to_have_text('Потом', use_inner_text=True)
    assert page.locator('#code-composer .composer-bar').evaluate("""bar => {
      const style = document.documentElement.style;
      const fits = [1, 1.5].every(scale => {
        style.setProperty('--font-scale', scale);
        const buttons = [...bar.querySelectorAll('button')].map(b => b.getBoundingClientRect());
        const {top, bottom, right} = bar.getBoundingClientRect();
        return buttons.length === 6 && buttons.every((b, i) => b.width >= 24 && b.right <= right + 1
          && (!i || b.left >= buttons[i-1].right) && Math.abs(b.top + b.bottom - top - bottom) < 2);
      });
      style.removeProperty('--font-scale');
      return fits;
    }""")
    page.locator('#code-text').fill('После задачи')
    page.locator('#code-send').tap()
    page.locator('button[aria-label="Изменить ожидающее задание"]').tap()
    page.locator('.code-queue-text').fill('Исправлено на телефоне')
    pw.expect(page.locator('#code-send')).to_be_disabled()
    fits(page)
    page.screenshot(path=str(tmp_path / 'code-tools-phone.png'))
    page.locator('.code-queue-actions button').first.tap()
    pw.expect(page.locator('.code-queue-preview')).to_have_text('Исправлено на телефоне')
    page.locator('#code-stop').tap()
    pw.expect(page.locator('#code-chat')).to_have_attribute('data-running', '0')


@pytest.mark.parametrize("iphone", [(852, 393)], indirect=True)
def test_landscape_navigation_reaches_every_section_and_profile(iphone, tmp_path):
    page, _ = iphone
    page.locator('#rail').evaluate('rail => { rail.scrollTop = rail.scrollHeight; }')
    avatar = page.locator('#avatar').bounding_box()
    assert avatar['y'] >= 0 and avatar['y'] + avatar['height'] <= 393
    sections = page.locator('#rail .tab').evaluate_all('tabs => tabs.map(t => t.dataset.section)')
    for section in sections:
        tab = page.locator(f'#rail [data-section="{section}"]')
        with tap_state(page, f'#rail [data-section="{section}"]'):
            tab.tap()
            pw.expect(tab).to_have_attribute('aria-current', 'page')
        pw.expect(page.locator('#view')).not_to_be_empty()
        fits(page)
    with tap_state(page, '#search-open'):
        page.locator('#search-open').tap()
        page.locator('#search-q').wait_for()
    with tap_state(page, '#jobs'):
        page.locator('#jobs').tap()
        pw.expect(page.locator('#jobs-panel')).to_be_visible()
    with tap_state(page, '#jobs-close'):
        page.locator('#jobs-close').tap()
        pw.expect(page.locator('#jobs-panel')).not_to_be_visible()
    menu = page.locator('#menu')
    with tap_state(page, '#avatar'):
        page.locator('#avatar').tap()
        pw.expect(menu).to_be_visible()
    box = menu.bounding_box()
    assert box['y'] >= 0 and box['y'] + box['height'] <= 393
    page.screenshot(path=str(tmp_path / 'landscape-navigation.png'))
    with tap_state(page, '#menu a[href="#/settings"]'):
        page.locator('#menu a[href="#/settings"]').tap()
        pw.expect(page).to_have_url(page.url.split('/#')[0] + '/#/settings')
        pw.expect(menu).not_to_be_visible()


@pytest.mark.parametrize("iphone", [(320, 740), (393, 852)], indirect=True)
def test_project_opens_by_tapping_empty_area_of_either_line(iphone):
    page, aid = iphone
    for name, line in [('beta', 'heading'), ('alpha', 'summary')]:
        if page.locator('#code-panel-toggle').is_visible() and not page.locator('.code-ws').evaluate(
                "el=>el.classList.contains('panel-open')"):
            page.locator('#code-panel-toggle').tap()
        row = page.locator(f'#code-projects li[data-pid="{pid(name)}"] .code-project')
        row.scroll_into_view_if_needed()
        position = row.evaluate("""(row, line) => {
          const band = row.querySelector('.code-project-' + line).getBoundingClientRect();
          const heading = line === 'heading';
          const last = heading ? row.querySelector('.code-project-metrics')
            : row.querySelector('.code-project-summary').lastElementChild;
          const left = last.getBoundingClientRect().right;
          const right = band.right;
          // WebKit can snap a tap at the edge of the gap to a nearby link.
          const x = Math.round((left + right) / 2);
          const y = Math.round(band.top + band.height / 2);
          const target = document.elementFromPoint(x, y);
          return left < right && row.contains(target) && !target.closest('a, button') ? [x, y] : null;
        }""", line)
        assert position is not None, line
        page.touchscreen.tap(*position)
        pw.expect(page.locator('.code-place-project')).to_have_text(name)
        fits(page)
    assert not any(r['op'] == 'turn' for r in page.studio_machine.requests)


@pytest.mark.parametrize("iphone", [(320, 740), (393, 852), (852, 393)], indirect=True)
def test_git_popup_fits_and_respects_busy_chat(iphone, tmp_path, monkeypatch):
    page, aid = iphone
    machine = page.studio_machine
    machine.projects['alpha']['git'].update(branch='release/iphone-toolbar-long-branch',
        upstream='origin/release/iphone-toolbar-long-branch', ahead=12, behind=3)
    base = page.url.split('/#')[0] + f"/#/code/{aid}/{pid('alpha')}"
    page.goto(base + '?tab=git')
    page.locator('#code-git .code-git-branch').wait_for()
    pw.expect(page.locator('.code-git-actions')).to_have_count(0)
    assert page.locator('.code-project-tools button').evaluate_all('buttons=>buttons.map(b=>b.id)') == [
        'code-repo-status', 'code-project-readme', 'code-project-mirror', 'code-project-access', 'code-tab-files', 'code-tab-chat']
    if page.viewport_size['width'] <= 760:
        for control in page.locator('.code-views button, #code-repo-status').all():
            pw.expect(control).to_be_visible()
        layout = page.locator('.code-head').evaluate("""head => {
          const box = selector => head.querySelector(selector).getBoundingClientRect();
          const center = r => r.top + r.height / 2;
          const name = box('.code-place-project'), toggle = box('#code-panel-toggle');
          const icons = document.querySelector('.refresh-toggle').getBoundingClientRect();
          const buttons = [...head.querySelectorAll('.code-views button')].map(b => b.getBoundingClientRect());
          const status = box('#code-repo-status');
          return { nameFits: Math.abs(center(name) - center(toggle)) < 2 && name.width > 20
              && Math.abs(center(name) - center(icons)) < 8 && name.right <= icons.left,
            buttonsFit: status.left >= 0 && status.right <= buttons[0].left && status.width > 0
              && buttons.every((b, i) => b.left >= 0 && b.right <= innerWidth
              && Math.abs(center(b) - center(status)) < 2
              && (!i || b.left >= buttons[i-1].right)) };
        }""")
        assert layout == {'nameFits': True, 'buttonsFit': True}, layout
    page.locator('#code-repo-status').tap()
    pw.expect(page.locator('#code-git-dialog')).to_be_visible()
    buttons = page.locator('.code-git-actions button')
    pw.expect(buttons).to_have_count(4)
    for button in buttons.all():
        pw.expect(button).to_be_enabled()
    machine.script = [{"k": "text", "text": "Готово"}, {"k": "done", "status": "done"}]
    turn_arrived, accept_turn = threading.Event(), threading.Event()
    handle = machine.handle

    def delayed_turn(req):
        if req['op'] == 'turn':
            turn_arrived.set()
            assert accept_turn.wait(10), 'тест не разрешил приём хода'
        return handle(req)

    monkeypatch.setattr(machine, 'handle', delayed_turn)
    try:
        page.locator('#code-git-commit').tap()
        pw.expect(page.locator('#code-feed .code-msg.user')).to_have_count(1)
        assert turn_arrived.wait(5), 'ход не дошёл до моста'
        assert not [r for r in machine.requests if r['op'] == 'turn']
    finally:
        accept_turn.set()
    wait_for(lambda: len([r for r in machine.requests if r['op'] == 'turn']) == 1)
    pw.expect(page.locator('#code-feed')).to_contain_text('Готово')
    page.locator('#code-chat[data-loaded="1"][data-running="0"]').wait_for()
    [first] = [r for r in machine.requests if r['op'] == 'turn']
    assert first['chat'] not in (CODE_CHAT_A, CODE_CHAT_B) and first['project'] == pid('alpha')
    machine.script = [{"k": "text", "text": "В работе"}]
    page.locator('#code-text').fill('Продолжай работу')
    page.locator('#code-send').tap()
    pw.expect(page.locator('#code-feed')).to_contain_text('В работе')
    page.locator('#code-text').fill('Черновик')
    page.locator('#code-repo-status').tap()
    pw.expect(page.locator('.code-git-hint')).to_contain_text('Дождитесь')
    for button in buttons.all():
        pw.expect(button).to_be_disabled()
    page.locator('#code-git-commit').evaluate('b=>b.click()')
    assert len([r for r in machine.requests if r['op'] == 'turn']) == 2
    geometry = page.locator('.code-git-actions').evaluate("""toolbar => {
      const r=toolbar.closest('.project-popup').getBoundingClientRect(), buttons=[...toolbar.querySelectorAll('button')].map(b=>b.getBoundingClientRect());
      return buttons.every(b=>b.left>=r.left && b.right<=r.right+1 && b.top>=r.top && b.bottom<=r.bottom)
        && toolbar.scrollWidth<=toolbar.clientWidth && r.left>=0 && r.right<=innerWidth;
    }""")
    assert geometry
    fits(page)
    page.screenshot(path=str(tmp_path / 'git-toolbar.png'))


@pytest.mark.parametrize("iphone", [(320, 740), (393, 852)], indirect=True)
def test_project_summary_footer_stays_visible_and_accepts_taps(iphone, tmp_path):
    import bridge
    from fake_bridge import T0

    page, aid = iphone
    bridge.LINKS[aid].hello["project_summary"] = True
    page.studio_machine.projects['alpha']['summary'] = {"git": "ok", "changed": 0, "unpushed": 0,
        "modified": T0, "checked_at": T0, "github": {"state": "behind", "behind": 12, "ahead": 0},
        "remotes": [{"name": "cld", "state": "behind", "behind": 3, "ahead": 0},
                    {"name": "upstream", "state": "behind", "behind": 10, "ahead": 0}]}
    page.studio_machine.projects['beta']['summary'] = {"git": "ok", "checked_at": T0, "github": None,
                                                      "code_bytes": 12, "code_size_version": 3}
    page.reload()
    page.locator('#code-project-updated').filter(has_text='Обновлено:').wait_for()
    button = page.locator('#code-project-sort-open')
    gh = page.locator('.code-project-github')
    pw.expect(gh).to_have_text('GitHub ↓12')
    assert gh.evaluate("""e => {const r=e.getBoundingClientRect(), row=e.parentElement.getBoundingClientRect();
      return r.left>=row.left && r.right<=row.right && e.title.includes('отстаёт на 12');}""")
    remote = page.locator('.code-project-remote')
    pw.expect(remote).to_have_text('cld ↓3')
    assert remote.evaluate("""e => {const r=e.getBoundingClientRect(), row=e.parentElement.getBoundingClientRect();
      return r.left>=row.left && r.right<=row.right && e.title.includes('без fetch');}""")
    page.screenshot(path=str(tmp_path / f'github-webkit-{page.viewport_size["width"]}.png'))

    def position():
        return button.evaluate("""e => {const r=e.getBoundingClientRect();
          const body=document.querySelector('.code-panel-body').getBoundingClientRect();
          const footer=document.querySelector('.code-panel-footer').getBoundingClientRect();
          return [r.top, r.bottom <= innerHeight && body.bottom <= footer.top + 1
            && e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))];} """)

    before = position()
    assert page.locator('#code-project-refresh').count() == 0
    assert page.locator('#refresh-app').is_visible()
    page.locator('.code-panel-body').evaluate('e=>e.scrollTop=e.scrollHeight')
    after = position()
    assert before[1] and after[1] and abs(before[0] - after[0]) < 1
    for value, label, name in [('private', 'Сначала приватные', 'beta'), ('public', 'Сначала публичные', 'alpha'),
                               ('code_bytes', 'По размеру кода', 'beta')]:
        page.locator('#code-project-sort-open').tap()
        page.locator(f'#code-project-sort-options input[value={value}]').check()
        pw.expect(page.locator('.code-project-sort-text')).to_have_text(label)
        pw.expect(page.locator('#code-projects li').first).to_have_attribute('data-pid', pid(name))
    page.screenshot(path=str(tmp_path / f'visibility-webkit-{page.viewport_size["width"]}.png'))
    page.locator('#code-project-sort-open').tap()
    page.locator('#code-project-sort-options input[value=findings]').check()
    pw.expect(page.locator('.code-project-sort-text')).to_have_text('По количеству проблем')
    pw.expect(button).to_be_enabled()
    pw.expect(page.locator('.code-panel-footer')).to_have_attribute('aria-busy', 'false')



@pytest.mark.parametrize("iphone", [(393, 852)], indirect=True)
# сенсорный экран — не мельче 75% (appearance.js): наименьший масштаб телефона
@pytest.mark.parametrize("scale", [100, 75])
def test_message_arrows_accept_taps_and_align_below_header_at_reduced_scale(iphone, scale, tmp_path):
    page, aid = iphone
    from fake_bridge import T0

    page.studio_machine.projects['alpha']['chats'][CODE_CHAT_A]['messages'] = [
        {"id": f"m-{i}", "role": "user" if i % 2 == 0 else "assistant",
         "text": f"Запрос {i}" if i % 2 == 0 else "Ответ.\n\n" * 50, "steps": [], "time": T0 + i}
        for i in range(6)]
    device_look(page, scale=scale)
    page.goto(page.url.split('/#')[0] + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}")
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    page.locator('#code-chat-scroll').evaluate('node => node.scrollTop = node.scrollHeight')
    for direction, number in [('up', 4), ('up', 2), ('up', 0), ('down', 2), ('down', 4)]:
        button = page.locator(f'#code-message-{direction}')
        assert button.evaluate("""e => {
          const r = e.getBoundingClientRect();
          return e.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
        }""")
        button.tap()
        page.wait_for_function("""number => {
          const top = document.querySelector('#code-chat-scroll').getBoundingClientRect().top;
          const message = [...document.querySelectorAll('#code-feed .code-msg.user')]
            .find(e => e.querySelector('.code-user-text')?.textContent === `Запрос ${number}`);
          return message && Math.abs(message.getBoundingClientRect().top - top) < 2;
        }""", arg=number)
        if number == 0:
            pw.expect(page.locator('#code-message-up')).to_be_disabled()
    pw.expect(page.locator('#code-message-down')).to_be_enabled()
    pw.expect(page.locator('#code-message-down')).to_have_attribute('aria-label', 'В конец чата')
    page.locator('#code-message-down').tap()
    page.wait_for_function("""() => { const view = document.querySelector('#code-chat-scroll');
      return view.scrollHeight - view.clientHeight - view.scrollTop < 2; }""")
    pw.expect(page.locator('#code-message-down')).to_be_disabled()
    page.locator('#code-text').fill('Черновик')
    page.locator('#code-read').tap()
    back = page.locator('.reading-bar button')
    assert back.bounding_box()['y'] >= page.locator('#avatar').bounding_box()['y'] + page.locator('#avatar').bounding_box()['height']
    back.tap()
    pw.expect(page.locator('#code-text')).to_have_value('Черновик')
    fits(page)
    page.screenshot(path=str(tmp_path / f'message-arrows-{scale}.png'))


@pytest.mark.parametrize("iphone", [(393, 852)], indirect=True)
def test_session_picker_keeps_titles_after_leaving_the_section(iphone):
    page, aid = iphone
    page.locator(f"#code-projects li[data-pid='{pid('alpha')}'] .code-project-name").tap()
    page.locator(f"#code-chats li[data-chat='{CODE_CHAT_A}'] button.code-chat-link").tap()
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    page.locator('#rail [data-section=generation]').tap()
    page.locator('#code-chat').wait_for(state='detached')
    page.evaluate("""() => {
      const real = window.fetch;
      window.fetch = async (url, options) => {
        if (String(url).endsWith('/chats') && options?.method === 'GET') {
          await new Promise(resolve => { window.resumeChatList = resolve; });
        }
        return real(url, options);
      };
    }""")
    page.locator('#rail [data-section=code]').tap()
    pw.expect(page.locator(f'.code-tab[data-chat="{CODE_CHAT_A}"] .code-tab-title')).to_have_text('Чат A')
    page.locator('#code-tab-add').tap()
    page.locator('#code-chat-search').fill('ЧАТ b')
    pw.expect(page.locator('#code-chats li[data-chat]')).to_have_count(1)
    pw.expect(page.locator(f'#code-chats li[data-chat="{CODE_CHAT_B}"]')).to_be_visible()
    page.evaluate('() => window.resumeChatList()')
    pw.expect(page.locator('#code-chats')).to_have_attribute('aria-busy', 'false')
    pw.expect(page.locator('#code-chat-search')).to_have_value('ЧАТ b')
    fits(page)


@pytest.mark.parametrize("iphone", [(393, 852)], indirect=True)
def test_pin_starts_before_the_app_shell_loads(iphone, tmp_path):
    page, _ = iphone
    page.evaluate("""async () => {
      const {api} = await import('/static/js/api.js');
      await api('POST', '/api/me/screen-lock', {enabled: true});
      await api('PUT', '/api/me/pin', {password: 'password-123', pin: '2580'});
      await api('POST', '/api/lock/alive', {touch: true});
      await api('POST', '/api/lock/now');
    }""")
    # Service worker выключен только здесь, чтобы Playwright мог перехватить модуль оболочки.
    with page.context.browser.new_context(viewport=page.viewport_size, is_mobile=True, has_touch=True,
            extra_http_headers={'Cookie': page.studio_cookie}, service_workers='block') as context:
        early = context.new_page()
        early.route('**/js/app.js*', lambda route: route.fulfill(
            status=200, content_type='text/javascript', body='window.shellBlocked = true;'))
        early.goto(page.url)
        pw.expect(early.locator('#lock-pin')).to_be_visible()
        assert early.evaluate('window.shellBlocked === true && !document.documentElement.dataset.ready')
        early.screenshot(path=str(tmp_path / 'early-pin.png'))
        fits(early)
        for digit in '2580':
            early.locator(f'#lock-pin [data-digit="{digit}"]').tap()
        early.locator('#lock-pin-ok').tap()
        pw.expect(early.locator('#lock')).not_to_be_visible()
        assert early.evaluate("async () => (await fetch('/api/me')).status") == 200


@pytest.mark.parametrize("iphone", [(393, 852)], indirect=True)
@pytest.mark.parametrize('start', ['reload', 'return'])
def test_pin_pad_accepts_digits_before_lock_network_returns(iphone, start):
    page, _ = iphone
    page.evaluate("""async () => {
      const {api, loadMe} = await import('/static/js/api.js');
      await api('POST', '/api/me/screen-lock', {enabled: true});
      await api('PUT', '/api/me/pin', {password: 'password-123', pin: '2580'});
      await loadMe();
    }""")
    gate = """(() => {
      const original = window.fetch;
      const pending = new Promise(resolve => { window.releaseLockNetwork = resolve; });
      window.pinPosts = 0;
      window.fetch = async function(url, options) {
        if (String(url) === '/api/lock/pin') window.pinPosts++;
        const response = await original.call(this, url, options);
        if (String(url).startsWith('/api/lock?') || String(url) === '/api/lock/now') await pending;
        return response;
      };
    })()"""
    if start == 'reload':
        page.evaluate("""async () => {
          const {api} = await import('/static/js/api.js');
          await api('POST', '/api/lock/now');
        }""")
        page.add_init_script(gate)
        page.reload(wait_until='domcontentloaded')
    else:
        page.evaluate(gate)
        page.evaluate(visibility_js('hidden'))
        page.evaluate('Date.now = () => performance.timeOrigin + performance.now() + 61000')
        page.evaluate(visibility_js('visible'))
    pw.expect(page.locator('#lock-pin')).to_be_visible(timeout=2000)
    fits(page)
    for digit in '2580':
        page.locator(f'#lock-pin [data-digit="{digit}"]').tap()
    pw.expect(page.locator('#lock-pin-dots span')).to_have_count(4)
    if start == 'return':
        pw.expect(page.locator('#lock-pin-ok')).to_be_disabled()
        page.keyboard.press('Enter')
        assert page.evaluate('window.pinPosts') == 0
        assert page.evaluate("async () => (await fetch('/api/me')).status") == 423
    else:
        pw.expect(page.locator('#lock-pin-ok')).to_be_enabled()
    page.evaluate('window.releaseLockNetwork()')
    pw.expect(page.locator('#lock-pin-ok')).to_be_enabled()
    pw.expect(page.locator('#lock-pin-dots span')).to_have_count(4)
    page.locator('#lock-pin-ok').tap()
    pw.expect(page.locator('#lock')).not_to_be_visible()
    assert page.evaluate("async () => (await fetch('/api/me')).status") == 200
    assert page.evaluate('window.pinPosts') == 1


@pytest.mark.parametrize("iphone", [(393, 852)], indirect=True)
def test_closing_phone_browser_keeps_job_running_and_result_is_available_on_return(iphone):
    import bridge

    page, aid = iphone
    machine, channel = page.studio_machine, page.studio_bridge
    cookie, browser = page.studio_cookie, page.context.browser
    url = page.url.split('/#')[0] + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}"
    machine.script = [{"k": "text", "text": "Работаю"}]
    page.goto(url)
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    page.locator('#code-text').fill('Заверши задание без открытого телефона')
    page.locator('#code-send').tap()
    pw.expect(page.locator('#code-feed')).to_contain_text('Работаю')
    page.context.close()
    wait_for(lambda: not bridge.watching(aid, CODE_CHAT_A), 10)
    assert CODE_CHAT_A in machine.running
    assert not any(r['op'] == 'stop' for r in machine.requests)

    # Модель заканчивает уже без браузера; ответ остаётся в истории компьютера.
    machine.running[CODE_CHAT_A]['text'] = 'Задание завершено при закрытом телефоне'
    completed = []
    machine._finish(CODE_CHAT_A, completed, {"k": "done", "status": "done"})
    channel.send_events(pid('alpha'), CODE_CHAT_A, *(frame['e'] for frame in completed))
    assert CODE_CHAT_A not in machine.running

    with browser.new_context(viewport={"width": 393, "height": 852}, is_mobile=True, has_touch=True,
                             extra_http_headers={"Cookie": cookie}) as context:
        returned = context.new_page()
        returned.goto(url)
        returned.locator('#code-chat[data-loaded="1"]').wait_for()
        pw.expect(returned.locator('#code-feed')).to_contain_text('Задание завершено при закрытом телефоне')
        assert sum(r['op'] == 'turn' for r in machine.requests) == 1
        assert not any(r['op'] == 'stop' for r in machine.requests)


@pytest.mark.parametrize('iphone', [(320, 740), (393, 852)], indirect=True)
def test_return_reveals_chat_before_lock_network_and_preserves_messages(iphone):
    from test_ui_resume import DELAY_MARK, ENABLE_LOCK

    page, aid = iphone
    page.goto(page.url.split('/#')[0] + f'/#/code/{aid}/{pid("alpha")}/{CODE_CHAT_A}')
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    page.evaluate(ENABLE_LOCK)
    page.locator('#code-text').fill('Unsent draft')
    page.locator('#code-text').evaluate('node => node.blur()')
    page.evaluate("""() => {
      window.resumeMessage = document.querySelector('#code-feed').firstElementChild;
      const real = window.fetch;
      window.historyReads = 0;
      window.fetch = async (url, options) => {
        const response = await real(url, options);
        if (new URL(String(url), location.href).pathname.endsWith('/chats/CHAT') && options?.method === 'GET') {
          window.historyReads++;
        }
        return response;
      };
    }""".replace('CHAT', CODE_CHAT_A))
    page.evaluate(DELAY_MARK)
    page.evaluate(visibility_js('hidden'))
    pw.expect(page.locator('#curtain')).to_be_visible()
    page.evaluate(visibility_js('visible'))
    page.wait_for_function('() => window.markPending && window.historyReads > 0')
    pw.expect(page.locator('#curtain')).not_to_be_visible()
    pw.expect(page.locator('#code-feed')).to_be_visible()
    assert page.evaluate("window.resumeMessage === document.querySelector('#code-feed').firstElementChild")
    pw.expect(page.locator('#code-text')).to_have_value('Unsent draft')
    assert page.evaluate("document.activeElement.id !== 'code-text'")
    page.evaluate('window.resumeMark()')
    page.wait_for_function('() => window.markFinished')
    pw.expect(page.locator('#lock')).not_to_be_visible()
    fits(page)


@pytest.mark.parametrize("iphone", [(393, 852)], indirect=True)
@pytest.mark.parametrize("scale,font", [(100, 85), (80, 100), (75, 85)])
def test_text_fields_stay_readable_and_fit_when_focused_at_reduced_scale(iphone, scale, font, tmp_path):
    page, aid = iphone
    device_look(page, font=font, scale=scale)
    page.goto(page.url.split('/#')[0] + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}")
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    page.locator('#code-text').tap()
    page.locator('#code-text').fill('Длинный черновик ' * 100)
    geometry = page.evaluate("""() => {
      const root = document.documentElement, field = document.querySelector('#code-text');
      const scale = parseFloat(root.style.zoom), box = field.getBoundingClientRect();
      return { readable: parseFloat(getComputedStyle(field).fontSize) * scale >= 16,
        // У видимой кнопки общий шрифт ряда, у прозрачного select — нижний предел iOS.
        compactPicks: [...document.querySelectorAll('.pick-value')].every(e =>
          Math.abs(parseFloat(getComputedStyle(e).fontSize) - Math.max(11,
            (parseFloat(getComputedStyle(document.querySelector('.code-compose-area')).width) <= 550 ? 12 : 13)
              * parseFloat(getComputedStyle(root).getPropertyValue('--font-scale')))) < .01),
        nativePicks: [...document.querySelectorAll('.pick select')].every(e =>
          parseFloat(getComputedStyle(e).fontSize) * scale >= 16),
        viewport: visualViewport.scale === 1,
        fits: box.left >= 0 && box.right <= innerWidth && box.bottom <= innerHeight,
        shell: document.body.getBoundingClientRect().height <= innerHeight + 1 };
    }""")
    assert all(geometry.values()), geometry
    page.locator('#code-text').blur()
    fits(page)
    page.screenshot(path=str(tmp_path / f'focused-{scale}-{font}.png'))
    page.locator('#code-effort-pick').tap()
    page.locator('#code-effort-menu [role="menuitemradio"]').nth(1).tap()
    assert page.locator('#code-effort').evaluate("""e => {
      const trigger = document.querySelector('#code-effort-pick'), r = trigger.getBoundingClientRect();
      return trigger.querySelector('.pick-value').textContent.includes(e.selectedOptions[0].textContent)
        && document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2).closest('button') === trigger;
    }""")


@pytest.mark.parametrize("iphone", [(320, 740), (393, 852)], ids=["320", "iphone15pro"], indirect=True)
def test_code_phone_projects_fill_the_panel_and_accept_taps(iphone, tmp_path):
    page, aid = iphone
    panel = page.locator("#code-panel")
    box = panel.bounding_box()
    rail = page.locator("#rail").bounding_box()
    assert abs(box["height"] - rail["y"]) <= 1, (box, rail)
    # Windows WebKit не реализует overscroll-behavior. Здесь проверяем ось жеста и прокрутку.
    for selector in ('.code-panel-agents', '.code-panel-body'):
        assert panel.locator(selector).evaluate("""e => {
            const style = getComputedStyle(e);
            return [style.overflowX, style.overflowY, style.touchAction];
        }""") == ['hidden', 'auto', 'pan-y pinch-zoom']
    # Проверка попадания касания: наличие строк в DOM не означает, что они видны в обрезанной панели.
    alpha = page.locator(f"#code-projects li[data-pid='{pid('alpha')}'] .code-project-name")
    alpha.tap(trial=True)
    assert alpha.evaluate("""e => {
        const r = e.getBoundingClientRect();
        return e.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    }""")
    page.screenshot(path=str(tmp_path / "projects.png"))
    alpha.tap()
    panel.wait_for(state="hidden")
    page.locator("#code-chats li[data-chat]").first.wait_for()
    page.locator("#code-panel-toggle").tap()
    panel.wait_for(state="visible")
    page.locator(f"#code-projects li[data-pid='{pid('beta')}'] .code-project-name").tap()
    panel.wait_for(state="hidden")
    pw.expect(page.locator(".code-place-project")).to_have_text("beta")
    assert page.url.endswith(f"#/code/{aid}/{pid('beta')}")
    page.locator("#code-panel-toggle").tap()
    zulu = page.locator(f"#code-projects li[data-pid='{pid('zulu')}'] .code-project-name")
    zulu.scroll_into_view_if_needed()
    assert panel.locator('.code-panel-body').evaluate('e => e.scrollTop > 0')
    zulu.tap()
    panel.wait_for(state="hidden")
    pw.expect(page.locator(".code-place-project")).to_have_text("zulu")
    fits(page)


@pytest.mark.parametrize("iphone, action", [((320, 740), 6), ((360, 760), 3), ((393, 852), 4), ((852, 393), 5)],
                         indirect=["iphone"])
def test_new_chat_quick_actions_and_bottom_composer_accept_phone_taps(iphone, action, tmp_path):
    import code_actions

    page, aid = iphone
    page.goto(page.url.split('/#')[0] + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}")
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    page.locator('#code-tab-add').tap()
    page.locator('#code-new-chat').tap()
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    pw.expect(page.locator('#code-quick-actions')).to_be_visible()
    buttons = page.locator('.code-quick-action')
    pw.expect(buttons).to_have_text([a['title'] for a in code_actions.DEFAULTS])
    assert page.evaluate("""() => {
      const c=document.querySelector('#code-composer').getBoundingClientRect();
      const v=document.querySelector('#view'), r=v.getBoundingClientRect();
      const toolbar=document.querySelector('.code-status-bar');
      return Math.abs(c.bottom-r.bottom+parseFloat(getComputedStyle(v).paddingBottom)) < 20
        && toolbar.contains(document.querySelector('#code-context'))
        && toolbar.contains(document.querySelector('#code-usage'));
    }""")
    fits(page)
    page.screenshot(path=str(tmp_path / 'quick-actions-phone.png'))
    pw.expect(page.locator('#code-quick-actions h2')).to_be_in_viewport(ratio=1)
    if page.viewport_size['height'] >= 740:
        pw.expect(buttons.last).to_be_in_viewport(ratio=1)
    for button in buttons.all():
        button.tap(trial=True)
        assert button.evaluate("b => b.scrollWidth <= b.clientWidth")
    # Управляемая задержка чтения перед turn: текст задания рисуется ещё до принятия мостом.
    page.evaluate("""() => {
      const real = window.fetch, chat = document.querySelector('#code-chat').dataset.chat;
      let held = false;
      window.fetch = (url, options) => {
        if (!held && options?.method === 'GET' && new URL(url, location.href).pathname.endsWith('/chats/' + chat)) {
          held = true;
          return new Promise(resolve => { window.__releaseQuickHistory = () => {
            window.fetch = real; resolve(real(url, options));
          }; });
        }
        return real(url, options);
      };
    }""")
    buttons.nth(action).tap()
    pw.expect(page.locator('#code-quick-actions')).to_be_hidden()
    pw.expect(page.locator('#code-feed .code-msg.user .code-user-text').first).to_have_text(code_actions.DEFAULTS[action]['text'])
    page.wait_for_function("() => typeof window.__releaseQuickHistory === 'function'")
    assert not [r for r in page.studio_machine.requests if r['op'] == 'turn']
    page.evaluate('() => window.__releaseQuickHistory()')
    wait_for(lambda: any(r['op'] == 'turn' for r in page.studio_machine.requests))
    requests = [r for r in page.studio_machine.requests if r['op'] == 'turn']
    assert len(requests) == 1 and requests[0]['text'] == code_actions.DEFAULTS[action]['text']
    fits(page)


@pytest.mark.parametrize("iphone", [(320, 740), (393, 852), (852, 393)], indirect=True)
def test_code_composer_fits_long_draft_and_sends_followup_while_working(iphone, tmp_path):
    page, aid = iphone
    page.goto(page.url.split('/#')[0] + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}")
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    machine = page.studio_machine
    machine.script = [{"k": "activity", "state": "thinking"}]
    page.locator('#code-text').fill('Первое задание')
    page.locator('#code-send').tap()
    pw.expect(page.locator('#code-activity')).to_contain_text('Думает')
    draft = 'Уточнение: ' + 'длинная строка ' * 150
    input_field = page.locator('#code-text')
    input_field.fill(draft[:-1])
    page.keyboard.insert_text(draft[-1])
    assert input_field.evaluate('e => e.scrollHeight - e.clientHeight - e.scrollTop <= 2')
    geometry = page.evaluate("""() => {
        const box = document.querySelector('#code-composer').getBoundingClientRect();
        const status = document.querySelector('#code-activity').getBoundingClientRect();
        const input = document.querySelector('#code-text').getBoundingClientRect();
        const buttons = [...document.querySelectorAll('#code-composer .field-tools button')]
            .filter(e => !e.hidden).map(e => e.getBoundingClientRect());
        const picks = [...document.querySelectorAll('#code-composer select')];
        return { statusAbove: status.bottom <= box.top, shortInput: input.height <= innerHeight * .5 + 1,
            noDuplicate: !document.querySelector('.code-chat-bar') && !document.querySelector('#code-close-chat'),
            column: buttons.every(b => Math.abs(b.x - buttons[0].x) < 1),
            font: picks.every(e => parseFloat(getComputedStyle(e).fontSize) >= 16),
            picksInside: picks.every(e => e.getBoundingClientRect().right <= innerWidth),
            canSend: !document.querySelector('#code-send').disabled, noZoom: visualViewport.scale === 1 };
    }""")
    assert all(geometry.values()), geometry
    fits(page)
    page.screenshot(path=str(tmp_path / 'composer.png'))
    page.locator('#code-send').tap()
    pw.expect(page.locator('#code-text')).to_have_value('')
    pw.expect(page.locator('#code-feed .code-msg.user .code-user-text').last).to_have_text(draft)
    assert len([r for r in machine.requests if r['op'] == 'turn']) == 1
    assert [r for r in machine.requests if r['op'] == 'steer'][0]['text'] == draft
    assert CODE_CHAT_A in machine.running
    fits(page)


@pytest.mark.parametrize("iphone", [(393, 852)], indirect=True)
def test_code_other_window_can_wait_and_take_control_without_restarting(iphone):
    page, aid = iphone
    target = page.url.split('/#')[0] + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}"
    page.goto(target)
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    page.studio_machine.script = [{"k": "text", "text": "Выполняю задание"}]
    page.locator('#code-text').fill('Работай')
    page.locator('#code-send').tap()
    pw.expect(page.locator('#code-stop')).to_be_visible()
    with page.context.new_page() as other:
        other.goto(target)
        pw.expect(other.locator('#code-session-notice')).to_contain_text('другом окне')
        pw.expect(other.locator('#code-send')).to_be_disabled()
        other.locator('#code-wait-session').tap()
        pw.expect(other.locator('#code-session-notice')).to_contain_text('Жду завершения')
        other.locator('#code-take-session').tap()
        pw.expect(other.locator('#code-session-notice')).to_be_hidden()
        pw.expect(page.locator('#code-send')).to_be_disabled()
        other.locator('#code-text').fill('Уточнение из нового окна')
        other.locator('#code-send').tap()
        pw.expect(page.locator('#code-feed')).to_contain_text('Уточнение из нового окна')
        assert len([r for r in page.studio_machine.requests if r['op'] == 'turn']) == 1
        other.locator('#code-stop').tap()
        pw.expect(page.locator('#code-session-notice')).to_be_hidden()
        pw.expect(page.locator('#code-send')).to_be_enabled()


@pytest.mark.parametrize("iphone", [(393, 852)], indirect=True)
@pytest.mark.parametrize('mode', ['wait', 'fork'])
def test_codex_external_writer_restores_input_and_offers_wait_or_copy(iphone, mode):
    page, aid = iphone
    machine = page.studio_machine
    machine.codex = CATALOG
    machine.projects['alpha']['chats'][CODE_CHAT_A]['engine'] = 'codex'
    # hello уже ушёл: обновить каталог только у подставного канала сервера.
    import bridge
    bridge.LINKS[aid].hello['codex'] = CATALOG
    occupied = [True]

    def refused_turn(req, events):
        assert occupied[0]
        events.append({'t': 'ev', 'project': req['project'], 'chat': req['chat'], 'turn': 'rejected',
                       'e': {'k': 'done', 'status': 'error', 'not_started': True,
                             'code': 'writer_active', 'message': 'Сессия занята'}})
        return {'turn': 'rejected'}

    def claim(req, events):
        if req.get('fork'):
            occupied[0] = False
            return {'available': True, 'forked': True}
        return {'available': not occupied[0], 'external': occupied[0]}

    machine._op_turn = refused_turn
    machine._op_claim = claim
    page.add_init_script("""const later = window.setTimeout;
        window.setTimeout = (fn, ms, ...args) => later(fn, ms === 5000 ? 50 : ms, ...args);""")
    page.goto(page.url.split('/#')[0] + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}")
    page.reload()
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    page.locator('#code-text').fill('Сохранённое задание')
    page.locator('#code-image-input').set_input_files({'name': 'shot.png', 'mimeType': 'image/png',
        'buffer': bytes.fromhex('89504e470d0a1a0a') + b'screenshot'})
    pw.expect(page.locator('#code-images .code-image')).to_have_count(1)
    page.locator('#code-send').tap()
    pw.expect(page.locator('#code-session-notice')).to_contain_text('Codex Desktop')
    pw.expect(page.locator('#code-text')).to_have_value('Сохранённое задание')
    pw.expect(page.locator('#code-images .code-image')).to_have_count(1)
    assert not any(r['op'] == 'claim' for r in machine.requests)
    if mode == 'wait':
        page.locator('#code-wait-session').tap()
        pw.expect(page.locator('#code-session-notice')).to_contain_text('Жду освобождения')
        occupied[0] = False
    else:
        page.locator('#code-take-session').tap()
    pw.expect(page.locator('#code-session-notice')).to_be_hidden()
    pw.expect(page.locator('#code-send')).to_be_enabled()
    pw.expect(page.locator('#code-text')).to_have_value('Сохранённое задание')
    pw.expect(page.locator('#code-images .code-image')).to_have_count(1)
    assert len([r for r in machine.requests if r['op'] == 'turn']) == 1
    fits(page)


@pytest.mark.parametrize("iphone", [(393, 852)], indirect=True)
def test_opencode_question_choices_send_ids_and_arrays_without_changing_custom_text(iphone):
    import bridge
    from test_ui_opencode import CATALOG as OPENCODE

    page, aid = iphone
    machine = page.studio_machine
    machine.opencode = OPENCODE
    machine.projects['alpha']['chats'][CODE_CHAT_A]['engine'] = 'opencode'
    bridge.LINKS[aid].hello['opencode'] = OPENCODE
    questions = [
        {"id": "cities", "question": "Города", "multi": True, "options": [
            {"id": "option-0", "label": "Moscow, Russia"},
            {"id": "option-1", "label": "Same"}, {"id": "option-2", "label": "Same"}]},
        {"id": "single", "question": "Вариант", "multi": False, "options": [
            {"id": "option-0", "label": "Same"}, {"id": "option-1", "label": "Same"}]},
    ]
    machine.script = [{"k": "ask", "kind": "question", "request_id": "choices", "questions": questions},
                      {"k": "done", "status": "done"}]
    page.goto(page.url.split('/#')[0] + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}")
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    page.locator('#code-text').fill('Выбрать варианты')
    page.locator('#code-send').tap()
    groups = page.locator('.code-ask-question')
    groups.nth(0).get_by_role('checkbox').nth(0).check()
    groups.nth(0).get_by_role('checkbox').nth(2).check()
    groups.nth(1).get_by_role('radio').nth(1).check()
    page.locator('.code-ask-answer').tap()
    pw.expect(page.locator('.code-ask')).to_have_count(0)
    pw.expect(page.locator('#code-stop')).not_to_be_visible()
    answer = [f for f in machine.requests if f.get('op') == 'answer'][-1]
    assert answer['answers'] == {'cities': ['option-0', 'option-2'], 'single': ['option-1']}
    fits(page)

    machine.script = [{"k": "ask", "kind": "question", "request_id": "custom", "questions": questions[1:]},
                      {"k": "done", "status": "done"}]
    page.locator('#code-text').fill('Свой ответ')
    page.locator('#code-send').tap()
    page.locator('.code-ask-own').fill('option-0')
    page.locator('.code-ask-answer').tap()
    pw.expect(page.locator('.code-ask')).to_have_count(0)
    answer = [f for f in machine.requests if f.get('op') == 'answer'][-1]
    assert answer['answers'] == {'single': 'option-0'}


@pytest.mark.parametrize("iphone", [(393, 852)], indirect=True)
def test_opencode_stop_restores_queued_text_and_screenshot(iphone):
    import bridge
    page, aid = iphone
    machine = page.studio_machine
    machine.opencode = CATALOG
    machine.projects['alpha']['chats'][CODE_CHAT_A]['engine'] = 'opencode'
    bridge.LINKS[aid].hello['opencode'] = CATALOG
    machine.script = [{"k": "activity", "state": "thinking"}]
    page.goto(page.url.split('/#')[0] + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}")
    page.reload()
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    page.locator('#code-text').fill('Задание')
    page.locator('#code-send').tap()
    pw.expect(page.locator('#code-stop')).to_be_visible()
    page.locator('#code-text').fill('Уточнение в очередь')
    page.locator('#code-image-input').set_input_files({'name': 'shot.png', 'mimeType': 'image/png',
        'buffer': bytes.fromhex('89504e470d0a1a0a') + b'screenshot'})
    pw.expect(page.locator('#code-images .code-image')).to_have_count(1)
    page.locator('#code-send').tap()
    pw.expect(page.locator('#code-text')).to_have_value('')
    page.locator('#code-stop').tap()
    pw.expect(page.locator('#code-text')).to_have_value('Уточнение в очередь')
    pw.expect(page.locator('#code-images .code-image')).to_have_count(1)


@pytest.mark.parametrize("iphone", [(393, 852), (852, 393)], ids=["portrait", "landscape"], indirect=True)
def test_code_chat_tabs_files_and_git_show_their_content(iphone, tmp_path):
    import bridge
    from fake_bridge import T0
    from test_ui_browser import code_session

    page, aid = iphone
    page.studio_machine.file_stats = True
    bridge.LINKS[aid].hello['file_stats'] = True
    chats = page.studio_machine.projects['alpha']['chats']
    chats[CODE_CHAT_A]['messages'].append({'id': 'm-1', 'role': 'assistant', 'text': 'Ответ.\n\n' * 150,
                                          'steps': [], 'time': T0})
    chats.update({f'{i:08x}-1111-4111-8111-111111111111': code_session(f'Сессия {i}') for i in range(60)})
    page.locator(f"#code-projects li[data-pid='{pid('alpha')}'] .code-project-name").tap()
    if page.viewport_size["width"] <= 760:
        page.locator("#code-panel").wait_for(state="hidden")
    page.locator(f"#code-chats li[data-chat='{CODE_CHAT_A}'] button.code-chat-link").tap()
    pw.expect(page.locator("#code-feed")).to_contain_text("про A")
    page.locator('#code-chat[data-loaded="1"]').wait_for()
    pw.expect(page.locator("#code-feed")).to_be_in_viewport()
    assert page.locator('#code-chat-scroll').evaluate('view => view.scrollTop > 1000')
    page.locator("#code-tab-add").tap()
    pw.expect(page.locator('#code-chat-search')).to_be_in_viewport()
    assert page.locator('#view').evaluate('view => view.scrollTop === 0')
    page.locator(f"#code-tab-menu li[data-chat='{CODE_CHAT_B}'] button.code-chat-link").tap()
    pw.expect(page.locator("#code-feed")).to_contain_text("про B")
    page.locator(f"#code-tabbar .code-tab[data-chat='{CODE_CHAT_A}'] .code-tab-title").tap()
    pw.expect(page.locator("#code-feed")).to_contain_text("про A")
    page.screenshot(path=str(tmp_path / "chat.png"))
    fits(page)
    page.locator("#code-tab-files").tap()
    page.locator('#code-files-calculate').tap()
    pw.expect(page.locator('#code-files-stats')).to_contain_text('Всего:')
    pw.expect(page.locator('#code-files li[data-path="src"] .code-file-size')).to_have_text('9')
    page.locator('#code-files li[data-path="src"] > button .code-file-label').tap()
    pw.expect(page.locator('#code-files li[data-path="src"] > button .code-file-files')).to_have_text('1')
    pw.expect(page.locator('#code-files li[data-path="src/app.py"] .code-file-ext')).to_have_text('py')
    pw.expect(page.locator('#code-files li[data-path="src/app.py"] .code-file-size')).to_have_text('9')
    pw.expect(page.locator('#code-files li[data-path="src/app.py"] .code-file-created')).not_to_have_text('—')
    table = page.locator('.code-file-table')
    if page.viewport_size["width"] <= 620:
        pw.expect(page.locator('#code-files li[data-path="src/app.py"] .code-file-size')).to_be_hidden()
        assert table.evaluate('el => el.scrollWidth <= el.clientWidth + 1')
    else:
        pw.expect(page.locator('#code-files li[data-path="src/app.py"] .code-file-size')).to_be_visible()
        assert table.evaluate('el => { el.scrollLeft=el.scrollWidth; return el.scrollLeft>0; }')
    fits(page)
    page.screenshot(path=str(tmp_path / 'file-tree.png'))
    table.evaluate('el => el.scrollLeft=0')
    page.locator("#code-files li[data-name='README.md'] button.code-file-item").tap()
    pw.expect(page.locator("#code-editor")).to_have_value("# Hello\n\nPreview text")
    pw.expect(page.locator("#code-editor")).to_be_hidden()
    pw.expect(page.locator("#code-md-view button")).to_have_text(["Разметка", "Исходный"])
    pw.expect(page.locator("#code-md")).to_contain_text("Hello")
    pw.expect(page.locator("#code-md")).to_be_in_viewport()
    page.locator("#code-md-view").get_by_role("button", name="Исходный", exact=True).tap()
    pw.expect(page.locator("#code-editor")).to_be_visible()
    page.locator("#code-md-view").get_by_role("button", name="Разметка", exact=True).tap()
    pw.expect(page.locator("#code-md")).to_be_visible()
    page.screenshot(path=str(tmp_path / "files.png"))
    fits(page)
    page.locator("#code-repo-status").tap()
    pw.expect(page.locator("#code-git")).to_contain_text("main")
    pw.expect(page.locator("#code-git")).to_contain_text("Изменений нет")
    pw.expect(page.locator("#code-git")).to_be_in_viewport()
    page.locator("#code-tab-chat").tap()
    pw.expect(page.locator("#code-feed")).to_contain_text("про A")
    page.reload()
    pw.expect(page.locator("#code-feed")).to_contain_text("про A")
    fits(page)


@pytest.mark.parametrize('size', [(320, 740), (1280, 800)])
def test_english_review_controls_accept_taps_in_webkit(webkit, live, size):
    import json
    from conftest import T0
    from test_ui_browser import live_sql

    width, height = size
    login = f"webkit-review-{width}"
    uid = live.add_user(login)
    tid = f"{uid:032x}"
    result = json.dumps({"segments": [{"start": i, "end": i + 1, "speaker": "Собеседник 1",
                                      "text": f"Minutes {i}."} for i in range(25)]})
    live_sql(live, "INSERT INTO transcripts(id,user_id,model,name,source_media_id,state,detail,created,legacy_result)"
             " VALUES (?,?,'whisperx','Minutes','','done','',?,?)", (tid, uid, T0, result))
    signed = httpx.post(live.url + "/login", data={"login": login, "password": "password-123"})
    assert signed.status_code == 303
    cookie = "; ".join(f"{key}={value}" for key, value in signed.cookies.items())
    with webkit.new_context(viewport={"width": width, "height": height}, has_touch=True, is_mobile=width < 600,
                            extra_http_headers={"Cookie": cookie}) as context:
        page = context.new_page()
        errors = document_errors(page)
        page.set_default_timeout(10000)
        page.add_init_script("localStorage.setItem('studio-language','en')")
        page.goto(live.url + "/#/search")
        page.locator("#search-q").fill("Minutes")
        page.locator("#search-exact").tap()
        page.locator("#search-pin").tap()
        page.locator("#search-clear").tap()
        page.locator("#search-pins .btn").tap()
        pw.expect(page.locator("#search-q")).to_have_value('"Minutes"')
        fits(page)
        page.goto(live.url + "/#/transcribe?id=" + tid)
        page.locator("#tr-find").fill("Minutes")
        page.get_by_role("button", name="Previous", exact=True).tap()
        pw.expect(page.locator(".tr-found .tr-text")).to_have_text("Minutes 24.")
        pw.expect(page.locator(".tr-found")).to_be_in_viewport()
        assert page.locator(".tr-content").evaluate("e => e.scrollWidth <= e.clientWidth")
        fits(page)
        page.evaluate("""async () => {
          const {api} = await import('/static/js/api.js');
          const kb = await api('POST','/api/knowledge',{name:'Minutes'});
          await api('POST','/api/knowledge/'+kb.id+'/documents',new Blob(['One\\nTwo']),
            {headers:{'x-studio-name':'minutes.txt'}});
        }""")
        page.goto(live.url + "/#/settings/chat")
        page.locator("#kb-compare-open").tap()
        page.locator("#kb-compare .project-file-picker input").tap()
        page.locator("#kb-compare textarea").fill("One\nTwo")
        page.locator("#kb-compare-run").tap()
        page.locator("#kb-compare tbody button").last.tap()
        pw.expect(page.locator("#kb-record pre")).to_have_text("Two")
        page.locator("#kb-record .check input").tap()
        pw.expect(page.locator("#kb-record pre")).to_contain_text("One")
        for dialog in ["#kb-record", "#kb-compare"]:
            assert page.locator(dialog).evaluate("e => e.scrollWidth <= e.clientWidth")
            page.locator(dialog + " > .actions .dialog-close").tap()
        fits(page)
        assert not errors


@pytest.mark.parametrize('size', [(320, 740), (1280, 800)])
def test_search_opens_a_long_chat_at_the_found_message_in_webkit(webkit, live, size):
    """Переход из поиска к сообщению в WebKit. Привязки прокрутки (overflow-anchor) нет у Safari до 18 — она
    выключена и здесь: длинные ответы выше, дорисованные кадрами после перехода, увели бы сообщение вниз, а
    chat.js держит его у верха ленты сам."""
    from test_ui_browser import FOUND_PLACE, long_chat

    width, height = size
    login = f"webkit-jump-{width}"
    cid, target = long_chat(live, live.add_user(login))
    signed = httpx.post(live.url + "/login", data={"login": login, "password": "password-123"})
    assert signed.status_code == 303
    cookie = "; ".join(f"{key}={value}" for key, value in signed.cookies.items())
    touch = width < 600
    with webkit.new_context(viewport={"width": width, "height": height}, is_mobile=touch, has_touch=touch,
                            extra_http_headers={"Cookie": cookie}) as context:
        page = context.new_page()
        page.set_default_timeout(10000)
        page.goto(live.url + "/#/search")
        page.evaluate("""() => {
            const css = [...document.styleSheets].find(sheet => sheet.href?.includes('app.css'));
            css.insertRule('#messages { overflow-anchor: none; }', css.cssRules.length);
        }""")
        page.locator('#search-q').fill('спальник')
        row = page.locator('#search-results .search-row[data-section=chat]')
        pw.expect(row.locator('.search-doc')).to_have_text('📄 снаряжение.txt')
        if touch:
            row.tap()
        else:
            row.click()
        page.locator('.msg.msg-found').wait_for()
        assert page.evaluate('location.hash') == f'#/chat/{cid}?m={target}'
        page.wait_for_timeout(1500)
        place = page.evaluate(FOUND_PLACE)
        assert place['id'] == target and place['lazy'] and not place['end'], place
        assert 0 <= place['top'] <= 40, place
        fits(page)
