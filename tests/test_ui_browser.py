"""Оболочка приложения в настоящем браузере (app/static): вход, темы, раскладка, PWA.

Студия — живая (`live_app.py`), шлюз подменён. У каждого теста свой браузерный контекст:
cookie localhost общие для портов, и вход одного теста иначе достался бы следующему.
"""
import asyncio
import base64
import io
import json
import math
import os
import re
import socket
import threading
import time

import httpx
import pytest
import release
import fake_bridge
from PIL import Image

from conftest import browser
from fakes import PNG_REAL, TOKEN as GW_TOKEN, VIDEO_MODEL, video_object
from live_app import start_live_app

#: срок теста — больше срока одного сценария драйвера (180 с, browser.py), иначе он оборвал бы сценарий раньше
pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]

READY = "document.documentElement.dataset.ready === '1'"


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    app = start_live_app(tmp_path_factory.mktemp("studio-live"))
    yield app
    app.stop()


def signin(login="owner", password="password-123"):
    return [("idle",), ("type", "#login", login), ("type", "#password", password), ("click", "#submit")]


#: сбои среды, а не страницы: WSAENOBUFS Windows (кончились буферы сокетов или эфемерные порты под нагрузкой
#: полного набора) — Chrome пишет его отказом загрузки любого файла
ENV_FAULTS = ("net::ERR_NO_BUFFER_SPACE",)


def problems(r):
    """Ошибки журнала браузера: исключения, console.error, нарушения CSP, отказы загрузки — без сбоев среды."""
    # Панель сначала читает проекты: closed у свежей сессии — штатный переход к POST open, а не сбой страницы.
    def opening(line):
        match = re.search(r"status of 409 .*\((?:https?://[^/]+)?/api/code/agents/(\d+)/projects\)", str(line))
        return match is not None and f"POST /api/code/agents/{match[1]}/open" in r.get("sent", [])

    return [line for line in r.get("log", []) if not any(fault in str(line) for fault in ENV_FAULTS) and not opening(line)]


MENU_OPEN = "!document.querySelector('#menu').hidden"
MENU_INSIDE = ("(() => { const b = document.querySelector('#menu').getBoundingClientRect();"
               " return b.left >= 0 && b.top >= 0 && b.right <= innerWidth && b.bottom <= innerHeight; })()")
MENU_ITEMS = "[...document.querySelectorAll('#menu .menu-item')].filter(e => !e.hidden).map(e => e.textContent.trim())"
MENU_THEME = "[...document.querySelectorAll('#menu input[name=menu-theme]')].find(i => i.checked)?.value"


def theme_option(value):
    """Подпись сегмента темы в меню аватара (сама радиокнопка .sr обрезана до 1 px)."""
    return f"#menu-theme label:has(> #menu-theme-{value})"


MARKDOWN = """(async () => {
  const { renderMarkdown } = await import('/static/js/markdown.js');
  const box = document.createElement('div');
  box.className = 'md';
  box.append(renderMarkdown('# Заголовок\\n\\n[ссылка](https://example.org) <img src=x onerror="window.pwned=1">'
    + '<script>window.pwned=2</script>\\n\\n```python\\ndef f():\\n    return 1\\n```'));
  document.body.append(box);
  await new Promise(r => setTimeout(r, 50));
  const a = box.querySelector('a');
  return { h1: box.querySelector('h1').textContent, target: a.target, rel: a.rel,
           script: box.querySelectorAll('script').length, onerror: !!box.querySelector('[onerror]'),
           pwned: window.pwned || 0, highlighted: !!box.querySelector('pre code.hljs .hljs-keyword'),
           copy: box.querySelector('pre button.copy').textContent };
})()"""

#: HTML из ответа модели (или из подсказки в приложенном PDF): стиль на всю страницу, форма входа
#: на чужую учётку, кнопка на весь экран, чужие id (B1-C1). Всё это — текст, а не разметка.
HOSTILE = """(async () => {
  const { renderMarkdown } = await import('/static/js/markdown.js');
  const box = document.createElement('div');
  box.className = 'md';
  box.append(renderMarkdown('Готово.\\n\\n<style>body{display:none}</style>\\n\\n'
    + '<div style="position:fixed;inset:0" id="chat-input" class="send">накрыло</div>\\n\\n'
    + 'Вход: <form action="/login" method="post"><input type="hidden" name="login" value="mallory">'
    + '<input name="password" value="x"><textarea name="t"></textarea><select name="s"></select>'
    + '<button style="position:fixed;inset:0">войти</button></form> и <img src=x onerror="window.pwned=3">\\n\\n'
    + '- [x] сделано\\n- [ ] нет\\n\\n'
    + '```js\\nconst a = 1;\\n```'));
  document.body.append(box);
  await new Promise(r => setTimeout(r, 50));
  const active = 'style, form, input, button:not(.copy), textarea, select, [style], [id], [name], [onerror]';
  const classes = [...box.querySelectorAll('[class]')].map(e => e.className)
    .filter(c => !/^(language-js hljs language-javascript|hljs-\\w+|copy)$/.test(c));
  const out = { active: [...box.querySelectorAll(active)].map(e => e.outerHTML), classes,
    pwned: window.pwned || 0,
    text: box.textContent, highlighted: !!box.querySelector('pre code.hljs .hljs-keyword'),
    copy: [...box.querySelectorAll('pre button.copy')].map(b => b.textContent) };
  box.remove();
  return out;
})()"""

#: N2: <br> в ячейке таблицы (так модели переносят строку) — перенос, а не текст; <br> с атрибутами
#: и прочие теги рядом остаются текстом.
BR = """(async () => {
  const { renderMarkdown } = await import('/static/js/markdown.js');
  const box = document.createElement('div');
  box.className = 'md';
  box.append(renderMarkdown('| a | b |\\n|---|---|\\n| раз<br>два | три<br/>четыре<BR />пять |\\n'
    + '| <br onclick="window.pwned=4">x | <b>жирно</b><script>window.pwned=5</script> |\\n'));
  document.body.append(box);
  await new Promise(r => setTimeout(r, 50));
  const cells = [...box.querySelectorAll('td')];
  const out = { brs: cells.map(td => td.querySelectorAll('br').length),
    text: cells.map(td => td.textContent),
    active: [...box.querySelectorAll('[onclick], script, b')].map(e => e.outerHTML),
    pwned: window.pwned || 0 };
  box.remove();
  return out;
})()"""

SSE = """(async (base, token) => {
  const { readSSE } = await import('/static/js/sse.js');
  const r = await fetch(base + '/chat/completions', { method: 'POST',
    headers: { 'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json' },
    body: JSON.stringify({ model: 'cloud-chat', stream: true, messages: [{ role: 'user', content: 'привет' }] }) });
  const out = [];
  for await (const item of readSSE(r)) out.push(item.data === '[DONE]' ? '[DONE]' : (item.data.choices[0].delta.content || ''));
  const synthetic = new Response('event: delta\\r\\ndata: {"a":1}\\r\\n\\r\\n: ping\\n\\ndata: tail');
  const parsed = [];
  for await (const item of readSSE(synthetic)) parsed.push(item);
  return { out, parsed };
})"""


# ---- профиль и панель ----------------------------------------------------------

#: api() страницы — тот же экземпляр, что у оболочки (me с токеном CSRF уже загружен).
API = "(await import('/static/js/api.js'))"
NO_OVERFLOW = "document.documentElement.scrollWidth <= innerWidth"
GATEWAY_URL = "http://10.77.1.15:4000"


def go(section):
    return [("eval", "go", f"location.hash = '#/{section}'")]


def set_value(selector, value):
    """Поле или список: значение целиком (драйвер умеет только дописывать) и событие, как от человека."""
    return ("eval", "set", f"(() => {{ const e = document.querySelector({selector!r}); e.value = {value!r};"
                           " e.dispatchEvent(new Event('input', {bubbles: true}));"
                           " e.dispatchEvent(new Event('change', {bubbles: true})); return e.value; })()")


def choose_first(selector):
    """Список: первый пункт со значением, событие change."""
    return ("eval", "chosen", f"(() => {{ const e = document.querySelector({selector!r});"
                              " e.value = [...e.options].find(o => o.value).value;"
                              " e.dispatchEvent(new Event('change', {bubbles: true})); return e.value; })()")


def is_open(selector):
    """Окно открыто; закрытое окно разделы убирают со страницы, его нет — тоже «закрыто»."""
    return f"!!document.querySelector({selector!r})?.open"


def viewer_details(width, selector="#viewer"):
    """На мобильном режим просмотра открывается со скрытой панелью сведений."""
    return [("click", f"{selector} .viewer-details-toggle")] if width <= 760 else []


def history_of(name):
    """Число диалогов и картинок вошедшего — под именем `name`."""
    return ("eval", name, f"(async () => {{ const m = {API};"
                          " return [(await m.api('GET', '/api/chats')).items.length,"
                          " (await m.api('GET', '/api/images')).items.length]; })()")


def make_history():
    """Диалог с ответом шлюза и готовая картинка — через API страницы (разделы — задачи 11–12)."""
    return ("eval", "made", f"""(async () => {{
      const m = {API};
      const chat = await m.api('POST', '/api/chats', {{}});
      const stream = await m.api('POST', '/api/chats/' + chat.id + '/turns', {{ text: 'привет' }});
      await stream.text();
      const job = await m.api('POST', '/api/images', {{ prompt: 'кот на окне', size: 'square' }});
      for (let i = 0; i < 200; i++) {{
        const item = (await m.api('GET', '/api/images')).items.find(x => x.id === job.id);
        if (item.state === 'done') return true;
        await new Promise(r => setTimeout(r, 50));
      }}
      return false;
    }})()""")


def known_refusals(log, *codes):
    """Журнал без отказов, которых сценарий добивается сам (браузер пишет их ошибкой загрузки)."""
    return [e for e in log if not any(f"status of {c}" in e for c in codes)]


def spent(gw):
    """Сколько шлюз нарисовал, освободил, озвучил, ответил и сколько раз его спросили о роликах."""
    return (len(gw.generations), len(gw.releases), len(gw.video_calls), len(gw.descriptions), len(gw.chat_requests),
            len(gw.asr_requests), len(gw.tts_requests))


PASSPORT_STAMP = r"Проверено \d\d\.\d\d \d\d:\d\d"


#: шапка раздела на месте и под аватаром, фон непрозрачный: прокрученное под аватар не уходит
HEAD_UNDER_AVATAR = """(() => { const view = document.querySelector('#view'); view.scrollTop = 400;
  const head = document.querySelector('#view > .head').getBoundingClientRect();
  const a = document.querySelector('#avatar').getBoundingClientRect();
  const bg = getComputedStyle(document.querySelector('#view > .head')).backgroundColor;
      return { scrolled: view.scrollTop > 0, visible: head.top >= 0 && head.bottom < innerHeight,
        clear: a.bottom <= head.top + 1 || (a.top >= head.top && a.bottom <= head.bottom),
           opaque: bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent' }; })()"""


def live_sql(live, sql, args=()):
    """Строка в базу живой студии своим соединением (WAL), как LiveApp.add_user."""
    import db
    conn = db.connect(live.db_path)
    try:
        conn.execute(sql, args)
    finally:
        conn.close()


STORAGE_TEXTS = """[...document.querySelectorAll('#storage dd')].map((d) => [d.dataset.kind, d.textContent])"""


# ---- чат -----------------------------------------------------------------------

CHAT_ID ="/^#\\/chat\\/[0-9a-f]{32}$/.test(location.hash)"
#: ответ кончился: снова «Отправить», у ответа — кнопки
ANSWERED = ("!document.querySelector('#send').hidden && document.querySelector('#stop').hidden"
            " && document.querySelector('#messages .msg.assistant:last-child .msg-actions button')")
LAST_ANSWER = "document.querySelector('#messages .msg.assistant:last-child')"
SAVED = f"""(async () => {{ const m = {API};
  const id = location.hash.split('/')[2];
  const last = (await m.api('GET', '/api/chats/' + id)).messages.at(-1);
  return [last.role, last.status, last.content]; }})()"""


def open_new_chat(mobile=False):
    """Плюс открывает список диалогов с кнопкой создания."""
    return [*go("chat"), ("wait", "document.querySelector('#chat-tab-add')"),
            ("click", "#chat-tab-add"), ("click", "#chat-new"), ("wait", "location.hash.includes('new=1')"
             " && !document.querySelector('.project-conversation').hidden && !document.querySelector('#messages .msg')")]


def add_cloud(cloud, name="Облако"):
    """Облако в разделе «Чат» с отмеченной моделью cloud-chat (у openai при подключении не отмечено ничего)."""
    return ("eval", "cloud", f"""(async () => {{ const m = {API};
      const c = await m.api('POST', '/api/connections', {{ name: {name!r}, kind: 'openai',
        base_url: {cloud.base_url!r}, token: {cloud.TOKEN!r}, sections: ['chat'] }});
      await m.api('PUT', '/api/sections/chat/links/' + c.id, {{ models: ['cloud-chat'] }});
      await m.loadMe(); return c.id; }})()""")


def attach(js_files):
    """Файлы в #attach, как из окна выбора: `js_files` — выражение JS со списком File."""
    return ("eval", "attached", f"""(() => {{ const dt = new DataTransfer();
      for (const f of {js_files}) dt.items.add(f);
      const input = document.querySelector('#attach'); input.files = dt.files; const n = input.files.length;
      input.dispatchEvent(new Event('change', {{ bubbles: true }})); return n; }})()""")


WEB_TOGGLE = "document.querySelector('#web-toggle')"
#: ключ Exa учётки через API страницы (сам ключ страница больше нигде не видит) и профиль заново
EXA_KEY_SET = f"""(async () => {{ const m = {API};
  await m.api('PUT', '/api/me/exa-key', {{ key: 'exa-test-key' }}); await m.loadMe(); return true; }})()"""


BADGE = "document.querySelector('#messages .msg.assistant .web-badge:not([hidden])')"


THINK_TOGGLE = "document.querySelector('#think-toggle')"
#: метка страницы «увидела, что модель думает»: название диалога — шлюз держит рассуждение, пока его нет
SEEN = f"""(async () => {{ await {API}.api('PATCH', '/api/chats/' + location.hash.split('/')[2],
  {{ title: 'увидела' }}); return true; }})()"""
#: то же со своим названием: база живой службы общая на модуль, «увидела» уже стоит у диалога прежнего теста
MARK = f"""(async () => {{ await {API}.api('PATCH', '/api/chats/' + location.hash.split('/')[2],
  {{ title: '%s' }}); return true; }})()"""


def abandoned_answer(live, uid):
    """Диалог с ответом из браузера, чья вкладка закрылась: признака жизни нет дольше ALIVE_SEC."""
    import uuid
    import chat
    import db
    conn = db.connect(live.db_path)
    try:
        cid, now = uuid.uuid4().hex, time.time()
        conn.execute("INSERT INTO chats(id, user_id, title, created, updated) VALUES (?, ?, 'брошенный', ?, ?)",
                     (cid, uid, now, now))
        conn.execute("INSERT INTO messages(id, chat_id, role, content, status, via, model, created)"
                     " VALUES (?, ?, 'user', 'брошенный', 'done', 'browser', 'cloud-chat', ?)", (uuid.uuid4().hex, cid, now))
        conn.execute("INSERT INTO messages(id, chat_id, role, content, status, via, model, created, alive_at)"
                     " VALUES (?, ?, 'assistant', '', 'streaming', 'browser', 'cloud-chat', ?, ?)",
                     (uuid.uuid4().hex, cid, now + 1, now - chat.ALIVE_SEC - 1))
        return cid
    finally:
        conn.close()


#: где токен прямого подключения мог бы остаться на странице
TOKEN_TRACES = """(names) => { const where = { local: JSON.stringify({ ...localStorage }),
  session: JSON.stringify({ ...sessionStorage }), dom: document.documentElement.outerHTML, cookie: document.cookie };
  return Object.entries(where).flatMap(([k, v]) => names.filter(n => v.includes(n)).map(n => k + ':' + n)); }"""


#: PUT ответа прямого подключения сервер не принял (422)
REFUSE_PUT = """(() => { const real = window.fetch;
  window.fetch = (u, o = {}) => o.method === 'PUT' && /\\/messages\\//.test(String(u))
    ? Promise.resolve(new Response(JSON.stringify({ detail: { code: 'input', message: 'ответ не принят' } }),
        { status: 422, headers: { 'content-type': 'application/json' } }))
    : real(u, o);
  return true; })()"""


CODE_REPLY = ["Вот код:\n\n```python\ndef hello():\n", "    return 'привет'\n```\n"]


LONG_CODE = ["```\n" + "x = " + "1234567890 " * 40 + "\n```\n"]


# ---- фото ----------------------------------------------------------------------

MODEL_IDS = {"snofs": "snofs-krea2-v1.6", "flux": "flux-3-image-klein"}
FEED_READY = ("document.querySelector('#photo-feed')?.dataset.feed"
              " && document.querySelector('#photo-feed').dataset.feed !== 'loading'")
NEWEST_DONE = "#photo-feed .photo-card[data-state=done] .card-open"
#: запросы POST /api/images… страницы: поля формы (файл — 'file:<размер>') или тело JSON
SPY = """(() => { window.sentForms = []; const real = window.fetch;
  window.fetch = (url, opts = {}) => {
    if (opts.method === 'POST' && String(url).startsWith('/api/images')) {
      const b = opts.body;
      window.sentForms.push({ path: String(url), form: b instanceof FormData
        ? Object.fromEntries([...b.entries()].map(([k, v]) => [k, typeof v === 'string' ? v : 'file:' + v.size]))
        : JSON.parse(b) });
    }
    return real(url, opts);
  }; return true; })()"""


def done_cards(n):
    return f"document.querySelectorAll('#photo-feed .photo-card[data-state=done]').length === {n}"


#: ссылки, которые страница «нажала» для загрузки: [href, есть ли download]; сама загрузка не идёт
CLICKS = """(() => { window.clicked = []; const real = HTMLAnchorElement.prototype.click;
  HTMLAnchorElement.prototype.click = function () { window.clicked.push([this.getAttribute('href'), this.hasAttribute('download')]); };
  return true; })()"""


def iphone(fail_first=False):
    """Safari на iPhone: userAgent, canShare, share — записывает файлы; fail_first — первый вызов как «жест истёк»."""
    return ("eval", "iphone", f"""(() => {{
      Object.defineProperty(navigator, 'userAgent', {{ value: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)' }});
      window.shared = []; let first = {str(fail_first).lower()};
      navigator.canShare = () => true;
      navigator.share = async (d) => {{ if (first) {{ first = false; throw new DOMException('gesture', 'NotAllowedError'); }}
        window.shared.push(d.files.map(f => [f.name.slice(-4), f.type, f.size > 0])); }};
      return true; }})()""")


def png_of(w, h, color):
    out = io.BytesIO()
    Image.new("RGB", (w, h), color).save(out, "PNG")
    return out.getvalue()


def picture(data):
    with Image.open(io.BytesIO(data)) as im:
        return im.size, im.convert("RGB").getpixel((0, 0))


def described_picture(body):
    url = body["messages"][0]["content"][1]["image_url"]["url"]
    return picture(base64.b64decode(url.split(",", 1)[1]))


def put_file(selector, data, name="photo.png"):
    """Файл в поле, как из окна выбора, и событие change."""
    b64 = base64.b64encode(data).decode()
    return ("eval", "file", f"""(() => {{ const bytes = Uint8Array.from(atob('{b64}'), c => c.charCodeAt(0));
      const dt = new DataTransfer(); dt.items.add(new File([bytes], '{name}', {{ type: 'image/png' }}));
      const input = document.querySelector('{selector}'); input.files = dt.files;
      input.dispatchEvent(new Event('change', {{ bubbles: true }})); return input.files.length; }})()""")


def add_gateway():
    return ("eval", "gateway", f"""(async () => {{ const m = {API};
      const conn = await m.api('POST', '/api/connections', {{ name: 'Шлюз', kind: 'srvllm', base_url: {GATEWAY_URL!r},
        token: {GW_TOKEN!r}, sections: ['chat', 'photo', 'video', 'transcribe', 'ocr', 'speech', 'dictation'] }});
      await m.api('POST', '/api/test/gateway/' + conn.id);
      await m.loadMe(); return true; }})()""")


def make_images(n):
    """n готовых картинок через API: промпт «кот i», размеры по кругу, seed 100+i."""
    return ("eval", "images", f"""(async () => {{
      const m = {API}; const sizes = ['portrait', 'square', 'landscape']; const out = [];
      for (let i = 0; i < {n}; i++) {{
        const job = await m.api('POST', '/api/images', {{ prompt: 'кот ' + i, size: sizes[i % 3], seed: 100 + i }});
        for (let t = 0; t < 200; t++) {{
          const item = await m.api('GET', '/api/images/' + job.id);
          if (item.state === 'done') {{ out.push(item.media_id); break; }}
          await new Promise(r => setTimeout(r, 30));
        }}
      }}
      return out; }})()""")


def photo_screen(login, cards=0):
    """Вход, подключение к шлюзу, `cards` картинок в истории, раздел «Фото» с загруженной лентой."""
    return [*signin(login), ("wait", READY), add_gateway(), *([make_images(cards)] if cards else []),
            *go("photo"), ("wait", FEED_READY)]


#: опрос задания идёт медленно (1 с в пути); window.polls — сколько опросов в пути сейчас и максимум
SLOW_POLLS = """(() => { window.polls = { now: 0, max: 0 }; const real = window.fetch;
  window.fetch = async (url, opts = {}) => {
    if ((opts.method || 'GET') !== 'GET' || !/^\\/api\\/images\\/[0-9a-f]+$/.test(String(url))) return real(url, opts);
    window.polls.now += 1; window.polls.max = Math.max(window.polls.max, window.polls.now);
    try { await new Promise(r => setTimeout(r, 1000)); return await real(url, opts); } finally { window.polls.now -= 1; }
  }; return true; })()"""


def media_of_size(mib, header):
    """Ответ /api/media/<id> подменён: header — 8 байт с Content-Length в `mib` МиБ (отказ до чтения),
    иначе — настоящие `mib` МиБ без заголовка, как chunked (размер виден только после чтения)."""
    body = (f"new Blob([new Uint8Array(8)], {{ type: 'image/png' }}), {{ headers: {{ 'Content-Type': 'image/png',"
            f" 'Content-Length': String({mib} * 1024 * 1024) }} }}" if header
            else "big, { headers: { 'Content-Type': 'image/png' } }")
    return ("eval", "big", f"""(() => {{ const real = window.fetch; const mb = new Uint8Array(1024 * 1024);
      const big = {'null' if header else f"new Blob(Array({mib}).fill(mb), {{ type: 'image/png' }})"};
      window.fetch = (url, opts) => /^\\/api\\/media\\/[0-9a-f]{{32}}$/.test(String(url))
        ? Promise.resolve(new Response({body})) : real(url, opts);
      return new Response(new Blob([mb])).headers.get('Content-Length'); }})()""")


#: правка кистью через API страницы по первой картинке ленты: mask_media_id готовой правки
BRUSH_EDIT = f"""(async () => {{ const m = {API}; const source = (await m.api('GET', '/api/images')).items[0];
  const canvas = document.createElement('canvas'); canvas.width = 64; canvas.height = 48;
  const ctx = canvas.getContext('2d'); ctx.fillStyle = 'black'; ctx.fillRect(0, 0, 64, 48);
  ctx.fillStyle = 'white'; ctx.fillRect(0, 0, 16, 16);
  const mask = await new Promise(r => canvas.toBlob(r, 'image/png'));
  const body = new FormData();
  for (const [k, v] of Object.entries({{ model: 'flux', size: 'original', prompt: 'patch', source_media_id: source.media_id }}))
    body.append(k, v);
  body.append('mask', mask, 'mask.png');
  const job = await m.api('POST', '/api/images', body);
  for (let t = 0; t < 200; t++) {{
    const item = await m.api('GET', '/api/images/' + job.id);
    if (item.state === 'done') return [source.media_id, item.mask_media_id];
    await new Promise(r => setTimeout(r, 30));
  }}
  return null; }})()"""


FEED_MODULE = """(async () => {
  const { createFeed } = await import('/static/js/feed.js');
  const box = document.createElement('div');
  box.style.cssText = 'position:fixed;inset:0;overflow:auto;z-index:99;background:#fff';
  document.body.append(box);
  const day = new Date(); day.setHours(0, 0, 0, 0);
  const today = day.getTime() / 1000;
  const all = [];
  for (let i = 0; i < 25; i++) all.push({ id: 'i' + i,
    created: i < 5 ? today + 100 - i : i < 10 ? today - 3600 - i : today - 5 * 86400 - i });
  const calls = [];
  const card = (item) => { const n = document.createElement('div'); n.className = 'card';
    n.style.height = '1000px'; n.textContent = item.id + (item.tag || ''); return n; };
  const feed = createFeed(box, { key: (item) => item.id, render: card, load: async (last) => {
    calls.push(last?.id ?? null);
    return all.filter(x => last === undefined || x.created < last.created).slice(0, 10); } });
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  for (let i = 0; i < 100 && box.dataset.feed !== 'end'; i++) { box.scrollTop = box.scrollHeight; await sleep(30); }
  const titles = () => [...box.querySelectorAll('.feed-day-title')].map(t => t.textContent);
  const out = { end: box.dataset.feed, titles: titles(), count: box.querySelectorAll('.card').length, calls: calls.slice() };
  feed.prepend({ id: 'new', created: today + 200 });
  feed.update({ id: 'i0', created: today + 100, tag: '*' });
  for (let i = 5; i < 10; i++) feed.remove('i' + i);
  out.after = { first: box.querySelector('.card').textContent, updated: [...box.querySelectorAll('.card')][1].textContent,
                titles: titles(), count: box.querySelectorAll('.card').length };
  await feed.reload();
  out.reloaded = { calls: calls.length, count: box.querySelectorAll('.card').length };
  box.remove();
  return out;
})()"""


def grid_cols(feed):
    return f"getComputedStyle(document.querySelector('{feed} .feed-grid')).gridTemplateColumns.split(' ').length"


# ---- выделение нескольких записей ленты (select.js) ---------------------------------

PHOTO_CARD = "#photo-feed .photo-card"


def nth(i, inner="", card=PHOTO_CARD):
    """i-я карточка ленты (все записи теста — «Сегодня», одна сетка дня) или элемент в ней."""
    return f"{card}:nth-child({i}){' ' + inner if inner else ''}"


def ids(feed="#photo-feed"):
    return f"[...document.querySelectorAll('{feed} .card[data-id]')].map(c => c.dataset.id)"


def picked(feed="#photo-feed"):
    return f"[...document.querySelectorAll('{feed} .card[data-selected=true]')].map(c => c.dataset.id)"


def selecting(root=".photo"):
    return f"document.querySelector('{root}').hasAttribute('data-selecting')"


def text_of(selector):
    return f"document.querySelector({selector!r}).textContent"


def long_press(selector):
    """Палец на карточке 650 мс без сдвига, затем отпустить; следом браузер шлёт click (хвост касания)."""
    return ("eval", "pressed", f"""(async () => {{ const e = document.querySelector({selector!r});
      e.scrollIntoView({{ block: 'center', behavior: 'instant' }});
      // Дождаться scroll: обработчик ленты отменяет удержание при прокрутке.
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      const b = e.getBoundingClientRect();
      const at = {{ bubbles: true, cancelable: true, pointerType: 'touch', isPrimary: true, pointerId: 7,
        clientX: b.left + b.width / 2, clientY: b.top + b.height / 2 }};
      e.dispatchEvent(new PointerEvent('pointerdown', at));
      await new Promise(r => setTimeout(r, 650));
      e.dispatchEvent(new PointerEvent('pointerup', at));
      e.click(); return true; }})()""")


def shift_click(selector):
    return ("eval", "shift", f"""(() => {{ document.querySelector({selector!r}).dispatchEvent(
      new MouseEvent('click', {{ bubbles: true, cancelable: true, shiftKey: true }})); return true; }})()""")


def deletes(mode):
    """DELETE /api/images/<id> страницы: второй — 503 «хранилище недоступно» (fail) или ждёт window.release() (hold)."""
    return ("eval", "deletes", f"""(() => {{ const real = window.fetch; let n = 0;
      window.fetch = (url, opts = {{}}) => {{
        if (opts.method === 'DELETE' && String(url).startsWith('/api/images/') && ++n === 2) {{
          if ('{mode}' === 'fail') return Promise.resolve(new Response(JSON.stringify(
            {{ detail: {{ code: 'storage', message: 'хранилище недоступно' }} }}),
            {{ status: 503, headers: {{ 'Content-Type': 'application/json' }} }}));
          return new Promise((done) => {{ window.release = () => done(real(url, opts)); }});
        }}
        return real(url, opts);
      }}; return true; }})()""")


SERVER_IMAGES = f"(async () => (await {API}.api('GET', '/api/images')).items.map(i => String(i.id)))()"


#: media id из тел POST /api/media/archives страницы
ARCHIVED = """(() => { const real = window.fetch; window.archived = [];
  window.fetch = (url, opts = {}) => {
    if (opts.method === 'POST' && String(url) === '/api/media/archives') window.archived.push(JSON.parse(opts.body).media_ids);
    return real(url, opts);
  }; return true; })()"""


#: опрос перевода всегда 500; window.fails — число отказов, window.fast() — пауза опроса (POLL_MS) 5 мс
TRANSLATION_DOWN = """(() => { const real = window.fetch; const wait = window.setTimeout.bind(window);
  window.fails = 0;
  window.fast = () => { window.setTimeout = (f, ms, ...a) => wait(f, ms === 1500 ? 5 : ms, ...a); return true; };
  window.fetch = (url, opts = {}) => (opts.method || 'GET') === 'GET' && String(url).startsWith('/api/images/translations/')
    ? (window.fails += 1, Promise.resolve(new Response('{}', { status: 500, headers: { 'content-type': 'application/json' } })))
    : real(url, opts);
  return true; })()"""


# ---- видео ---------------------------------------------------------------------

# ---- фото: серии, пресеты, сравнение, варианты (спека 2026-10-21-studio-photo-presets-compare-series) ----

#: элемент целиком в окне по ширине (или скрыт)
FITS = """(sel) => [...document.querySelectorAll(sel)].every(e => { const b = e.getBoundingClientRect();
  return b.width === 0 || (b.left >= 0 && b.right <= innerWidth); })"""


def slow_first(live, prompt, seconds=2.0):
    """Первая генерация с промптом `prompt` идёт `seconds`: страница успевает увидеть строки «в очереди»."""
    seen = []

    async def slow(request):
        body = request.content
        if prompt.encode() in body and not seen:
            seen.append(1)
            await asyncio.sleep(seconds)
        return await live.gw.builtin(request)

    return slow


#: генерация «кот» (seed 5) и правка FLUX «ярче» из неё через API страницы
MAKE_CHAIN = f"""(async () => {{ const m = {API};
  const wait = async (id) => {{ for (let t = 0; t < 200; t++) {{ const i = await m.api('GET', '/api/images/' + id);
    if (i.state === 'done') return i; await new Promise(r => setTimeout(r, 30)); }} }};
  const gen = await wait((await m.api('POST', '/api/images', {{ prompt: 'кот', size: 'square', seed: 5 }})).id);
  const edit = await wait((await m.api('POST', '/api/images', {{ prompt: 'ярче', size: 'original', model: 'flux',
    source_media_id: gen.media_id }})).id);
  return [gen.media_id, edit.media_id]; }})()"""
COMPARE_SIDES = ("[...document.querySelectorAll('#compare .compare-img')].map(i => i.getAttribute('src'))"
                 ".concat([...document.querySelectorAll('#compare .compare-label')].map(l => l.textContent))")
#: перетаскивание по рамке сравнения мышью: нажать на 80 %, вести до 60 %, отпустить
DRAG = """(() => { const f = document.querySelector('#compare .compare-frame'); const b = f.getBoundingClientRect();
  const at = (x) => ({ bubbles: true, cancelable: true, pointerType: 'mouse', isPrimary: true, pointerId: 1,
    clientX: b.left + b.width * x, clientY: b.top + b.height / 2 });
  f.dispatchEvent(new PointerEvent('pointerdown', at(0.8))); f.dispatchEvent(new PointerEvent('pointermove', at(0.6)));
  f.dispatchEvent(new PointerEvent('pointerup', at(0.6)));
  return [Number(document.querySelector('#compare-range').value),
    document.querySelector('#compare .compare-line').style.left]; })()"""


CLIP = "#video-feed .video-card"
VIDEO_FEED_READY = ("document.querySelector('#video-feed')?.dataset.feed"
                    " && document.querySelector('#video-feed').dataset.feed !== 'loading'")


def clips(state, n):
    return f"document.querySelectorAll('{CLIP}[data-state={state}]').length === {n}"


def video_screen(login):
    """Вход, подключение к шлюзу, раздел «Видео» с загруженной лентой."""
    return [*signin(login), ("wait", READY), add_gateway(), *go("video"), ("wait", VIDEO_FEED_READY)]


@pytest.fixture
def ready_clips(live):
    """Ролики шлюза в тесте готовы с первого опроса; прежнее поведение шлюза — после теста."""
    gw = live.gw
    saved = gw.video_status, dict(gw.video_extra), dict(gw.on)
    gw.video_status = "completed"
    yield gw
    gw.video_status, gw.video_extra = saved[0], saved[1]
    gw.on.clear()
    gw.on.update(saved[2])


def make_clips(n):
    """n готовых роликов из одного фото (шлюз теста готов с первого опроса)."""
    steps = [put_file("#video-file", png_of(48, 64, "olive")),
             ("wait", "document.querySelector('#video-source img')?.naturalWidth === 48")]
    for i in range(1, n + 1):
        steps += [("click", "#video-go"), ("wait", clips("done", i))]
    return steps


#: микрофон браузера без железа: запись — Blob 1 КиБ audio/webm, разрешение дано
FAKE_MIC = """(() => {
  navigator.mediaDevices.getUserMedia = async () => ({ getTracks: () => [{ stop() {} }] });
  window.MediaRecorder = class {
    static isTypeSupported(t) { return t === 'audio/webm'; }
    constructor(stream, opts) { this.mimeType = (opts && opts.mimeType) || 'audio/webm'; this.state = 'inactive'; this.l = {}; }
    addEventListener(n, f) { this.l[n] = f; }
    start() { this.state = 'recording'; }
    stop() { this.state = 'inactive'; this.l.dataavailable({ data: new Blob([new Uint8Array(1024)], { type: 'audio/webm' }) });
             this.l.stop(); }
  };
  return true; })()"""


#: FAKE_MIC со счётчиками: window.mics — вызовы getUserMedia, window.stopped — отпущенные дорожки;
#: разрешение приходит через 300 мс, как после окна «Разрешить» браузера
COUNTED_MIC = FAKE_MIC.replace(
    "navigator.mediaDevices.getUserMedia = async () => ({ getTracks: () => [{ stop() {} }] });",
    """window.mics = 0; window.stopped = 0;
  navigator.mediaDevices.getUserMedia = async () => { window.mics += 1; await new Promise(r => setTimeout(r, 300));
    return { getTracks: () => [{ stop() { window.stopped += 1; } }] }; };""")
assert COUNTED_MIC != FAKE_MIC


#: распознавание «висит», пока его не оборвут: window.aborted — обрыв дошёл до запроса
HELD_DICTATION = """(() => { window.aborted = false; const real = window.fetch;
  window.fetch = (url, opts = {}) => String(url) !== '/api/dictation' ? real(url, opts) : new Promise((_, reject) => {
    opts.signal.addEventListener('abort', () => { window.aborted = true; reject(new DOMException('aborted', 'AbortError')); });
  }); return true; })()"""


# ---- поле со значками и строка под полем (спека 2026-10-27-studio-ui-tidy, 4.4–4.5) ----

def field_state(field):
    """[микрофон в рамке поля, «очистить» в рамке, «очистить» скрыт, середина поля — само поле, EN скрыт или null]."""
    return f"""(() => {{ const f = document.querySelector({field!r}); const box = f.closest('.field-box');
      const b = box.getBoundingClientRect(); const r = f.getBoundingClientRect();
      const inside = (e) => {{ if (!e || e.hidden) return !!e; const x = e.getBoundingClientRect();
        return x.left >= b.left && x.right <= b.right && x.top >= b.top && x.bottom <= b.bottom; }};
      const clear = box.querySelector('.field-tools .field-clear');
      const en = f.id === 'photo-prompt' ? document.querySelector('#photo-translate') : box.querySelector('#photo-translate');
      return [inside(box.querySelector('.field-tools .mic')), inside(clear), clear.hidden,
        document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === f, en ? en.hidden : null]; }})()"""


def field_steps(name, field, scope):
    """Пустое поле, набранный текст, «очистить»: значения `<name>-empty`, `<name>-typed`, `<name>-cleared`."""
    return [("eval", f"{name}-empty", field_state(field)), ("type", field, "кот"),
            ("eval", f"{name}-typed", field_state(field)), ("click", f"{scope} .field-clear"),
            ("eval", f"{name}-cleared", f"(() => {{ const f = document.querySelector({field!r});"
                                        " return [f.value, document.activeElement === f,"
                                        " f.closest('.field-box').querySelector('.field-clear').hidden]; })()")]


#: [разница центров кнопки и последней строки, выступ параметров вправо за кнопку, высота кнопки]
BAR = """((go) => { const g = document.querySelector(go); const bar = g.closest('.composer-bar');
  const opts = [...bar.querySelector('.composer-opts').querySelectorAll(':scope > *, :scope > .chip-wrap > .chip')]
    .filter(e => !e.classList.contains('chip-wrap') && e.getBoundingClientRect().width > 0);
  const mid = (e) => { const b = e.getBoundingClientRect(); return b.top + b.height / 2; };
  const last = opts.reduce((a, e) => (mid(e) > mid(a) ? e : a));
  const gb = g.getBoundingClientRect();
  const overlap = Math.max(...opts.map(e => e.getBoundingClientRect().right)) - gb.left;
  return [Math.round(Math.abs(mid(g) - mid(last))), overlap, g.offsetHeight]; })"""


def box_geo(field):
    """[высота рамки поля, видимых значков, все они в рамке, середина поля — само поле, высота поля]."""
    return f"""(() => {{ const f = document.querySelector({field!r}); const box = f.closest('.field-box');
      const b = box.getBoundingClientRect(); const r = f.getBoundingClientRect();
      const tools = [...box.querySelectorAll('.field-tools > *')].filter(e => !e.hidden);
      return [Math.round(b.height), tools.length, tools.every(e => {{ const x = e.getBoundingClientRect();
        return x.left >= b.left - 0.5 && x.right <= b.right + 0.5 && x.top >= b.top - 0.5 && x.bottom <= b.bottom + 0.5; }}),
        document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === f, Math.round(r.height)]; }})()"""


def hint_fits(field):
    """[высота подсказки пустого поля, высота поля]: подсказка — значением в обход перехвата field.js
    (значки не появляются, ширина та же), высота — scrollHeight; поле затем снова пустое."""
    return f"""(() => {{ const f = document.querySelector({field!r});
      const set = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
      set.call(f, f.placeholder); const out = [f.scrollHeight, f.clientHeight]; set.call(f, ''); return out; }})()"""


def geo_steps(name, field, scope):
    """Рамка поля пустого, с одной буквой и после «очистить»: `<name>-empty`, `<name>-typed`, `<name>-cleared`;
    подсказка пустого — `<name>-hint` (hint_fits)."""
    return [("eval", f"{name}-empty", box_geo(field)), ("eval", f"{name}-hint", hint_fits(field)), ("type", field, "к"),
            ("eval", f"{name}-typed", box_geo(field)), ("click", f"{scope} .field-clear"),
            ("eval", f"{name}-cleared", box_geo(field))]


# ---- расшифровка ----------------------------------------------------------------

def wav_of(seconds=1.0, rate=16000) -> bytes:
    import wave
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return out.getvalue()


def put_audio(selector, data, name="Звонок.wav", mime="audio/wav"):
    """Запись в поле файла, как из окна выбора, и событие change."""
    b64 = base64.b64encode(data).decode()
    return ("eval", "file", f"""(() => {{ const bytes = Uint8Array.from(atob('{b64}'), c => c.charCodeAt(0));
      const dt = new DataTransfer(); dt.items.add(new File([bytes], '{name}', {{ type: '{mime}' }}));
      const input = document.querySelector('{selector}'); input.files = dt.files;
      input.dispatchEvent(new Event('change', {{ bubbles: true }})); return input.files.length; }})()""")


#: «Копировать» пишет `writeText` или — с разметкой (формулы «Сканов») — `write` с `ClipboardItem`: ловим оба, текст —
#: `text/plain`
COPY_SPY = ("(() => { window.copied = null; navigator.clipboard.writeText = async (t) => { window.copied = t; };"
            " navigator.clipboard.write = async (items) => {"
            " window.copied = await (await items[0].getType('text/plain')).text(); }; return true; })()")


TR_TEXTS = "[...document.querySelectorAll('.tr-view .tr-text')].map(e => e.textContent)"
TR_TXT = f"""(async () => {{ const id = document.querySelector('.tr-item').dataset.id;
  return (await fetch('/api/transcripts/' + id + '/export?format=txt')).text(); }})()"""


def transcribed(login, seconds=6.0):
    """Вход, шлюз, загруженная и расшифрованная запись «Звонок.wav» (две реплики шлюза: 0 и 3 с)."""
    return [*signin(login), ("wait", READY), add_gateway(),
            *go("transcribe"), ("wait", "document.querySelector('#transcribe-add input')"),
            put_audio("#transcribe-add input", wav_of(seconds)),
            ("wait", "document.querySelectorAll('.tr-view .tr-turn').length === 2")]


#: загрузка записи «висит» на 37%: send() не уходит в сеть, а шлёт событие хода; window.held — этот XHR
HELD_UPLOAD = """(() => { const open = XMLHttpRequest.prototype.open, send = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url, ...rest) { this.target = url; return open.call(this, method, url, ...rest); };
  XMLHttpRequest.prototype.send = function (body) {
    if (this.target !== '/api/transcripts') return send.call(this, body);
    window.held = this;
    this.upload.dispatchEvent(new ProgressEvent('progress', { lengthComputable: true, loaded: 37, total: 100 }));
  }; return true; })()"""
SENDING = """(() => { const p = document.querySelector('#transcribe-progress'), c = document.querySelector('#transcribe-cancel');
  return [p.offsetWidth > 0 ? p.textContent : null, c.offsetWidth > 0, document.querySelector('#transcribe-upload').disabled]; })()"""


#: PATCH расшифровки идёт 1.5 с; window.patched — его ответ пришёл (и страница успела его применить)
SLOW_PATCH = """(() => { window.patched = false; const real = window.fetch;
  window.fetch = async (url, opts = {}) => {
    if (opts.method !== 'PATCH' || !String(url).includes('/api/transcripts/')) return real(url, opts);
    await new Promise(r => setTimeout(r, 1500));
    try { return await real(url, opts); } finally { setTimeout(() => { window.patched = true; }, 500); }
  }; return true; })()"""
TR_SHOWN = "[document.querySelector('.recognition-title').textContent, document.querySelector('.tr-item[aria-current=true]')?.dataset.id]"
TR_EXITS = "['#tr-copy', '#tr-download', '#tr-chat'].map(s => !!document.querySelector(s))"


#: первый список расшифровок идёт 2 с; window.slow — он пришёл (и страница успела бы выбрать запись)
SLOW_FIRST_LIST = """(() => { window.slow = false; let first = true; const real = window.fetch;
  window.fetch = async (url, opts = {}) => {
    if (!first || !/^\\/api\\/transcripts\\?/.test(String(url))) return real(url, opts);
    first = false;
    await new Promise(r => setTimeout(r, 2000));
    try { return await real(url, opts); } finally { setTimeout(() => { window.slow = true; }, 1000); }
  }; return true; })()"""


TURNS_SO_FAR = "performance.getEntriesByType('resource').filter(e => e.name.includes('/turns')).length"
CHAT_CHIP = "document.querySelector('#composer .att-chip .att-open')"


ASSISTANTS = "document.querySelectorAll('#messages .msg.assistant').length"
NOT_ASKED = "!document.querySelector('#external-dialog')"
UNMARK_LOCAL = f"""(async () => {{ const m = {API}; const s = await m.api('GET', '/api/sections');
  const link = s.sections.find(x => x.id === 'chat').links[0];
  await m.api('PUT', '/api/sections/chat/links/' + link.connection.id, {{ models: ['gemma4-abl'] }});
  return true; }})()"""


# ---- распознавание ---------------------------------------------------------------

#: ответ HunyuanOCR: заголовок, HTML-таблица (должна стать таблицей) и то, что не должно сработать
OCR_MARKDOWN = ("# Отчёт\n\n<table><tr><td>Офис</td><td>38,5</td></tr></table>\n\n"
                "<script>window.pwned = 1</script>\n\n<a href=\"javascript:window.pwned = 2\">ссылка</a>")
OCR_PAGE = "document.querySelector('#ocr-page')?.textContent"


def put_files(selector, files, mime="image/png"):
    """Несколько файлов в поле одним выбором, как из окна выбора, и событие change."""
    parts = ", ".join(f"['{base64.b64encode(data).decode()}', '{name}']" for name, data in files)
    return ("eval", "files", f"""(() => {{ const dt = new DataTransfer();
      for (const [b64, name] of [{parts}]) dt.items.add(new File([Uint8Array.from(atob(b64), c => c.charCodeAt(0))],
        name, {{ type: '{mime}' }}));
      const input = document.querySelector('{selector}'); input.files = dt.files;
      input.dispatchEvent(new Event('change', {{ bubbles: true }})); return input.files.length; }})()""")


def recognized(login, files):
    """Вход, шлюз, «Распознавание», фото страниц одним выбором — документ готов."""
    return [*signin(login), ("wait", READY), add_gateway(),
            *go("ocr"), ("wait", "document.querySelector('#ocr-add input')"),
            put_files("#ocr-add input", files),
            # Список обновляется раньше открытого документа. У заглушки ожидающей страницы тоже есть .ocr-text.
            ("wait", "document.querySelector('.ocr-item[data-state=done]') && document.querySelector('.ocr-text')"
                     " && !document.querySelector('#ocr-cancel')")]


@pytest.fixture
def ocr_reply(live):
    before = live.gw.ocr_reply
    live.gw.ocr_reply = {"choices": [{"message": {"content": OCR_MARKDOWN}, "finish_reason": "stop"}]}
    try:
        yield
    finally:
        live.gw.ocr_reply = before


SCAN_BADGE = f"{LAST_ANSWER}?.querySelector('.web-badge.busy')?.textContent"


def scan_file(name="скан.pdf"):
    """PDF из двух страниц-сканов (без текстового слоя) — выражение JS со списком File для `attach`."""
    from scans import scan_pdf
    data = base64.b64encode(scan_pdf("ink", "ink")).decode()
    return f"[new File([Uint8Array.from(atob({data!r}), c => c.charCodeAt(0))], {name!r}, {{ type: 'application/pdf' }})]"


# ---- озвучка --------------------------------------------------------------------

def add_voice(seconds=6.0):
    b64 = base64.b64encode(wav_of(seconds)).decode()
    return ("eval", "voice", f"""(async () => {{ const m = {API};
      const bytes = Uint8Array.from(atob('{b64}'), c => c.charCodeAt(0));
      const body = new FormData(); body.append('name', 'Мой голос'); body.append('text', 'текст образца');
      body.append('audio', new File([bytes], 'sample.wav', {{ type: 'audio/wav' }}));
      return (await m.api('POST', '/api/voices', body)).id; }})()""")


# ---- списки расшифровки и озвучки: страницы и выбор --------------------------------


#: раздел → (приставка id кнопок, таблица, строка: id, user_id, имя или текст, состояние, created)
LISTS = {
    "transcribe": ("tr", "transcripts", "INSERT INTO transcripts(id, user_id, model, name, source_media_id, state,"
                                        " detail, created) VALUES (?, ?, 'whisperx', ?, 'm', ?, 'ошибка', ?)"),
    "speech": ("sp", "speeches", "INSERT INTO speeches(id, user_id, model, voice, text, state, detail, created)"
                                 " VALUES (?, ?, 'qwen3-tts', 'v', ?, ?, 'ошибка', ?)"),
}


def seed_list(live, section, uid, n, running_newest=False) -> list:
    """n записей раздела ошибкой (без файлов), новые — с большим номером; у шести старейших одно
    время — на краю первой страницы (60) при n = 62. Новейшая идущая — список опрашивается."""
    import db
    sql, base, ids = LISTS[section][2], time.time() - 3600, []
    conn = db.connect(live.db_path)
    try:
        for i in range(n):
            row_id = f"{uid:08x}{i:024x}"
            state = "working" if running_newest and i == n - 1 else "error"
            conn.execute(sql, (row_id, uid, f"Запись {i}", state, base + max(i, 5)))
            ids.append(row_id)
    finally:
        conn.close()
    return ids


#: страница после курсора идёт 3.5 с (опрос первой страницы — раз в 3 с — успевает пройти)
SLOW_PAGE = """(() => { window.lists = { first: 0, paged: 0 }; const real = window.fetch;
  window.fetch = async (url, opts = {}) => {
    const u = String(url);
    if (/^\\/api\\/(transcripts|speeches(?:\\/chats)?)\\?/.test(u)) {
      if (!u.includes('before_id=')) window.lists.first += 1;
      else { await new Promise(r => setTimeout(r, 3500)); window.lists.paged += 1; }
    }
    return real(url, opts); }; return true; })()"""
ITEMS = "[...document.querySelectorAll('.tr-list .tr-item, .speech-feed .sp-item')]"


#: чтение записи `id` идёт 1.5 с; window.late — сколько таких ответов уже пришло
SLOW_READ = """((id) => { window.late = 0; const real = window.fetch;
  window.fetch = async (url, opts = {}) => {
    if ((opts.method || 'GET') !== 'GET' || !String(url).endsWith('/' + id)) return real(url, opts);
    await new Promise(r => setTimeout(r, 1500));
    try { return await real(url, opts); } finally { setTimeout(() => { window.late += 1; }, 300); }
  }; return true; })"""


# ---- история без модели раздела ------------------------------------------------------

def made_history_then_no_connection():
    """Через API: диалог, картинка, ролик из неё, расшифровка, озвучка; затем подключение удалено —
    ни у одного раздела нет модели. window.made — id диалога и готовность разделов."""
    b64, sample64 = base64.b64encode(wav_of(1.0)).decode(), base64.b64encode(wav_of(6.0)).decode()
    return ("eval", "made", f"""(async () => {{ const m = {API};
      const sleep = (ms) => new Promise(r => setTimeout(r, ms));
      const until = async (path, done) => {{ for (let i = 0; i < 400; i++) {{
        const x = await m.api('GET', path); if (done(x)) return x; await sleep(50); }} throw new Error(path); }};
      const conn = (await m.api('GET', '/api/connections')).items[0].id;
      const chat = await m.api('POST', '/api/chats', {{}});
      await (await m.api('POST', '/api/chats/' + chat.id + '/turns', {{ text: 'привет' }})).text();
      const image = await until('/api/images/' + (await m.api('POST', '/api/images', {{ prompt: 'кот', size: 'square' }})).id,
        x => x.state === 'done');
      const form = new FormData(); form.append('source_media_id', image.media_id); form.append('seconds', '1');
      form.append('quality', 'fast'); form.append('smooth', 'false'); form.append('prompt', 'кот моргает');
      await until('/api/videos/' + (await m.api('POST', '/api/videos', form)).id, x => x.state === 'done');
      const bytes = Uint8Array.from(atob('{b64}'), c => c.charCodeAt(0));
      const sent = await fetch('/api/transcripts', {{ method: 'POST', body: bytes, headers: {{ 'content-type': 'audio/wav',
        'x-studio-name': encodeURIComponent('Звонок.wav'), 'x-studio-csrf': m.me.csrf }} }});
      await until('/api/transcripts/' + (await sent.json()).id, x => x.state === 'done');
      const sample = new FormData(); sample.append('name', 'Мой голос'); sample.append('text', 'текст образца');
      sample.append('audio', new File([Uint8Array.from(atob('{sample64}'), c => c.charCodeAt(0))], 'sample.wav',
        {{ type: 'audio/wav' }}));
      const voice = (await m.api('POST', '/api/voices', sample)).id;
      await until('/api/speeches/' + (await m.api('POST', '/api/speeches', {{ text: 'Привет.', voice }})).id,
        x => x.state === 'done');
      await m.api('DELETE', '/api/connections/' + conn);
      await m.loadMe();
      window.made = {{ chat: chat.id, caps: m.me.capabilities }};
      return window.made; }})()""")


# ---- блокировка на телефоне (спека 2026-10-21-studio-screen-lock) -----------------

PHONE = {"width": 390, "mobile": True, "touch": True, "authenticator": True}
KEY_NAMES = ("iPhone", "iPad", "Android", "Устройство")


def server_lock_is(value):
    """Ждать, пока сервер не скажет, что блокировка учётки включена (True) или выключена (False)."""
    return ("wait", f"fetch('/api/me').then(r => r.json()).then(m => m.screen_lock === {str(value).lower()})")


def lock_settings(login):
    return [*signin(login), ("wait", READY), *go("settings/security"), ("wait", "document.querySelector('#lock-enabled')")]


def server_pin_is(value):
    """Ждать, пока сервер не скажет, что PIN учётки задан (True) или нет (False)."""
    return ("wait", f"fetch('/api/me').then(r => r.json()).then(m => m.pin === {str(value).lower()})")


PIN_BLOCK = """['#pin-state', '#pin-set', '#pin-remove', '#pin-form'].map(s => document.querySelector(s))
  .map(e => e.id === 'pin-remove' || e.id === 'pin-form' ? e.hidden : e.textContent)"""
PIN_FIELDS = "['#pin-password', '#pin-new', '#pin-repeat'].map(s => document.querySelector(s).value)"


LOCK_OPEN = "!!document.querySelector('#lock')?.open"
CURTAIN_OPEN = "!!document.querySelector('#curtain')?.open"
ME_STATUS = "fetch('/api/me').then(r => r.status)"
PASSKEY_READY = "document.querySelector('#lock-open').dataset.ready === '1'"


def visibility_js(state):
    """Выражение: студия ушла с экрана (hidden) или вернулась (visible) — подмена document и событие."""
    return f"""(() => {{
      Object.defineProperty(document, 'visibilityState', {{ configurable: true, get: () => '{state}' }});
      Object.defineProperty(document, 'hidden', {{ configurable: true, get: () => {str(state == 'hidden').lower()} }});
      document.dispatchEvent(new Event('visibilitychange')); return true; }})()"""


def visibility(state):
    return ("eval", state, visibility_js(state))


def hide():
    return visibility("hidden")


def show():
    return visibility("visible")


def later(ms):
    """Часы страницы вперёд на ms (Date.now со сдвигом): минуту не ждать."""
    return ("eval", "later", f"""(() => {{
      if (!window.realNow) {{ window.realNow = Date.now.bind(Date); window.shift = 0; }}
      window.shift += {ms}; Date.now = () => window.realNow() + window.shift; return window.shift; }})()""")


def settled(expression, ms=300):
    """Значение выражения спустя ms: окно, которое закрылось бы, успевает закрыться."""
    return f"new Promise(r => setTimeout(() => r({expression}), {ms}))"


def phone_with_key(login):
    """Задача 4 до конца: блокировка включена, ключ этого устройства добавлен."""
    return [*lock_settings(login), ("click", "#lock-enabled"), server_lock_is(True),
            ("type", "#passkey-password", "password-123"), ("click", "#passkey-next"),
            ("wait", "document.querySelector('#passkey-add') && !document.querySelector('#passkey-add').hidden"),
            ("click", "#passkey-add"), ("wait", "document.querySelectorAll('#passkeys .passkey').length === 1")]


def locked_phone(login):
    """Ключ, уход с экрана дольше минуты, возвращение: экран блокировки, сервер отказывает."""
    return [*phone_with_key(login), hide(), ("wait", CURTAIN_OPEN), later(61000), show(),
            ("wait", LOCK_OPEN), ("wait", f"{ME_STATUS}.then(s => s === 423)")]


def other_tab(kind):
    """Сообщение «другой вкладки» той же сессии: свой BroadcastChannel страницы его не получает, второй — получает."""
    return ("eval", f"tab-{kind}", f"(() => {{ const c = new BroadcastChannel('studio-lock');"
                                   f" c.postMessage({{ t: '{kind}', at: Date.now() }}); c.close(); return true; }})()")


#: счётчик вызовов passkey (window.challenges); slow — ответ сервера на 600 мс позже
COUNT_CHALLENGES = """((slow) => { window.challenges = 0; const real = window.fetch;
  window.fetch = (u, o) => { if (u !== '/api/lock/challenge') return real(u, o); window.challenges += 1;
    return slow ? new Promise(r => setTimeout(r, 600)).then(() => real(u, o)) : real(u, o); };
  return true; })"""
OPEN_BUTTON = "(b => [b.disabled, b.textContent, b.dataset.ready === undefined])(document.querySelector('#lock-open'))"


VISIBILITY = "['#view', '#rail'].map(s => getComputedStyle(document.querySelector(s)).visibility)"


#: GET /api/lock падает «нет связи» столько раз, сколько записано в sessionStorage.failLock (с самого старта страницы)
FAIL_LOCK_STATE = """(() => { const real = window.fetch;
  window.fetch = function (input, init) {
    const left = Number(sessionStorage.getItem('failLock') || 0);
    if (left > 0 && String(input).split('?')[0] === '/api/lock' && init && init.method === 'GET') {
      sessionStorage.setItem('failLock', String(left - 1));
      return Promise.reject(new TypeError('Failed to fetch'));
    }
    return real.call(this, input, init);
  }; })();"""


#: GET путей из sessionStorage.fail ({путь: сколько раз}) падают «нет связи» с самого старта страницы;
#: коды ответов на отметки POST /api/lock/alive — в window.marks
FAIL_GETS = """(() => { const real = window.fetch; window.marks = [];
  window.fetch = async function (input, init) {
    const fail = JSON.parse(sessionStorage.getItem('fail') || '{}');
    const path = String(input).split('?')[0];
    if (fail[path] > 0 && (!init || !init.method || init.method === 'GET')) {
      fail[path] -= 1;
      sessionStorage.setItem('fail', JSON.stringify(fail));
      throw new TypeError('Failed to fetch');
    }
    const response = await real.call(this, input, init);
    if (input === '/api/lock/alive') window.marks.push(response.status);
    return response;
  }; })();"""


def cold_start_offline(login):
    """Вход, после которого первые GET /api/lock и /api/me студии падают без связи: «Студия не открылась»."""
    return [("idle",), ("eval", "cut", "sessionStorage.setItem('fail', JSON.stringify({'/api/lock': 1, '/api/me': 1}))"),
            *signin(login)[1:], ("wait", "document.querySelector('#start-retry')"),
            ("eval", "note", "document.querySelector('#view').textContent")]


# ---- PIN на экране блокировки (спека 2026-10-28-studio-lock-pin) ---------------------

PIN_SHOWN = "!document.querySelector('#lock-pin').hidden"
DOTS = "document.querySelector('#lock-pin-dots').children.length"
LOCK_NOTE = "document.querySelector('#lock-status').textContent"
PIN_OK_OFF = "document.querySelector('#lock-pin-ok').disabled"
EXHAUSTED = "PIN не принимается после 10 ошибок — откройте паролем учётки"
#: что видно на экране блокировки: панель, форма пароля, «Открыть» (passkey), «Открыть паролем»
LOCK_PARTS = "['#lock-pin', '#lock-password-form', '#lock-open', '#lock-use-password'].map(s => !document.querySelector(s).hidden)"
USE_PIN_SHOWN = "!document.querySelector('#lock-use-pin').hidden"


def phone_with_pin(login, pin="2580"):
    """Блокировка включена, PIN задан блоком настроек, ключей нет."""
    return [*lock_settings(login), ("click", "#lock-enabled"), server_lock_is(True),
            ("click", "#pin-set"), ("type", "#pin-password", "password-123"), ("type", "#pin-new", pin),
            ("type", "#pin-repeat", pin), ("click", "#pin-save"), server_pin_is(True)]


def pin_locked():
    """Уход с экрана дольше минуты и возвращение: экран блокировки с панелью, сервер отказывает."""
    return [hide(), ("wait", CURTAIN_OPEN), later(61000), show(), ("wait", LOCK_OPEN),
            ("wait", f"{ME_STATUS}.then(s => s === 423)"), ("wait", PIN_SHOWN)]


def tap(digits):
    return [("click", f'[data-digit="{d}"]') for d in digits]


def wrong(note):
    """«0000», «OK» — ждать подписи."""
    return [*tap("0000"), ("click", "#lock-pin-ok"), ("wait", f"{LOCK_NOTE} === {note!r}")]


#: POST /api/lock/pin считаются (window.pins) и отвечают на 400 мс позже
COUNT_PINS = """(() => { window.pins = 0; const real = window.fetch;
  window.fetch = function (input, init) {
    if (input !== '/api/lock/pin') return real.call(this, input, init);
    window.pins += 1;
    return new Promise(r => setTimeout(r, 400)).then(() => real.call(this, input, init)); }; })();"""


def remove_pin_after_a_wrong_one(live, login):
    """«Убрать PIN» на другом устройстве: как только учётка потратила попытку PIN, сервер убирает PIN
    (своё DELETE /api/me/pin запертая страница не сделает — 423). Поток; вернуть — join."""
    import db

    def run():
        conn = db.connect(live.db_path)
        try:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if conn.execute("SELECT pin_fails FROM users WHERE login = ?", (login,)).fetchone()[0] >= 1:
                    conn.execute("UPDATE users SET pin_hash = NULL WHERE login = ?", (login,))
                    return
                time.sleep(0.05)
        finally:
            conn.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


# ---- «В работе» и уведомления (спека 2026-10-21-studio-jobs-panel) ----------------------------

JOBS_POLLED = "document.querySelector('#jobs').dataset.polled === '1'"
JOBS_PLACED = """(() => { const j = document.querySelector('#jobs').getBoundingClientRect();
  const apart = (s) => { const b = document.querySelector(s).getBoundingClientRect();
    return j.right <= b.left || b.right <= j.left || j.bottom <= b.top || b.bottom <= j.top; };
  return j.left >= 0 && j.top >= 0 && j.right <= innerWidth && j.bottom <= innerHeight
    && apart('#avatar'); })()"""
JOBS_SHEET_INSIDE = """(() => { const b = document.querySelector('#jobs-panel').getBoundingClientRect();
  return b.left >= 0 && b.top >= 0 && b.right <= innerWidth + 0.5 && b.bottom <= innerHeight + 0.5; })()"""
JOBS_ROWS = """[...document.querySelectorAll('{list} .jobs-row')].map((r) => [r.dataset.section,
  r.querySelector('.jobs-title').textContent, r.classList.contains('new'), r.dataset.state])"""


def reload_page(name="reload"):
    """Перезагрузка; ждать новую страницу (у старой метка window.before ещё стоит)."""
    return [("eval", name, "window.before = 1; location.reload()"), ("wait", f"!window.before && {READY}")]


#: уведомления без настоящего разрешения: Notification.permission и requestPermission — из
#: sessionStorage.perm (по умолчанию granted), showNotification регистрации пишет в window.shown
NOTIFY_INIT = """(() => {
  window.shown = [];
  if (!window.Notification) window.Notification = function () { throw new TypeError('Illegal constructor'); };
  Object.defineProperty(Notification, 'permission', { configurable: true,
    get: () => sessionStorage.getItem('perm') || 'granted' });
  Notification.requestPermission = async () => sessionStorage.getItem('perm') || 'granted';
  if (window.ServiceWorkerRegistration) ServiceWorkerRegistration.prototype.showNotification = function (title, options) {
    window.shown.push({ title, options: JSON.parse(JSON.stringify(options)) }); return Promise.resolve(); };
})();"""


def picture_job(name):
    """Картинка через API страницы и опрос «В работе» сразу; id — под именем `name`."""
    return ("eval", name, f"""(async () => {{ const m = {API};
      const job = await m.api('POST', '/api/images', {{ prompt: 'секретный кот', size: 'square' }});
      (await import('/static/js/jobs.js')).kick(); return job.id; }})()""")


def notify_settings(login):
    return [*signin(login), ("wait", READY), add_gateway(), *go("settings/notifications"),
            ("wait", "document.querySelector('#notify-enabled')")]


#: ответы GET /api/jobs — из window.jobsOut (пока он задан); window.job(раздел, id, состояние, finished, доп.)
JOBS_STUB = """(() => { window.jobsOut = null; const real = window.fetch;
  window.job = (section, id, state, finished, extra = {}) => ({ section, id, state, title: 'Запись ' + id,
    detail: 'шаг ' + id, started: Date.now() / 1000 - 60, finished, href: section + '?id=' + id, ...extra });
  window.fetch = (u, o) => !(window.jobsOut && String(u).startsWith('/api/jobs')) ? real(u, o)
    : Promise.resolve(new Response(JSON.stringify({ now: Date.now() / 1000, ...window.jobsOut }),
      { status: 200, headers: { 'content-type': 'application/json' } }));
  return true; })()"""
KICK = "(await import('/static/js/jobs.js')).kick()"


# ---- поиск по истории ---------------------------------------------------------------

SEARCH_ROWS = """[...document.querySelectorAll('#search-results .search-row')].map((r) => [r.dataset.section,
  r.querySelector('.search-title').textContent, [...r.querySelectorAll('mark')].map((m) => m.textContent)])"""
SEARCH_PLACED = JOBS_PLACED.replace("'#jobs'", "'#search-open'").replace(
    "apart('#avatar')", "apart('#avatar') && apart('#jobs')")


def search_ready(rows):
    return (f"document.querySelector('#search-results')?.dataset.state === 'ready'"
            f" && document.querySelectorAll('#search-results .search-row').length === {rows}")


def long_chat(live, uid, pairs=24, found_at=14):
    """Диалог из `pairs` пар; ответы до искомого — длинный Markdown (> 8000 знаков: Worker и дорисовка кадрами).
    Вопрос `found_at` несёт документ «снаряжение.txt» со словом «спальник». Итог — (id диалога, id вопроса)."""
    import uuid
    now = time.time() - 3600
    cid = uuid.uuid4().hex
    live_sql(live, "INSERT INTO chats(id, user_id, title, created, updated) VALUES (?, ?, 'Поход', ?, ?)",
             (cid, uid, now, now + 2 * pairs))
    long = "\n\n".join(f"Абзац {n}. " + "Длинный ответ про маршрут и привалы. " * 8 for n in range(30))
    target = None
    for n in range(pairs):
        question, answer = uuid.uuid4().hex, uuid.uuid4().hex
        live_sql(live, "INSERT INTO messages(id, chat_id, role, content, status, via, model, created)"
                       " VALUES (?, ?, 'user', ?, 'done', 'server', 'local-gemma-abl', ?)",
                 (question, cid, f"Вопрос {n}", now + 2 * n))
        live_sql(live, "INSERT INTO messages(id, chat_id, role, content, status, via, model, created)"
                       " VALUES (?, ?, 'assistant', ?, 'done', 'server', 'local-gemma-abl', ?)",
                 (answer, cid, long if n < found_at else f"Короткий ответ {n}.", now + 2 * n + 1))
        if n == found_at:
            target = question
            live_sql(live, "INSERT INTO attachments(id, user_id, message_id, kind, name, media_id, text, created)"
                           " VALUES (?, ?, ?, 'document', 'снаряжение.txt', 'nope', 'палатка и спальник', ?)",
                     (uuid.uuid4().hex, uid, question, now + 2 * n))
    return cid, target


#: верх найденного сообщения — у верха ленты, лента не в конце; ответы выше дорисованы
FOUND_PLACE = """(() => { const s = document.querySelector('#messages'), m = document.querySelector('.msg.msg-found');
  return { id: m && m.dataset.id, top: m && Math.round(m.getBoundingClientRect().top - s.getBoundingClientRect().top),
    end: s.scrollTop + s.clientHeight >= s.scrollHeight - 48, lazy: document.querySelectorAll('.md .md-part').length > 0 }; })()"""


# ---- перевод ---------------------------------------------------------------------

TL_OUTPUT = "document.querySelector('#tl-output').textContent"
TL_DONE = "document.querySelector('.tl-row[data-state=done]')"
TL_LANGS = "[document.querySelector('#tl-source').value, document.querySelector('#tl-target').value]"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def add_translator():
    """Шлюз в чате, «Сканах» и «Переводе»; в переводчике отмечены локальная и облачная модели."""
    return ("eval", "gateway", f"""(async () => {{ const m = {API};
      const c = await m.api('POST', '/api/connections', {{ name: 'Шлюз', kind: 'srvllm', base_url: {GATEWAY_URL!r},
        token: {GW_TOKEN!r}, sections: ['chat', 'ocr', 'translate'] }});
      await m.api('POST', '/api/test/gateway/' + c.id);
      await m.api('PUT', '/api/sections/translate/links/' + c.id, {{ models: ['local-gemma-abl', 'gemma4-abl'] }});
      await m.loadMe(); return true; }})()""")


def translating(login):
    """Вход, шлюз, раздел «Перевод» с загруженными моделями и языками."""
    return [*signin(login), ("wait", READY), add_translator(), *go("translate"),
            ("wait", "document.querySelectorAll('#tl-model option').length === 2"
                     " && document.querySelectorAll('#tl-target option').length > 10")]


@pytest.fixture
def translator(live):
    """Шлюз переводчика: определение языка (ответ без потока) — «en», переводы — `chat_script` по порядку."""
    gw = live.gw
    saved = gw.chat_reply, gw.chat_script
    gw.chat_reply, gw.chat_script = ["en"], []
    try:
        yield gw
    finally:
        gw.chat_reply, gw.chat_script = saved
        gw.__dict__.pop("_chat", None)


def finished_record(text="Привет", target="fr"):
    """Запись «Привет» → fr готова (через API, без экрана): window.tid — её id."""
    return ("eval", "tid", f"""(async () => {{ const m = {API};
      const job = await m.api('POST', '/api/translate', {{ text: {text!r}, source_lang: 'ru', target_lang: {target!r} }});
      for (let t = 0; t < 200; t++) {{
        const item = await m.api('GET', '/api/translate/' + job.id);
        if (item.state === 'done') {{ window.tid = job.id; return job.id; }}
        await new Promise((ok) => setTimeout(ok, 50));
      }}
      return null; }})()""")


REFRESH_VETO = "!document.dispatchEvent(new Event('studio-before-auto-refresh', { cancelable: true }))"


#: ответ HunyuanOCR с координатами (доли 0…1000) — две далёкие строки, два блока
TL_SPOTTED = "Exit(93,146),(491,214)Staff only(193,640),(379,706)"
TL_SIGN = (1000, 600, (30, 90, 200))
TL_BLOCKS = "document.querySelectorAll('#tl-photo .tl-block')"
TL_FITTED = (f"{TL_BLOCKS}.length === 2 && document.querySelector('#tl-photo img').naturalWidth > 0"
             f" && parseFloat({TL_BLOCKS}[0].style.fontSize) > 0")


@pytest.fixture
def spotted(live, translator):
    """Снимок: распознавание — TL_SPOTTED, перевод блоков — один нумерованный ответ."""
    before = live.gw.ocr_reply
    live.gw.ocr_reply = {"choices": [{"message": {"content": TL_SPOTTED}, "finish_reason": "stop"}]}
    translator.chat_script = [["[1] Выход\n[2] Только персонал"]]
    try:
        yield translator
    finally:
        live.gw.ocr_reply = before


def photo_translated(login):
    """Вход, «Перевод», снимок «Фото» → «Перевести» — запись готова, слой из двух блоков подогнан."""
    return [*translating(login),
            put_files("#tl-photo-input", [("Вывеска.png", png_of(*TL_SIGN))]),
            ("wait", "!document.querySelector('#tl-chip').hidden"),
            ("click", "#tl-go"),
            ("wait", f"{TL_DONE} && {TL_FITTED}"),
            # картинка уже разобрана, но кадр под неё ещё не перестроен: ResizeObserver подгонит кегль к следующей
            # отрисовке, а замер теста раньше неё увидел бы подгонку под прежний кадр
            ("eval", "framed", "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true))))")]


# ---- Claude Code ----

def wait_for(cond, sec=5.0):
    deadline = time.monotonic() + sec
    while not cond():
        assert time.monotonic() < deadline, "не дождался"
        time.sleep(0.02)


def enroll_live(live, login, name):
    """Привязка моста к учётке `login` живой студии: (agent_id, device_key)."""
    r = httpx.post(f"{live.url}/api/agent/enroll", json={"login": login, "password": "password-123", "name": name},
                   timeout=10)
    assert r.status_code == 201, r.text
    return r.json()["agent_id"], r.json()["device_key"]


AGENT_ROWS = """[...document.querySelectorAll('#agents li[data-id]')].map((li) => [Number(li.dataset.id),
  li.querySelector('.agent-name').textContent, li.querySelector('.agent-state').textContent,
  li.querySelector('.agent-pin') ? li.querySelector('.agent-pin').textContent : null,
  li.querySelector('.agent-revoke').textContent])"""
#: строки истории подключений без времени (оно — первым через « · »)
AGENT_EVENTS = "[...document.querySelectorAll('#agent-events li')].map((li) => li.textContent.split(' · ').slice(1))"


AGENTS_DOWNLOAD = """(() => { const root = document.querySelector('.settings'), a = document.querySelector('#agent-download');
  const box = a.closest('.agent-download'), nav = root.querySelector('.settings-nav');
  return [root.firstElementChild === box && box.getBoundingClientRect().bottom <= nav.getBoundingClientRect().top,
    a.getAttribute('href'), a.getAttribute('download'), a.textContent, document.querySelectorAll('#agent-download').length]; })()"""


def push_keys():
    """Ключи подписки верного вида: точка P-256 и 16 байт auth — base64url без «=»."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    point = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    b64 = lambda data: base64.urlsafe_b64encode(data).rstrip(b"=").decode()     # noqa: E731
    return {"p256dh": b64(point), "auth": b64(os.urandom(16))}


PUSH_ENDPOINT = "https://fcm.googleapis.com/fcm/send/test"


def push_init(keys):
    """Подписка без служб push: subscribe и getSubscription — заглушки (подписка — отметкой в localStorage,
    чтобы её видела и следующая вкладка), вызовы — в window.pushCalls; уведомления — NOTIFY_INIT."""
    return NOTIFY_INIT + f"""(() => {{
  const KEYS = {json.dumps(keys)};
  const ENDPOINT = {PUSH_ENDPOINT!r};
  window.pushCalls = [];
  const sub = () => ({{ endpoint: ENDPOINT, expirationTime: null,
    toJSON: () => ({{ endpoint: ENDPOINT, expirationTime: null, keys: KEYS }}),
    unsubscribe: async () => {{ window.pushCalls.push(['unsubscribe']); localStorage.removeItem('test-push-sub');
      return true; }} }});
  if (window.PushManager) {{
    PushManager.prototype.subscribe = async function (options) {{
      const bytes = new Uint8Array(options.applicationServerKey);
      window.pushCalls.push(['subscribe', options.userVisibleOnly,
        btoa(String.fromCharCode(...bytes)).replace(/\\+/g, '-').replace(/\\//g, '_').replace(/=+$/, '')]);
      localStorage.setItem('test-push-sub', '1');
      return sub(); }};
    PushManager.prototype.getSubscription = async function () {{
      return localStorage.getItem('test-push-sub') ? sub() : null; }};
  }}
}})();"""


def push_rows(live, uid):
    import db
    conn = db.connect(live.db_path)
    try:
        return [tuple(r) for r in conn.execute(
            "SELECT endpoint, p256dh, auth, digest IN (SELECT digest FROM sessions WHERE user_id = ?) FROM push_subs"
            " WHERE user_id = ?", (uid, uid))]
    finally:
        conn.close()


PUSH_READY = "document.querySelector('#push-enabled') && !document.querySelector('#push-enabled').disabled"


#: служебный работник не зарегистрирован (частный режим Firefox): ready не разрешается никогда; срок PUSH_READY_SEC
#: (10 с) — 200 мс
PUSH_NO_WORKER = NOTIFY_INIT + """(() => {
  Object.defineProperty(ServiceWorkerContainer.prototype, 'ready', { configurable: true, get: () => new Promise(() => {}) });
  const real = window.setTimeout.bind(window);
  window.setTimeout = (f, ms, ...a) => real(f, ms === 10000 ? 200 : ms, ...a);
})();"""


# раздел «Код» (code.js, code-panel.js, code-sessions.js): панель компьютеров и проектов, PIN, сессии проекта

CODE_PIN = "2580"
#: строки компьютеров: id, имя, «на связи» / «не на связи»
CODE_AGENTS = """[...document.querySelectorAll('#code-agents li[data-id]')].map((li) => [Number(li.dataset.id),
  li.querySelector('.code-agent-name').textContent, li.querySelector('.code-agent-state').textContent])"""
CODE_PROJECTS = """[...document.querySelectorAll('#code-projects li[data-pid]')].map((li) => [li.dataset.pid,
  li.querySelector('.code-project-name').textContent])"""
#: строки сессий проекта: id, название, время под названием рядом с пометками, пометки (.tag по порядку)
CODE_CHATS = """[...document.querySelectorAll('#code-chats li[data-chat]')].map((li) => {
  const title = li.querySelector('.code-chat-title');
  const time = li.querySelector('.code-marks .code-chat-time');
  return [li.dataset.chat, title.textContent,
    !!time?.textContent && time.getBoundingClientRect().top >= title.getBoundingClientRect().bottom,
    [...li.querySelectorAll('.tag')].map((t) => t.textContent)];
})"""
CODE_PIN_SHOWN = "!!document.querySelector('#code-panel #code-pin')"
CODE_PLACE = "document.querySelector('#code-place')?.textContent"
CODE_PANEL_OPEN = "document.querySelector('.code-ws')?.classList.contains('panel-open')"
#: запросы страницы к мосту (/api/code/*, кроме рабочего места — оно к мосту не ходит) — в window.codeCalls
CODE_SPY = """(() => { window.codeCalls = []; const real = window.fetch;
  window.fetch = (u, o) => { const s = String(u);
    if (s.startsWith('/api/code/') && !s.startsWith('/api/code/workspace')) window.codeCalls.push([(o && o.method) || 'GET', s]);
    return real(u, o); }; return true; })()"""


def code_machine(chats=None):
    from fake_bridge import FakeMachine
    return FakeMachine(projects={"alpha": {"chats": chats or {}}, "beta": {}}, pin=CODE_PIN)


def code_online(live, login, machine, name="Рабочий ПК"):
    """Компьютер учётки на связи через настоящий WebSocket: (agent_id, SocketBridge)."""
    import bridge
    from fake_bridge import SocketBridge
    # Обычные проекты сценариев — чистые репозитории; отсутствие Git задаётся явно через git=None.
    for project in machine.projects.values():
        project.setdefault("git", {"branch": "main", "upstream": "origin/main", "ahead": 0, "behind": 0, "files": []})
    aid, key = enroll_live(live, login, name)
    sb = SocketBridge(live.url, key, machine).start()
    wait_for(lambda: aid in bridge.LINKS)
    return aid, sb


def code_open(aid, pin=CODE_PIN):
    """«Код» (панель сама открывает компьютер: у него PIN) → PIN в панели → его проекты."""
    return [*go("code"), ("wait", f"document.querySelector(\"#code-agents li[data-id='{aid}']\")"), ("wait", CODE_PIN_SHOWN),
            ("type", "#code-pin-input", pin), ("click", "#code-pin-open"),
            ("wait", "document.querySelectorAll('#code-projects li[data-pid]').length === 2")]


def code_project(aid, project):
    """Проект из панели (на телефоне панель сама открыта, пока проекта нет): плашка пути — его имя."""
    from fake_bridge import pid
    return [("wait", f"document.querySelector(\"#code-projects li[data-pid='{pid(project)}']\")"),
            ("click", f"#code-projects li[data-pid='{pid(project)}'] a"),
            ("wait", f"document.querySelector('#code-place .code-place-project')?.textContent === '{project}'")]


# чат Claude Code (code-chat.js): лента, ход потоком, карточки, остановка, обрыв связи

CODE_CHAT_A = "a1111111-1111-4111-8111-111111111111"
CODE_CHAT_B = "b2222222-2222-4222-8222-222222222222"
CODE_WAITING = "Компьютер пропал со связи — жду его"
#: сообщения ленты: вид и текст (у ответа — текст разметки)
CODE_MSGS = """[...document.querySelectorAll('#code-feed .code-msg')].map((m) => [m.classList.contains('user') ? 'user'
  : 'assistant', m.classList.contains('user') ? m.querySelector('.code-user-text').textContent : [...m.querySelectorAll('.code-timeline-text')]
    .map(node => node.textContent.trim()).join(' ').trim()])"""
#: шаги ленты: инструмент, начало ввода, итог, ошибка, ссылка «Открыть файл»
CODE_STEPS = """(async () => { const rows = [...document.querySelectorAll('#code-feed details.code-step')];
  await Promise.all(rows.map((row) => row.open ? Promise.resolve() : new Promise(resolve => {
    row.addEventListener('toggle', resolve, { once: true }); row.open = true;
  })));
  return rows.map((d) => [
  d.querySelector('.code-step-tool').textContent, d.querySelector('.code-step-head').textContent,
  d.querySelector('.code-step-result').textContent, d.classList.contains('error'),
  d.querySelector('.code-step-file') ? d.querySelector('.code-step-file').textContent : null]); })()"""
CODE_IDLE_AFTER = ("document.querySelector('#code-chat').dataset.running === '0'"
                   " && document.querySelectorAll('#code-feed .code-msg.assistant').length === {n}"
                   " && !document.querySelector('.code-ask')")
#: ход дошёл до машины и кончился: задание рисуется в ленте ещё до POST хода (code-chat.js submit), а закрытая
#: страница его уже не отправит — ждём ответ машины («Готово» в сценарии), а не только своё сообщение
DONE_TEXT = "Ответ тестового моста готов"
TURN_DONE = ("document.querySelector('#code-chat')?.dataset.running === '0' && document.querySelector('#code-feed .code-msg.user')"
             f" && document.querySelector('#code-feed .code-msg.assistant .md')?.textContent.trim() === {json.dumps(DONE_TEXT)}")


def code_free_machine(chats=None):
    """Компьютер без PIN с одним проектом alpha: открывается нажатием."""
    from fake_bridge import FakeMachine
    return FakeMachine(projects={"alpha": {"chats": chats or {}}})


def code_session(title, tag="studio", messages=None):
    from fake_bridge import T0
    return {"title": title, "created": T0, "modified": T0, "tag": tag, "messages": messages or []}


def code_chat(aid, chat):
    """«Код» (панель сама открывает компьютер без PIN) → его проекты, затем адрес чата: история показана."""
    from fake_bridge import pid
    return [*go("code"), ("wait", f"document.querySelector(\"#code-agents li[data-id='{aid}'] .code-agent[aria-current]\")"
                                  " && document.querySelector('#code-projects li[data-pid]')"),
            *go(f"code/{aid}/{pid('alpha')}/{chat}"), code_loaded(chat)]


def code_loaded(chat):
    return ("wait", f"document.querySelector('#code-chat')?.dataset.chat === '{chat}'"
                    " && document.querySelector('#code-chat').dataset.loaded === '1'")


def code_send(text):
    return [("type", "#code-text", text), ("click", "#code-send")]


def code_requests(machine, op):
    return [q for q in machine.requests if q["op"] == op]


def code_permission(request_id, always, tool="Bash", input=None):
    return {"k": "ask", "request_id": request_id, "kind": "permission", "tool": tool,
            "input": input or {"command": "rm -rf build"}, "always": always}


#: опрос live на простое — IDLE_POLL_SEC (20 с) — 300 мс
CODE_FAST_IDLE = """(() => { const real = window.setTimeout.bind(window);
  window.setTimeout = (f, ms, ...a) => real(f, ms === 20000 || ms === 60000 ? 300 : ms, ...a); })();"""


def code_start_elsewhere(machine, chat, text, script):
    """Ход, начатый не этой страницей (другая вкладка, VS Code): машина ведёт его сама, событий студии не шлёт."""
    from fake_bridge import pid
    machine.script = script
    machine._op_turn({"op": "turn", "project": pid("alpha"), "chat": chat, "text": text}, [])


#: ответ на «Отправить» — 504 timeout, а ход на машине при этом начат (запрос к службе настоящий)
CODE_TURN_TIMEOUT = """(() => { const real = window.fetch; window.fetch = (u, o) => !String(u).endsWith('/turn')
  ? real(u, o) : real(u, o).then((r) => { r.body && r.body.cancel(); return new Response(JSON.stringify({ detail: {
    code: 'timeout', message: 'компьютер не ответил' } }), { status: 504, headers: { 'content-type': 'application/json' } }); });
  return true; })()"""


#: вкладка всегда видна: соседняя вкладка того же браузера не снимает её поток и не шлёт ей visibilitychange
#: (иначе «возвращение на экран» перечитывает историю посреди хода, и проверка ленты попадает в перерисовку)
ALWAYS_VISIBLE = """(() => { Object.defineProperty(Document.prototype, 'visibilityState', { configurable: true,
  get: () => 'visible' }); Object.defineProperty(Document.prototype, 'hidden', { configurable: true, get: () => false });
  window.addEventListener('visibilitychange', (event) => event.stopImmediatePropagation(), true);
})();"""


#: видимость вкладки задаёт тест: `window.testHidden` и свои события visibilitychange (чужие гасятся);
#: `window.liveOpened` — сколько раз страница открывала live
CONTROLLED_VISIBILITY = """(() => { window.testHidden = false; window.liveOpened = 0;
  Object.defineProperty(Document.prototype, 'visibilityState', { configurable: true,
    get: () => window.testHidden ? 'hidden' : 'visible' });
  Object.defineProperty(Document.prototype, 'hidden', { configurable: true, get: () => window.testHidden });
  window.addEventListener('visibilitychange', (event) => { if (!event.testOwned) event.stopImmediatePropagation(); }, true);
  const real = window.fetch;
  window.fetch = (u, o) => { if (String(u).split('?')[0].endsWith('/live')) window.liveOpened++; return real(u, o); };
})();"""


def controlled_visibility(hidden):
    return ("eval", f"hidden-{hidden}".lower(), f"""(() => {{ window.testHidden = {'true' if hidden else 'false'};
      const event = new Event('visibilitychange'); event.testOwned = true; document.dispatchEvent(event); return true; }})()""")


CODE_LOCK_NOW = f"(async () => {{ await {API}.api('POST', '/api/lock/now'); return true; }})()"


#: где лежит набранное «Черновик задания»: ключи localStorage и sessionStorage и адрес страницы
STORED_DRAFT = ("[...Object.entries(localStorage).map(([k, v]) => ['local:' + k, v]),"
                " ...Object.entries(sessionStorage).map(([k, v]) => ['session:' + k, v]), ['href', location.href]]"
                ".filter(([, v]) => v.includes('Черновик')).map(([k]) => k)")


# файлы и git проекта (code-files.js): список, правка, просмотр .md и .pdf, статус git, ссылка из шага чата

CODE_APP = b"print(1)\r\nprint(2)\r\n"
CODE_CONFLICT = "Файл изменился на компьютере — сравните версии и выберите, какую оставить"
CODE_FILE_NAMES = "[...document.querySelectorAll('#code-files li[data-name]')].map((li) => li.dataset.name)"
#: части пути файлов (без разделителей «›»)
CODE_PATH = "[...document.querySelectorAll('#code-path > :not([aria-hidden])')].map((e) => e.textContent)"
CODE_FILE_STATUS = "document.querySelector('#code-file-status').textContent"
CODE_STORED = "JSON.stringify([{ ...localStorage }, { ...sessionStorage }, location.href])"


def code_files_machine(chats=None):
    """Компьютер без PIN; у alpha — папки src и src/lib, README.md, двухстраничный PDF, двоичный и большой файлы."""
    from fake_bridge import FakeMachine
    from scans import scan_pdf
    files = {"README.md": "# Заголовок\n\nТекст **жирный**.\n".encode(), "src/app.py": CODE_APP,
             "src/lib/util.py": b"x = 1\n", "a.pdf": scan_pdf("first page", "second page"), "bin.dat": b"ab\0cd",
             "big.txt": b"x" * (2 * 1024 * 1024 + 1)}
    return FakeMachine(projects={"alpha": {"files": files, "chats": chats or {},
        "git": {"branch": "main", "upstream": "origin/main", "ahead": 0, "behind": 0, "files": []}}})


def code_tab(aid, tab, project="alpha"):
    """«Код» (панель сама открывает компьютер без PIN) → проект → вид."""
    from fake_bridge import pid
    trigger = '#code-repo-status' if tab == 'git' else f'#code-tab-{tab}'
    return [*go("code"), ("wait", f"document.querySelector(\"#code-agents li[data-id='{aid}']\")"),
            ("wait", f"document.querySelector(\"#code-projects li[data-pid='{pid(project)}']\")"),
            ("click", f"#code-projects li[data-pid='{pid(project)}'] a"),
            ("wait", f"document.querySelector('#code-place .code-place-project')?.textContent === '{project}'"
                     f" && document.querySelector('{trigger}')?.getClientRects().length"),
            ("click", trigger)]


def code_item(name):
    return f"#code-files li[data-name='{name}'] button"


def code_root_names(n):
    return ("wait", f"document.querySelectorAll('#code-files > li[data-name]').length === {n}"
                    " && document.querySelector('#code-file').hidden")


CODE_UNSAVED = is_open("#code-unsaved")


#: beforeunload страницы отменён (закрытие вкладки спросит)
CODE_UNLOAD_ASKS = ("(() => { const e = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(e);"
                    " return e.defaultPrevented; })()")


# вкладки сессий проекта (code-tabs.js): «+», «×», соседняя активная, предел 20, восстановление

CODE_CHAT_C = "c3333333-3333-4333-8333-333333333333"
#: вкладки ряда: id, название, выбрана
CODE_TABS = """[...document.querySelectorAll('#code-tabbar .code-tab')].map((t) => [t.dataset.chat,
  t.querySelector('.code-tab-title').textContent, t.getAttribute('aria-selected')])"""
CODE_ACTIVE_TAB = "document.querySelector('#code-tabbar .code-tab[aria-selected=true]')?.dataset.chat"


def code_tab_ready(chat):
    """Вкладка активна, её чат показан."""
    return ("wait", f"{CODE_ACTIVE_TAB} === '{chat}' && document.querySelector('#code-chat')?.dataset.chat === '{chat}'"
                    " && document.querySelector('#code-chat').dataset.loaded === '1'")


def code_from_list(chat):
    """Проект без вкладок: сессия из списка во всю ширину — первая вкладка."""
    return [("wait", f"document.querySelector(\"#code-chats li[data-chat='{chat}']\")"),
            ("click", f"#code-chats li[data-chat='{chat}'] .code-chat-link"), code_tab_ready(chat)]


def code_from_menu(chat):
    """«+» — меню сессий проекта, выбор — новой вкладкой."""
    return [("click", "#code-tab-add"), ("wait", f"document.querySelector(\"#code-tab-menu li[data-chat='{chat}']\")"),
            ("click", f"#code-tab-menu li[data-chat='{chat}'] .code-chat-link"), code_tab_ready(chat)]


def code_tab_click(chat):
    return [("click", f"#code-tabbar .code-tab[data-chat='{chat}'] .code-tab-title"), code_tab_ready(chat)]


def code_three(title="Чат"):
    """Компьютер без PIN: alpha с тремя сессиями A, B, C (у каждой — своё сообщение), beta — пустой."""
    from fake_bridge import T0

    def session(name, minute):
        return {**code_session(f"{title} {name}", messages=[{"id": "m-0", "role": "user", "text": f"про {name}",
                                                             "steps": [], "time": T0}]), "modified": T0 + minute}
    machine = code_free_machine({CODE_CHAT_A: session("A", 3), CODE_CHAT_B: session("B", 2), CODE_CHAT_C: session("C", 1)})
    machine.projects["beta"] = {"chats": {}}
    return machine


def code_workspace_rows(live, uid):
    import db
    conn = db.connect(live.db_path)
    try:
        return [(r["project"], json.loads(r["tabs"]), r["active"])
                for r in conn.execute("SELECT project, tabs, active FROM code_tabs WHERE user_id = ? ORDER BY touched",
                                      (uid,))]
    finally:
        conn.close()


# метки вкладок, числа вкладок в панели, возвращение на экран

#: класс метки вкладки чата (нет метки — null)
CODE_MARK = "(document.querySelector(\"#code-tabbar .code-tab[data-chat='{}'] .code-tab-mark\")?.className ?? null)"
#: GET …/chats страницы — счётчиком window.chatsCalls (для init вместе с CODE_FAST_IDLE)
CODE_CHATS_SPY = """(() => { window.chatsCalls = 0; const real = window.fetch; window.fetch = (u, o) => {
  if (/\\/chats$/.test(String(u)) && !(o && o.method && o.method !== 'GET')) window.chatsCalls += 1; return real(u, o); };
  return true; })();"""
CODE_COUNTS = """Object.fromEntries([...document.querySelectorAll('#code-projects li[data-pid]')].map((li) => [li.dataset.pid,
  li.querySelector('.code-project-count').textContent]))"""


# находки финального ревью: компьютер вернулся на связь, ?pin при запомненном месте, меню «+» под опросом


# находки после ревью рабочего места: порядок записей, повторное нажатие на компьютер, клавиатура вкладок, названия до
# списка, ссылка на открытый проект и на отозванный компьютер, свежее меню «+», отказы closed во «Файлах», блокировка

#: PATCH рабочего места с op open уходит на 2 с позже
CODE_SLOW_OPEN = """(() => { const real = window.fetch; window.fetch = (u, o) => String(u) === '/api/code/workspace'
  && o && o.method === 'PATCH' && JSON.parse(o.body).op === 'open'
  ? new Promise((ok) => setTimeout(ok, 2000)).then(() => real(u, o)) : real(u, o); return true; })()"""
#: фокус страницы: id чата вкладки, иначе id элемента
CODE_FOCUS = "document.activeElement?.dataset?.chat ?? document.activeElement?.id"
