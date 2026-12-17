"""Единый вид разделов, образец — «Агенты»: шапка в одну строку с целым заголовком, выборы и кнопки ряда
управления того же размера, что выбор «Агентов» на той же ширине, без видимых системных выборов и без
горизонтальной прокрутки; поля на iPhone не мельче 16 px (иначе iOS увеличивает страницу при фокусе).

Разделы кроме «Агентов» приводит к этому виду следующая задача: что у них ещё не так (`TODO`) — xfail(strict=True),
уже верное сторожится сразу. WebKit и Chromium в одном процессе Playwright не открыть дважды: iPhone — тот же
`engine` с WebKit, а не фикстура `iphone` (у неё свой Playwright)."""
import pytest

from fake_bridge import pid
from test_mcp import TOKEN, URL
from test_ui_browser import (API, CODE_CHAT_A, add_gateway, add_translator, add_voice, code_free_machine, code_online,
    code_session, live)  # noqa: F401
from test_ui_design_tokens import cookie_for, engine, shell  # noqa: F401
from test_ui_section_limits import GOOD, serve

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]

SECTIONS = ["code", "chat", "photo", "video", "speech", "transcribe", "ocr", "translate", "owui"]
WIDTHS, LANGS = [320, 390, 1280], ["ru", "en"]
CHROMIUM = pytest.mark.parametrize("engine", ["chromium"], indirect=True)
EVERY = {f"{width}-{lang}" for width in WIDTHS for lang in LANGS}
PHONES = {f"{width}-{lang}" for width in (320, 390) for lang in LANGS}
#: Что ещё не по образцу «Агентов» (замер 2026-11-21) — тест → раздел → «ширина-язык». Задача 3 убирает строки по мере
#: правки разделов; strict: исправленное, но не убранное отсюда, — провал.
TODO = {
    "head": {},
    "controls": {},
    "scroll": {},
}

#: Признак готовности раздела: его поле или кнопка и выборы, которые раздел дорисовывает после загрузки.
READY = {
    "code": "document.querySelector('#code-chat')?.dataset.loaded === '1'",
    "chat": "document.querySelector('#chat-input')",
    "photo": "document.querySelector('#photo-prompt') && document.querySelector('#section-mcp-tool option[value$=\":image_generate\"]')",
    "video": "document.querySelector('#video-prompt') && document.querySelector('#section-mcp-tool option[value$=\":video_create\"]')",
    "speech": "document.querySelector('#speech-text')",
    "transcribe": "document.querySelector('#transcribe-upload')",
    "ocr": "document.querySelector('#ocr-upload') && document.querySelectorAll('#ocr-model option').length > 1",
    "translate": "document.querySelector('#tl-input') && document.querySelectorAll('#tl-model option').length === 2",
    "owui": "document.querySelector('#owui-empty #owui-connect-first')",
}

#: Замер открытого раздела: шапка, эталонная кнопка выбора, кнопки ряда управления, видимые системные выборы.
#: Видимое — с размерами, не `visibility: hidden` и не прозрачное (select под кнопкой `.pick` прозрачен).
#: Инструменты проекта «Агентов» (Git, «Файлы», «Чат») на телефоне переносятся отдельным рядом под шапку — это ряд
#: инструментов, как `.split-toolbar` у разделов, и в высоту шапки он не входит. У групп на телефоне
#: замеряем строку вкладок, под верхним рядом действий и значков оболочки.
#: У «Проектов» и «Агентов» на узком экране название занимает отдельную строку под значками оболочки.
MEASURE = """() => {
  const view = document.querySelector('#view');
  const shown = e => { if (!e.getClientRects().length) return false;
    const s = getComputedStyle(e); return s.visibility !== 'hidden' && parseFloat(s.opacity) > 0; };
  const box = e => ({ name: e.id || e.className, font: parseFloat(getComputedStyle(e).fontSize),
    height: e.getBoundingClientRect().height });
  const head = [...view.querySelectorAll('.head, .code-head')].find(shown);
  const h1 = head && head.querySelector('h1');
  const ref = [...view.querySelectorAll('.pick-trigger')].find(shown);
  const headHeight = () => {
    let height = head.getBoundingClientRect().height;
    if (innerWidth <= 760 && head.matches('.group-head')) {
      return head.querySelector('.section-tabs').getBoundingClientRect().height;
    }
    const projectTitle = head.querySelector('.code-place');
    const projectsToggle = head.querySelector('#chats-toggle, #code-panel-toggle');
    if (projectTitle && projectsToggle && shown(projectsToggle)
        && projectTitle.getBoundingClientRect().top >= projectsToggle.getBoundingClientRect().bottom)
      return projectTitle.getBoundingClientRect().height;
    const line = head.querySelector(':scope > .code-location'),
      tools = head.querySelector(':scope > .code-project-tools');
    if (line && tools && shown(tools) && tools.getBoundingClientRect().top >= line.getBoundingClientRect().bottom)
      height -= tools.getBoundingClientRect().bottom - line.getBoundingClientRect().bottom;
    return height;
  };
  return {
    head: head ? { height: headHeight(), title: h1 && !h1.matches('.sr') ? [h1.textContent, h1.scrollWidth, h1.clientWidth] : null } : null,
    ref: ref ? box(ref) : null,
    controls: [...view.querySelectorAll('.composer :is(.pick-trigger,.ctl-chip,.chip), '
      + '.split-toolbar :is(.pick-trigger,.ctl-chip,.ctl-primary)')].filter(shown).map(box),
    selects: [...view.querySelectorAll('select:not(.pick select)')].filter(shown).map(e => e.id || e.className),
    scroll: [document.documentElement.scrollWidth, innerWidth],
  };
}"""

#: Поля, которые iOS увеличивает при фокусе: видимые текстовые поля и скрытый за кнопкой выбор `.pick select`.
FIELD_FONTS = """() => [...document.querySelectorAll('#view :is(input, textarea, .pick select)')]
  .filter(e => e.getClientRects().length && !['checkbox', 'radio', 'range', 'file', 'hidden', 'color'].includes(e.type))
  .map(e => [e.id || e.className, parseFloat(getComputedStyle(e).fontSize)])"""


def route(section, aid):
    return f"#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}" if section == "code" else f"#/{section}"


def prepare(page):
    """Подключения для выбора модели в «Сканах» и «Переводе» и MCP с инструментами разделов."""
    page.evaluate(add_gateway()[2])
    page.evaluate(add_translator()[2])
    page.evaluate(f"""async () => {{ const m = {API};
      await m.api('POST', '/api/mcp', {{ name: 'Spark', url: '{URL}', token: '{TOKEN}' }}); await m.loadMe(); }}""")


def visit(page, section, aid):
    page.evaluate("hash => { location.hash = hash; }", route(section, aid))
    page.wait_for_function(f"() => !!({READY[section]})")      # функция, а не строка: CSP студии запрещает eval
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


@pytest.fixture(scope="module")
def studio(live):
    """Учётка с компьютером «Агентов» на связи, двумя подключениями и MCP; замеры кэшируются по (ширина, язык)."""
    serve(live.gw, GOOD)
    cookie = cookie_for(live, "design-consistency")
    aid, channel = code_online(live, "design-consistency", code_free_machine({CODE_CHAT_A: code_session("Единый вид")}))
    state = {"cookie": cookie, "aid": aid, "prepared": False, "cache": {}}
    yield state
    channel.stop()


@pytest.fixture
def measured(engine, live, studio):
    def measure(width, lang):
        key = (width, lang)
        if key not in studio["cache"]:
            context, page = shell(engine, live, studio["cookie"], width=width, height=852, touch=width < 760,
                                  route="#/chat", init=f"localStorage.setItem('studio-language', '{lang}')")
            with context:
                if not studio["prepared"]:
                    prepare(page)
                    studio["prepared"] = True
                result = {}
                for section in SECTIONS:
                    visit(page, section, studio["aid"])
                    result[section] = page.evaluate(MEASURE)
            studio["cache"][key] = result
        return studio["cache"][key]
    return measure


def grid(check):
    """Раздел × ширина × язык; несделанное из TODO — xfail(strict=True) до задачи 3."""
    todo = pytest.mark.xfail(strict=True, reason="задача 3: раздел ещё не по образцу «Агентов»")
    return pytest.mark.parametrize("section,width,lang", [
        pytest.param(section, width, lang, id=f"{section}-{width}-{lang}",
                     marks=[todo] if f"{width}-{lang}" in TODO[check].get(section, ()) else [])
        for section in SECTIONS for width in WIDTHS for lang in LANGS])


@CHROMIUM
@grid("head")
def test_head_is_one_line_and_title_is_whole(measured, section, width, lang):
    head = measured(width, lang)[section]["head"]
    assert head, section
    title = head["title"]
    assert head["height"] <= 56 and (title is None or title[1] <= title[2]), head


@pytest.mark.parametrize("engine", ["chromium", "webkit"], indirect=True)
@pytest.mark.parametrize("lang,caption", [("ru", "Без проекта"), ("en", "No project")])
def test_project_heading_at_large_font(engine, live, studio, lang, caption):
    context, page = shell(engine, live, studio["cookie"], width=320, height=568, touch=True, route="#/chat",
                          init=f"localStorage.setItem('studio-language', '{lang}');"
                               "localStorage.setItem('studio-font-size', '150');")
    with context:
        title = page.get_by_role("heading", name=caption, exact=True)
        title.wait_for()
        assert page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--font-scale')") == "1.5"
        assert title.evaluate("""node => {
          const caption = node.getBoundingClientRect();
          const toggle = document.querySelector('#chats-toggle').getBoundingClientRect();
          const refresh = document.querySelector('.refresh-toggle').getBoundingClientRect();
          return caption.width > 20 && (caption.top >= refresh.bottom || caption.right <= refresh.left) && caption.left >= toggle.right
            && Math.abs(caption.top + caption.height / 2 - toggle.top - toggle.height / 2) < 2
            && getComputedStyle(node).textOverflow === 'ellipsis'
            && document.documentElement.scrollWidth <= innerWidth;
        }""")


@pytest.mark.parametrize("engine", ["chromium", "webkit"], indirect=True)
@pytest.mark.parametrize("width,height", [(320, 568), (844, 390), (1280, 900)])
def test_chat_response_controls_are_direct_and_compact(engine, live, width, height):
    mobile = width == 320
    compact = mobile or height == 390
    cookie = cookie_for(live, f"chat-controls-{engine.browser_type.name}-{width}")
    context, page = shell(engine, live, cookie, width=width, height=height, touch=compact,
                          scheme="dark" if compact else "light", route="#/chat?new=1",
                          init="localStorage.setItem('studio-font-size', '150')" if mobile else None)
    with context:
        page.evaluate(add_gateway()[2])
        page.evaluate(f"async () => (await {API}).api('POST', '/api/knowledge', {{name: 'Регламенты'}})")
        page.reload()
        for control in ("think-toggle", "role-chip", "mcp-toggle", "sampling-chip", "kb-chip"):
            button = page.locator(f".composer-opts #{control}")
            button.wait_for()
            assert button.get_attribute("aria-label")
            assert button.locator("svg").first.is_visible()
            label = button.locator(".toggle-word")
            assert label.count() == 1 and label.is_visible() == (not compact)
        model = page.locator("#model-chip")
        assert model.locator(".chip-name").bounding_box()["width"] >= 30
        model_box = model.bounding_box()
        first = page.locator(".chat-options > .ctl-chip:visible").first.bounding_box()
        if not compact:
            assert first["y"] < model_box["y"] + model_box["height"], (model_box, first)
        if first["y"] >= model_box["y"] + model_box["height"]:
            assert first["x"] == pytest.approx(model_box["x"], abs=1)
        else:
            gap = page.locator("#composer .composer-opts").evaluate("node => parseFloat(getComputedStyle(node).columnGap)")
            assert first["x"] == pytest.approx(model_box["x"] + model_box["width"] + gap, abs=1)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        for control, panel in (("role-chip", "#role-menu:popover-open"), ("sampling-chip", "#sampling-panel:popover-open"),
                               ("kb-chip", "#kb-panel:popover-open"), ("mcp-toggle", "#chat-mcp-dialog[open]")):
            page.locator(f"#{control}").click()
            page.locator(panel).wait_for()
            page.keyboard.press("Escape")
            page.locator(panel).wait_for(state="hidden")


@CHROMIUM
@grid("controls")
def test_composer_controls_match_agents(measured, section, width, lang):
    page = measured(width, lang)
    ref = page["code"]["ref"]
    assert ref, page["code"]
    data = page[section]
    for control in data["controls"]:
        assert control["font"] == ref["font"] and abs(control["height"] - ref["height"]) <= 1, (control, ref)
    assert data["selects"] == [], data["selects"]


@CHROMIUM
@grid("scroll")
def test_no_horizontal_scroll(measured, section, width, lang):
    scroll, inner = measured(width, lang)[section]["scroll"]
    assert scroll <= inner, (scroll, inner)


@pytest.mark.parametrize("engine", ["chromium", "webkit"], indirect=True)
@pytest.mark.parametrize("width,font,lang", [(320, 150, "en"), (375, 100, "ru")])
def test_media_and_translate_keep_composer_controls_on_one_row(engine, live, studio, width, font, lang):
    context, page = shell(engine, live, studio["cookie"], width=width, height=760, touch=True,
                          init=f"localStorage.setItem('studio-font-size','{font}');"
                               f"localStorage.setItem('studio-language','{lang}')")
    with context:
        if not studio["prepared"]:
            prepare(page)
            studio["prepared"] = True
        issues = {}
        if not studio.get("sample_voice"):
            page.evaluate(add_voice()[2])
            studio["sample_voice"] = True
        for section, field in (("photo", None), ("video", None), ("speech", "#speech-text"), ("translate", "#tl-input")):
            visit(page, section, studio["aid"])
            if section == "speech":
                page.locator("#chip-voice-pick").wait_for()
            if field:
                page.locator(field).evaluate("""field => {
                  field.value = 'a'.repeat(199999);
                  field.dispatchEvent(new Event('input', {bubbles: true}));
                }""")
            issues[section] = page.locator(".composer:visible .composer-bar").evaluate("""bar => {
              const controls = [...bar.querySelectorAll('.pick-trigger, .ctl-chip, .composer-go, #speech-count, #tl-count')]
                .filter(e => e.getClientRects().length);
              const bounds = bar.getBoundingClientRect();
              const submit = bar.querySelector('.composer-go').getBoundingClientRect();
              return controls.flatMap(control => {
                const r = control.getBoundingClientRect();
                const name = control.id || control.className;
                if (r.left < bounds.left - 1 || r.right > bounds.right + 1) return [name + ': overflow'];
                if (Math.abs((r.top + r.bottom - submit.top - submit.bottom) / 2) > 2) return [name + ': row'];
                if (control.matches('#speech-count, #tl-count')) {
                  const range = document.createRange();
                  range.selectNodeContents(control);
                  if (range.getClientRects().length !== 1) return [name + ': wrap'];
                }
                return [];
              });
            }""")
        assert not any(issues.values()), issues
        visit(page, "photo", studio["aid"])
        size = page.locator("#chip-size")
        assert size.locator("svg:visible").count() == 1
        assert size.get_attribute("aria-label")
        size.tap()
        page.locator('#chip-size-menu [data-value="landscape"]').tap()
        assert "1216×832" in size.get_attribute("aria-label")


@pytest.mark.parametrize("engine", ["chromium", "webkit"], indirect=True)
@pytest.mark.parametrize("width,height,font", [(320, 640, 150), (393, 852, 100), (485, 940, 110),
                                                (667, 375, 100), (768, 1024, 150), (768, 390, 150), (844, 390, 100)])
def test_toolbar_content_fits(engine, live, studio, width, height, font):
    """Проверяем содержимое, не только общий scrollWidth. У сжатого списка оставалась одна стрелка."""
    context, page = shell(engine, live, studio["cookie"], width=width, height=height, touch=True,
                          init=f"localStorage.setItem('studio-font-size','{font}')")
    with context:
        if not studio["prepared"]:
            prepare(page)
            studio["prepared"] = True
        errors = {}
        for section in ("transcribe", "video", "photo", "translate", "chat", "code", "owui"):
            visit(page, section, studio["aid"])
            if section == "code":
                page.evaluate("""() => {
                  for (const badge of document.querySelectorAll('.code-mirror-count, .code-access-count')) {
                    badge.hidden = false; badge.textContent = '12';
                  }
                }""")
            bad = page.evaluate("""() => {
              const bad = [], rect = e => e.getBoundingClientRect();
              for (const e of document.querySelectorAll('.composer .pick-trigger,.code-views button,'
                + '#code-repo-status,.code-tab-add,#owui-connect-first,#code-send,#code-composer .mic')) {
                const r = rect(e);
                if (!r.width) continue;
                const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
                if (!e.contains(hit) || r.left < -1 || r.right > innerWidth + 1) bad.push([e.id, 'hit']);
                if (e.matches('#code-send') && r.bottom > document.querySelector('#rail').getBoundingClientRect().top + 1
                    && innerWidth <= 760) bad.push([e.id, 'rail']);
                const label = e.querySelector('.pick-value');
                if (label && label.clientWidth < 24 && label.scrollWidth > label.clientWidth + 1)
                  bad.push([e.id, 'label', label.clientWidth]);
                const badge = e.querySelector(':is(.code-mirror-count,.code-access-count):not([hidden])');
                if (badge) {
                  const range = document.createRange();
                  range.selectNodeContents(e.firstChild);
                  if (range.getBoundingClientRect().right > rect(badge).left) bad.push([e.id, 'badge']);
                }
              }
              if (innerWidth <= 760 && document.querySelector('#code-send')) {
                const title = rect(document.querySelector('.code-place-project'));
                const icons = rect(document.querySelector('#refresh-app'));
                const tools = rect(document.querySelector('.code-project-tools'));
                const tabs = rect(document.querySelector('.code-tabbar'));
                if (title.right > icons.left || title.top >= icons.bottom || title.bottom <= icons.top
                    || icons.bottom > tools.top + 1 || tools.bottom > tabs.top + 1) bad.push(['header', 'rows']);
              }
              for (const e of document.querySelectorAll('#view,.composer,.code-views,.composer-opts'))
                if (e.scrollWidth > e.clientWidth + 1) bad.push([e.id || e.className, 'overflow']);
              return bad;
            }""")
            if bad:
                errors[section] = bad
        assert not errors, errors


@pytest.mark.parametrize("engine", ["webkit"], indirect=True)
def test_fields_do_not_zoom_on_iphone(engine, live, studio):
    context, page = shell(engine, live, studio["cookie"], width=390, height=844, touch=True, device_scale_factor=3,
                          route="#/chat")
    with context:
        if not studio["prepared"]:
            prepare(page)
            studio["prepared"] = True
        small, seen = {}, {}
        for section in SECTIONS:
            visit(page, section, studio["aid"])
            fonts = page.evaluate(FIELD_FONTS)
            seen[section] = len(fonts)
            small.update({f"{section}:{name}": size for name, size in fonts if size < 16})
    assert seen["code"] and seen["chat"] and not small, (small, seen)
