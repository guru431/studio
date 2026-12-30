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
from test_ui_browser import (ANSWERED, API, NO_OVERFLOW, READY, add_gateway, attach, browser, go, live,  # noqa: F401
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
        ("wait", f"{RING}.dataset.level === 'green'"),
        ("eval", "calm", f"[{RING}.className, {RING}.getAttribute('aria-label')]"),
        ("eval", "sizes", f"""[{RING}.getBoundingClientRect().width,
          !!{RING}.closest('.code-status-bar')]"""),
        long_text(21600), ("wait", f"{RING}.dataset.level === 'orange'"),
        ("eval", "warn", f"[{RING}.dataset.level, {RING}.title]"),
        long_text(28500), ("wait", f"{RING}.dataset.level === 'red'"),
        ("eval", "full", f"{RING}.dataset.level"),
        ("click", ".msg-edit"), ("eval", "editing", f"{RING}.hidden"),
        ("eval", "pending", """(() => {
          document.querySelector('.chat-edit-cancel').click();
          const ring = document.querySelector('#ctx-meter');
          return [ring.hidden, ring.textContent, ring.hasAttribute('data-used')];
        })()"""),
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
    assert v["editing"] is True and v["pending"] == [False, "—", False]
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
               ("eval", "knowledgeLayout", """(() => {
                 const action = document.querySelector('[data-quick-action=knowledge]');
                 const group = action.closest('.chat-quick-group');
                 const grid = group.querySelector('.chat-quick-grid');
                 const note = group.querySelector('a[href="#/settings/chat"]');
                 const buttons = [...grid.querySelectorAll('button')];
                 const rows = [...new Set(buttons.map(b => b.getBoundingClientRect().top))];
                 return [note?.textContent, note?.getBoundingClientRect().bottom <= grid.getBoundingClientRect().top,
                   rows.length > 1 && rows.slice(2).every((y, i) => Math.abs(y - rows[i + 1] - (rows[1] - rows[0])) < 1)];
               })()"""),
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
    for action in ("youtube", "video-info", "dub"):
        actions.extend([quick_action(action), ("wait", download), ("eval", action,
            f"document.querySelector('#media-download details[open] .media-extra select').value === '{action}'"), *back])
    presets = {"trim": "form.querySelector('details:has([name=length])').open",
               "track": "form.elements.operation.value === 'replace'",
               "probe": "form.elements.operation.value === 'probe'",
               "subtitles": "form.querySelector('.media-extra select').value === 'subtitles'",
               "merge": "form.elements.merge_files.checked",
               "frame": "form.elements.operation.value === 'frame' && !form.elements.create_frame.checked",
               "burn": "form.elements.subtitles.value === 'burn' && !form.elements.subtitles.disabled",
               "audio": "form.elements.audio_only.checked && form.elements.audio_codec.value === 'libmp3lame'",
               "compress": "form.elements.resolution.value === '1280x720' && !form.elements.resolution.disabled"}
    for action, expected in presets.items():
        actions.extend([quick_action(action), ("wait", editor), ("eval", action,
            f"(() => {{ const form = document.querySelector('#media-edit form'); return "
            f"form.querySelector('details:has(.media-extra)').open && {expected}; }})()"), *back])
    r = browser.drive(live.url + "/", actions, width=width, mobile=width == 320)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["download"] == ["#/media/download?action=download", ""]
    assert v["catalog"][0] == "download" and len(set(v["catalog"])) == len(v["catalog"]) == 106
    assert {"handwriting", "work", "work-note", "work-review", "work-trip", "work-meeting",
            "work-monitor", "work-research"} <= set(v["catalog"])
    assert 'pdf-tool-spread' in v['catalog']
    assert v["layout"] == [2 if width == 320 else 5, 1, "Быстрые действия",
                           "Напишите сообщение или прикрепите документ — PDF, DOCX, TXT, MD или фото", True, "auto", 7]
    assert v["quickSizing"] == [True, True, True]
    assert v["knowledgeLayout"] == ["Добавьте базу знаний", True, True]
    assert v["fits"]
    assert [action for action in presets if not v[action]] == []
    assert all(v[action] for action in ("youtube", "video-info", "dub"))
    assert not [request for request in r["sent"] if request in {"POST /api/chats", "POST /api/media-workbench/jobs"}], r["sent"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("admin", [False, True])
def test_quick_catalog_opens_every_tool_and_hides_external_actions_when_restricted(browser, live, admin):
    login = f"catalog-{int(admin)}"
    live.add_user(login, is_admin=admin)
    check = """(async () => {
      const root = document.querySelector('.chat-quick');
      const groups = [...root.querySelectorAll('.chat-quick-group')];
      const operations = {};
      const names = new Set();
      let help;
      const quick = id => root.querySelector('[data-quick-action="' + id + '"]');
      const open = async id => {
        quick(id).click();
        const dialog = document.querySelector('#studio-tools[open]');
        const select = dialog.querySelector('#tool-operation');
        const target = dialog.querySelector('.field select:not(#tool-operation)');
        operations[id] = [select.value, target?.value ?? null];
        if (id === 'help') help = [select.selectedOptions[0].textContent, /spark/i.test(dialog.innerText)];
        names.add(select.value);
        if (select.options.length === 2) {
          select.selectedIndex = 1 - select.selectedIndex; select.onchange(); names.add(select.value);
        }
        dialog.close();
        await new Promise(resolve => dialog.addEventListener('close', resolve, {once:true}));
      };
      for (const id of ('help fill extract compare slides word-merge markdown-file write pack mentions '
        + 'convert mail print table inspect report unpack convert-book djvu books get-book torrents rates calendar face '
        + 'person connections meetings deadlines mark-deadline mts-balance mts-packages mts-charges mts-payments '
        + 'mts-statement mts-plan mts-structure mts-delivery mts-status mts-codes').split(' ')) await open(id);
      document.querySelector('#composer .add-source').click();
      document.querySelector('#chat-file-tools').click();
      const selector = document.querySelector('#tool-operation');
      const additional = [...selector.options].map(o => o.value).filter(name => !names.has(name));
      for (const key of additional) {
        selector.value = key;
        selector.onchange();
        if (selector.value === key && document.querySelector('#tool-run')?.textContent) names.add(key);
      }
      const { toolTitles } = await import('/static/js/studio-tools.js');
      const admin = ['mts-location', 'mts-structure-sim', 'mts-personal-status', 'mts-personal', 'mts-sim-list'];
      const missing = [...toolTitles.keys()].filter(name => !admin.includes(name) && !names.has(name));
      const adminTools = [...names].filter(name => admin.includes(name));
      document.querySelector('#studio-tools').close();
      const find = root.querySelector('input'), select = root.querySelector('select');
      function matches(query) {
        find.value = query; find.oninput();
        return [...root.querySelectorAll('section:not([hidden]) button:not([hidden])')].map(b=>b.dataset.quickAction);
      }
      const search = [matches('мтс платеж'), matches('письмо MSG'), matches('djvu'), matches('xlsx топ'),
                      matches('что умеет studio'), matches('spark')];
      select.value = 'mts'; select.onchange();
      const selected = [find.value, groups.filter(g => !g.hidden).length, !quick('mts-balance').hidden];
      root.setRestricted(true);
      const protectedIds = ['mts-balance', 'web-page', 'youtube', 'torrents', 'get-book', 'rates', 'dub', 'share', 'computer',
        'work', 'work-meeting', 'work-trip', 'work-review', 'work-note', 'work-monitor', 'work-research'];
      const secured = protectedIds.every(id => quick(id).hidden) && !quick('compare').hidden && select.value === '';
      root.setRestricted(false);
      return {groups:groups.map(g=>g.querySelectorAll('button').length), operations, help, search, selected, secured, additional, missing, adminTools,
              restored:protectedIds.every(id => !quick(id).hidden)};
    })()"""
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(),
        *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
        ("wait", "!document.querySelector('#composer').hidden"),
        set_value("#chat-input", "Черновик"), ("eval", "check", check),
        ("eval", "draft", "document.getElementById('chat-input').value")])
    assert not result.get("failed"), result
    data = result["values"]["check"]
    assert data["groups"] == [7, 7, 4, 3, 3, 7, 10, 2, 3, 3, 15, 5, 6, 5, 16, 10]
    assert data["missing"] == []
    assert len(data["adminTools"]) == (5 if admin else 0)
    assert {"youtube", "video-info", "dub", "subtitles", "track", "probe", "searchable", "kb-task", "python"} <= set(data["additional"])
    assert len(data["operations"]) == 40
    for action, (operation, target) in data["operations"].items():
        assert operation == {"word-merge": "merge", "markdown-file": "document", "convert-book": "convert", "djvu": "convert",
                             "get-book": "books", "mark-deadline": "deadlines"}.get(action, action)
        if operation == "convert":
            assert target == ("epub" if action == "convert-book" else "pdf")
    assert data["help"] == ["Что умеет Studio", False]
    assert data["search"] == [["mts-payments", "mts-delivery"], ["mail"], ["djvu"], ["report"], ["help"], []]
    assert data["selected"] == ["", 1, True]
    assert data["secured"] and data["restored"] and result["values"]["draft"] == "Черновик"
    assert not any("/my-files/tools/" in url or url.endswith("/turns") for url in result["sent"])
    assert not problems(result), problems(result)


@pytest.mark.parametrize("width", [320, 1280])
def test_quick_actions_use_attachments_and_prepare_translation_without_sending(browser, live, width):
    result = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(width == 320),
        set_value("#chat-input", "Draft"), attach(files(["data.xlsx"])),
        ("wait", "document.querySelector('.quick-filter select').value === 'tables'"),
        quick_action("inspect"),
        ("eval", "prefill", "document.querySelector('#studio-tools input[type=file]').files[0]?.name"),
        ("click", "#studio-tools .field + .btn-sm"),
        ("wait", "!document.querySelector('#studio-tools[open]')"),
        ("eval", "prompt", f"[document.getElementById('chat-input').value, {CHIPS}]"),
        ("click", ".att-remove"), attach(files(["movie.srt"])),
        ("wait", "document.querySelector('.quick-filter select').value === 'subtitles'"),
        quick_action("translate-srt"),
        ("wait", "document.querySelector('#tl-chip')?.textContent.includes('movie.srt') && document.querySelector('#tl-target')?.value === 'ru'"),
        ("eval", "srt", "location.hash"), ("eval", "back", "history.back()"),
        ("wait", "document.querySelector('.chat-quick') && !document.getElementById('view').inert"),
        ("eval", "restored", """[document.querySelector('#chat-input').value,
          document.querySelector('#composer .att-name')?.textContent, document.querySelector('.quick-filter select').value]"""),
        quick_action("translate-document"),
        ("wait", "document.querySelector('#tl-quick-file:not([hidden])')"),
        ("eval", "doc", "location.hash")], width=width, mobile=width == 320)
    assert not result.get("failed"), result
    values = result["values"]
    assert values["prefill"] == "data.xlsx"
    assert values["prompt"][0].startswith("Draft\n\nПроанализируй таблицу") and values["prompt"][1] == 1
    assert values["restored"] == [values["prompt"][0], "movie.srt", ""]
    assert values["srt"] == "#/translate?action=subtitles" and values["doc"] == "#/translate?action=document"
    assert not any(url.endswith(("/turns", "/translate/files")) for url in result["sent"])
    assert not problems(result), problems(result)


def test_quick_source_sharing_and_computer_actions_require_a_choice(browser, live):
    login = "quick-sources"
    live.add_user(login)
    seed = """(async () => {
      const {api} = API_MODULE;
      const kb = await api('POST', '/api/knowledge', {name:'Notes'});
      await api('POST', '/api/knowledge/'+kb.id+'/documents', new Blob(['Row 1\\nRow 2']),
        {headers:{'x-studio-name':'notes.txt'}});
      const project = (await api('GET','/api/chat-projects')).items.find(p=>p.inbox);
      await api('POST', '/api/chat-projects/'+project.id+'/files/folders', {name:'Folder'});
      return true;
    })()""".replace("API_MODULE", API)
    steps = [*signin(login), ("wait", READY), ("eval", "seed", seed), *open_new_chat(),
             quick_action("share"), ("click", "#project-file-picker .project-file-picker button"),
             ("click", "#project-file-picker .row button:last-child"),
             ("wait", "document.querySelector('#project-link[open]')"), ("click", "#project-link .dialog-close"),
             quick_action("computer"), ("click", "#quick-computer .dialog-close")]
    for name in ("kb-source", "kb-file", "kb-password", "kb-document"):
        steps += [quick_action(name), ("click", "#quick-knowledge .project-file-picker button"),
                  ("wait", "document.querySelector('#kb-record [role=status] b')")]
        if name == "kb-source":
            steps += [set_value("#kb-record input", "Row 2"), ("eval", name, "document.querySelector('#kb-record pre').textContent")]
        else:
            steps.append(("eval", name, "document.querySelector('#kb-record [role=status]').textContent"))
        steps += [("click", "#kb-record .dialog-close"), ("click", "#quick-knowledge .dialog-close")]
    result = browser.drive(live.url + "/", steps, width=1280)
    assert not result.get("failed"), result
    v = result["values"]
    assert v["kb-source"] == "Row 2" and "Скачать" in v["kb-file"]
    assert "Скрытых полей" in v["kb-password"] and "Row 1\nRow 2" in v["kb-document"]
    assert not any("/show/" in url or url.endswith(("/project-links", "/files/upload", "/turns")) for url in result["sent"])
    assert not problems(result), problems(result)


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
