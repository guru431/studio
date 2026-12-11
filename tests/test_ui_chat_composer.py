"""Поле ввода чата (спека 2026-11-21-studio-source-capabilities-design, п. 30, 31, 2, 33): до 10 вложений в сообщении —
фото, текстовые файлы и код вместе; 11-е — словами, диалог не создаётся. Строка паспорта над полем, подсказки пустого
экрана (вставляют текст, не отправляют), кольцо заполнения контекста меняет цвет."""
import base64
import json
from types import SimpleNamespace

import pytest

from fakes import PNG_REAL
from scans import scan_pdf
from test_mcp import TOKEN as MCP_TOKEN, URL as MCP_URL
from test_mcp_dialog import server
from test_ui_browser import (ANSWERED, API, NO_OVERFLOW, READY, attach, browser, live,  # noqa: F401
                             live_sql, open_new_chat, problems, set_value, signin)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]

PHOTO = base64.b64encode(PNG_REAL).decode()
CHIPS = "document.querySelectorAll('#composer .att-chip').length"


def files(names) -> str:
    """Выражение JS со списком File: `*.png` — настоящая картинка, прочие — строка текста."""
    made = [f"new File([Uint8Array.from(atob({PHOTO!r}), c => c.charCodeAt(0))], '{n}', {{ type: 'image/png' }})"
            if n.endswith(".png") else f"new File(['line of {n}\\n'], '{n}')" for n in names]
    return "[" + ", ".join(made) + "]"


@pytest.mark.parametrize("width", [320, 1280])
def test_ten_attachments_pass_eleventh_is_refused_with_words(browser, live, width):
    ten = [f"p{i}.png" for i in range(5)] + ["main.py", "data.csv", "conf.json", "notes.txt", "readme.md"]
    before = len(live.gw.chat_requests)
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(width == 320),
        ("eval", "draft", "location.hash"),
        ("eval", "accept", "document.querySelector('#attach').accept"),
        attach(files(ten)), ("wait", f"{CHIPS} === 10"),
        ("eval", "quiet", "document.querySelector('#chat-error').textContent"),
        attach(files(["extra.log"])), ("wait", f"{CHIPS} === 11 && document.querySelector('#chat-error').textContent"),
        ("eval", "picked", "document.querySelector('#chat-error').textContent"),
        ("eval", "fits", NO_OVERFLOW),
        ("type", "#chat-input", "Что здесь?"), ("click", "#send"), ("idle",),
        ("eval", "refused", f"[document.querySelector('#chat-error').textContent, location.hash, {CHIPS}]"),
        ("click", "#composer .att-chip:last-child .att-remove"), ("wait", f"{CHIPS} === 10"),
        ("click", "#send"), ("wait", ANSWERED),
        ("eval", "sent", f"""(async () => {{ const m = {API};
          const d = await m.api('GET', '/api/chats/' + location.hash.split('/')[2]);
          return d.messages[0].attachments.map(a => a.name).sort(); }})()""")],
        width=width, mobile=width == 320)
    assert not r.get("failed"), r
    v = r["values"]
    assert ".py" in v["accept"].split(",") and ".csv" in v["accept"].split(",") and "image/*" in v["accept"]
    assert v["quiet"] == ""
    assert v["picked"] == "не больше 10 вложений в сообщении" and v["fits"] is True
    assert v["refused"] == ["не больше 10 вложений в сообщении", v["draft"], 11]
    assert v["sent"] == sorted(ten)
    assert r["sent"].count("POST /api/chats") == 1, r["sent"]   # один диалог — под отправленный ход
    assert len(live.gw.chat_requests) == before + 1
    parts = [m for m in live.gw.chat_requests[-1]["messages"] if m["role"] == "user"][-1]["content"]
    assert sum(p["type"] == "image_url" for p in parts) == 4
    assert '<document name="main.py">\n```python\n' in parts[0]["text"]
    assert not problems(r), problems(r)


PASSPORT = "document.querySelector('#chat-passport')"
RING = "document.querySelector('#ctx-meter')"


def long_text(n) -> tuple:
    """Поле ввода — `n` знаков разом и событие input, как от человека."""
    return ("eval", "typed", f"(() => {{ const e = document.querySelector('#chat-input'); e.value = 'x'.repeat({n});"
                             " e.dispatchEvent(new Event('input', {bubbles: true})); return e.value.length; })()")


@pytest.mark.parametrize("width", [320, 1280])
def test_passport_warning_and_context_ring(browser, live, width):
    live_sql(live, "UPDATE section_links SET models = ? WHERE section = 'chat'",
             (json.dumps(["local-text-role"]),))
    live_sql(live, "UPDATE connections SET passport = ? WHERE kind = 'srvllm'",
             (json.dumps({"models": [{"id": "local-text-role", "caps": [{"name": "chat", "source": "probe"}]}]}),))
    live_sql(live, """UPDATE connections SET model_options =
                     json_set(model_options, '$.chat."local-text-role"', json(?)) WHERE kind = 'srvllm'""",
             (json.dumps({"context_window": 10000}),))
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(width == 320),
        ("eval", "quiet", f"[{PASSPORT}.hidden, {RING}.hidden]"),
        attach(files(["p.png", "notes.txt"])), ("wait", f"!{PASSPORT}.hidden"),
        ("eval", "warned", f"{PASSPORT}.textContent"),
        ("click", "#chat-passport .passport-model"), ("wait", "document.querySelector('#model-menu').matches(':popover-open')"),
        ("press", "Escape"), ("wait", "!document.querySelector('#model-menu').matches(':popover-open')"),
        ("click", "#chat-passport .passport-drop"), ("wait", f"{CHIPS} === 1 && {PASSPORT}.hidden"),
        ("eval", "left", "document.querySelector('#composer .att-chip .att-name').textContent"),
        ("click", "#composer .att-chip .att-remove"), ("wait", f"{CHIPS} === 0"),
        ("type", "#chat-input", "Привет"), ("click", "#send"), ("wait", ANSWERED),
        ("wait", f"!{RING}.hidden"),
        ("eval", "calm", f"[{RING}.className, {RING}.getAttribute('aria-label')]"),
        ("eval", "sizes", f"""[{RING}.getBoundingClientRect().width,
          !!{RING}.closest('.code-status-bar')]"""),
        long_text(21600), ("wait", f"{RING}.dataset.level === 'orange'"),
        ("eval", "warn", f"[{RING}.dataset.level, {RING}.title]"),
        long_text(28500), ("wait", f"{RING}.dataset.level === 'red'"),
        ("eval", "full", f"{RING}.dataset.level"),
        ("eval", "fits", NO_OVERFLOW)],
        width=width, mobile=width == 320)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["quiet"] == [True, True]
    assert v["warned"] == "Модель по паспорту не смотрит фотоУбрать фотоСменить модель"
    assert v["left"] == "notes.txt"
    assert v["calm"][0] == "code-context" and v["calm"][1].startswith("Контекст ~")
    ring, in_bar = v["sizes"]
    assert ring >= 22 and in_bar is True
    assert v["warn"][0] == "orange"
    usage, counts = v["warn"][1].replace(" ", " ").split(" % (")
    used, limit = counts.removesuffix(")").split(" из ")
    assert limit == "10 000"
    assert usage == f"Контекст ~{(int(used.replace(' ', '')) + 50) // 100}"
    assert v["full"] == "red"
    assert v["fits"] is True
    assert not problems(r), problems(r)


PROMPTS = [{"name": "brief", "title": "Обзор темы", "description": "Короткий обзор",
            "arguments": [{"name": "topic", "description": "Тема", "required": True}]}]
SUGGEST = "document.querySelectorAll('#chat-suggest .suggest-chip')"


@pytest.mark.parametrize("width", [320, 1280])
def test_suggestion_inserts_text_without_sending(browser, live, width):
    server(SimpleNamespace(gw=live.gw), prompts=PROMPTS)
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY),
        ("eval", "setup", f"""(async () => {{ const m = {API};
          const conn = (await m.api('GET', '/api/connections')).items.find(c => c.kind === 'srvllm');
          await m.api('PUT', '/api/connections/' + conn.id + '/profile', {{ suggestions: [
            {{ title: 'Сводка', text: 'Сделай сводку' }}] }});
          if (!(await m.api('GET', '/api/mcp')).items.some(s => s.name === 'Prompts'))
            await m.api('POST', '/api/mcp', {{ name: 'Prompts', url: {MCP_URL!r}, token: {MCP_TOKEN!r} }});
          return conn.id; }})()"""),
        # чат мог открыться первым экраном до профиля: заново
        ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
        *open_new_chat(width == 320), ("wait", f"{SUGGEST}.length === 1"),
        ("click", "#chat-suggest .suggest-chip[data-source=profile]"),
        ("eval", "inserted", "document.querySelector('#chat-input').value"),
        ("eval", "mcp", f"""(async () => {{ const m = {API};
          const sid = (await m.api('GET', '/api/mcp')).items.find(s => s.name === 'Prompts').id;
          const c = await m.api('POST', '/api/chats', {{}});
          await m.api('PATCH', '/api/chats/' + c.id, {{ mcp_ids: [sid] }});
          location.hash = '#/chat/' + c.id; return sid; }})()"""),
        ("wait", f"{SUGGEST}.length === 2"),
        ("click", "#chat-suggest .suggest-chip[data-source=mcp]"),
        ("wait", "document.querySelector('.suggest-form')?.matches(':popover-open')"),
        ("type", ".suggest-form input[name=topic]", "кино"), ("click", ".suggest-form .suggest-go"),
        ("wait", "document.querySelector('#chat-input').value.endsWith('Обзор: кино')"),
        ("eval", "after", "[document.querySelector('#chat-input').value, document.querySelectorAll('#messages .msg').length,"
                          " document.querySelector('.suggest-form').matches(':popover-open')]"),
        ("eval", "fits", NO_OVERFLOW)],
        width=width, mobile=width == 320)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["inserted"] == "Сделай сводку"
    # у другого диалога — свой черновик (спека 2026-11-25, п. 21): вставленное в новом диалоге там и осталось
    assert v["after"] == ["Обзор: кино", 0, False]
    assert not [s for s in r["sent"] if s.endswith("/turns")], r["sent"]
    assert v["fits"] is True
    assert not problems(r), problems(r)


def quick_action(name):
    return ("click", f"[data-quick-action='{name}']")


@pytest.mark.parametrize("width", [320, 1280])
def test_quick_media_actions_open_forms_with_presets_and_keep_draft(browser, live, width):
    draft = "Набранный черновик"
    chat = f"document.querySelector('#chat-input')?.value === {draft!r} && !document.getElementById('view').inert"
    download = "document.querySelector('#media-tab-download[aria-selected=true]')"
    editor = "document.querySelector('#media-tab-edit[aria-selected=true]')"
    back = [("eval", "back", "history.back()"), ("wait", chat)]
    actions = [*signin(), ("wait", READY), *open_new_chat(width == 320),
               ("eval", "catalog", "[...document.querySelectorAll('#messages [data-quick-action]')]"
                ".filter(e => !e.closest('dialog,[hidden]') && e.getClientRects().length).map(e => e.dataset.quickAction)"),
               ("eval", "fits", f"({NO_OVERFLOW}) && [...document.querySelectorAll('.chat-quick, .chat-quick-grid')]"
                ".every(e => e.scrollWidth <= e.clientWidth)"),
               ("eval", "layout", """(() => {
                 const grid = document.querySelector('.chat-quick-grid');
                 const dimensions = [...document.querySelectorAll('.chat-quick-action')].map(button => {
                   const rect = button.getBoundingClientRect(); return `${Math.round(rect.width)}:${rect.height}`;
                 });
                 const scroll = document.getElementById('messages'), composer = document.getElementById('composer');
                 return [getComputedStyle(grid).gridTemplateColumns.split(' ').length, new Set(dimensions).size,
                   document.querySelector('.chat-quick-title').textContent, document.getElementById('chat-input').placeholder,
                   Math.abs(scroll.getBoundingClientRect().right - composer.getBoundingClientRect().right) < 1,
                   getComputedStyle(scroll).scrollbarWidth, grid.children.length];
               })()"""),
               ("eval", "quickSizing", """(() => {
                 const scroll = document.getElementById('messages');
                 const grid = document.querySelector('.chat-quick').getBoundingClientRect();
                 const composer = document.getElementById('composer').getBoundingClientRect();
                 const label = document.querySelector('[data-quick-action=download-range] .chat-quick-label');
                 const original = label.textContent;
                 const fullTitle = label.parentElement.title === original;
                 label.textContent = `${original} `.repeat(5);
                 const style = getComputedStyle(label);
                 const visibleHeight = label.getBoundingClientRect().height;
                 const twoLines = visibleHeight <= 2 * parseFloat(style.lineHeight) + 1 && label.scrollHeight > visibleHeight;
                 label.textContent = original;
                 return [grid.width >= composer.width * .85 && grid.left - composer.left >= 10
                   && scroll.getBoundingClientRect().left + scroll.clientWidth - grid.right >= 10, twoLines, fullTitle];
               })()"""), set_value("#chat-input", draft),
               quick_action("download"), ("wait", download),
               ("eval", "download", "[location.hash, document.querySelector('#media-url').value]"), *back,
               quick_action("download-range"),
               ("wait", f"{download} && document.querySelector('#media-download form details').open"), *back]
    presets = {"trim": "form.querySelector('details:has([name=length])').open",
               "merge": "form.elements.merge_files.checked", "frame": "form.elements.create_frame.checked",
               "burn": "form.elements.subtitles.value === 'burn' && !form.elements.subtitles.disabled",
               "audio": "form.elements.audio_only.checked && form.elements.audio_codec.value === 'libmp3lame'",
               "compress": "form.elements.resolution.value === '1280x720' && !form.elements.resolution.disabled"}
    for action, expected in presets.items():
        actions.extend([quick_action(action), ("wait", editor), ("eval", action,
            f"(() => {{ const form = document.querySelector('#media-edit form'); return {expected}; }})()"), *back])
    r = browser.drive(live.url + "/", actions, width=width, mobile=width == 320)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["download"] == ["#/media/download?action=download", ""]
    assert v["catalog"][0] == "download" and len(set(v["catalog"])) == len(v["catalog"]) == 42
    assert v["layout"] == [2 if width == 320 else 5, 1, "Быстрые действия",
                           "Напишите сообщение или прикрепите документ — PDF, DOCX, TXT, MD или фото", True, "auto", 9]
    assert v["quickSizing"] == [True, True, True]
    assert v["fits"] and all(v[action] for action in presets)
    assert not [request for request in r["sent"] if request in {"POST /api/chats", "POST /api/media-workbench/jobs"}], r["sent"]
    assert not problems(r), problems(r)


def test_pdf_quick_action_opens_the_selected_tool_and_processes_uploaded_pdf(browser, live):
    payload = base64.b64encode(scan_pdf("ink")).decode()
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(),
        quick_action("pdf-tool-rotate"),
        ("wait", "document.querySelector('#pdf-tools:not([hidden]) #pdf-operation')?.value === 'rotate'"),
        ("eval", "upload", f"""(() => {{
          const input = document.getElementById('pdf-input');
          const files = new DataTransfer();
          files.items.add(new File([Uint8Array.from(atob({payload!r}), c => c.charCodeAt(0))], 'Страница.pdf',
            {{type: 'application/pdf'}}));
          input.files = files.files;
          input.dispatchEvent(new Event('change'));
          return input.multiple;
        }})()"""),
        ("click", "#pdf-run"), ("wait", "document.querySelector('#pdf-download')"),
        ("eval", "status", "document.getElementById('pdf-tools-status').textContent"),
        ("eval", "fits", NO_OVERFLOW),
        ("click", "#pdf-tools-link"), ("wait", "document.getElementById('pdf-tools')?.hidden")], width=320, mobile=True)
    assert not r.get("failed"), r
    assert r["values"]["upload"] is False and r["values"]["status"] == "Файл готов" and r["values"]["fits"]
    assert "POST /api/ocr/pdf-tools/rotate" in r["sent"] and "POST /api/ocr" not in r["sent"]
    assert not problems(r), problems(r)


def test_quick_chat_and_section_actions_prepare_work_without_sending(browser, live):
    draft = "document.querySelector('#messages .chat-quick') && !document.getElementById('view').inert"
    back = [("eval", "back", "history.back()"), ("wait", draft)]
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(),
        quick_action("web-page"), ("wait", "document.querySelector('#web-toggle').getAttribute('aria-pressed') === 'true'"),
        ("eval", "query", "document.querySelector('#chat-input').value"),
        quick_action("document"), ("eval", "document", "document.querySelector('#chat-input').value"),
        quick_action("pdf-tables"), ("wait", "document.querySelector('#ocr-quick-result')?.textContent.includes('.xlsx')"),
        *back, quick_action("image-edit"), ("wait", "document.querySelector('#photo-quick-pick')?.hidden === false"),
        *back, quick_action("own-voice"), ("wait", "document.querySelector('#voice-dialog')?.open"),
        ("click", "#voice-dialog .dialog-close"), *back,
        quick_action("jobs"), ("wait", "document.querySelector('#jobs-panel')?.open")], width=1280)
    assert not r.get("failed"), r
    assert r["values"]["query"].startswith("Прочитай страницу")
    assert r["values"]["document"].startswith(r["values"]["query"].rstrip() + "\n\nСоставь документ")
    assert not [request for request in r["sent"] if request == "POST /api/chats" or request.endswith("/turns")], r["sent"]
    assert not problems(r), problems(r)
