"""«Чат»: перенос из «Агентов» (спека 2026-11-25-studio-skills-status-local-models, п. 18, 19, 21, 22, 24) — «Продолжить
иначе» у своего сообщения, стрелки по своим сообщениям и «Развернуть все шаги», черновик на каждый диалог, очередь
«После ответа» (до 5, в памяти страницы; ждущую карточку не обходит; закрытие страницы возвращает неотправленное в
черновик), вставка файлов из буфера и перетаскиванием тем же путём, что скрепка."""
import base64
import json

import pytest

from fakes import PNG_REAL
from test_ui_browser import (ANSWERED, API, NO_OVERFLOW, READY, add_gateway, browser, go, known_refusals,  # noqa: F401
                             live, open_new_chat, problems, signin)
from test_ui_chat_pending import ASK

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]

PHOTO = base64.b64encode(PNG_REAL).decode()
USERS = "[...document.querySelectorAll('#messages .msg.user .bubble')].map(b => b.textContent)"
QUEUED = "[...document.querySelectorAll('#code-queue .code-queue-preview')].map(p => p.textContent)"
FIELD = "document.querySelector('#chat-input').value"
ERROR = "document.querySelector('#chat-error').textContent"
CHAT = "location.hash.split('/')[2]"
#: ответ идёт: «Остановить» и «После ответа» на виду
RUNNING = "!document.querySelector('#stop').hidden && !document.querySelector('#queue-add').hidden"
CARD = "document.querySelector('#messages .msg.assistant:last-child .msg-pending-card')"


def draft_of(expr: str) -> str:
    """Черновик диалога `expr` (выражение JS с id или 'new') в sessionStorage вкладки или null."""
    return (f"JSON.parse(sessionStorage.getItem('studio-chat-drafts') || 'null')?.items?.[{expr}]?.text ?? null")


def held_until(word: str):
    """Ответ шлюза «идёт» после первого куска, пока у кого-то нет диалога с названием `word`: удержание снимает
    сценарий страницы (`release`)."""
    import state
    return lambda: state.DB.execute("SELECT 1 FROM chats WHERE title = ?", (word,)).fetchone() is None


def release(word: str):
    return ("eval", f"release-{word}", f"""(async () => {{ const m = {API}; const c = await m.api('POST', '/api/chats', {{}});
      await m.api('PATCH', '/api/chats/' + c.id, {{ title: {word!r} }}); return true; }})()""")


def start(login: str, mobile: bool = False):
    return [*signin(login), ("wait", READY), add_gateway(), *go("settings"),
            ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(mobile),
            ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')")]


def pause(ms: int):
    return ("eval", f"pause-{ms}", f"new Promise(r => setTimeout(() => r(true), {ms}))")


@pytest.mark.parametrize("width", [320, 1280])
def test_queue_sends_once_after_the_answer(browser, live, width):          # Review Focus 4
    login = f"queue-once-{width}"
    marker = f"go-once-{width}"
    live.add_user(login)
    before = len(live.gw.chat_requests)
    live.gw.chat_hold = held_until(marker)
    try:
        r = browser.drive(live.url + "/", [*start(login, width == 320),
            ("type", "#chat-input", "Первый"), ("press", "Enter"), ("wait", RUNNING),
            ("eval", "actions", """(() => {
              const stop = document.querySelector('#stop'), send = document.querySelector('#queue-add');
              const s = stop.getBoundingClientRect(), q = send.getBoundingClientRect();
              const bar = document.querySelector('#composer .composer-bar').getBoundingClientRect();
              return [stop.textContent, send.textContent, s.width > 0 && q.left >= s.right
                && Math.abs(s.top - q.top) < 2 && Math.abs(q.right - bar.right) < 2];
            })()"""),
            ("type", "#chat-input", "Второй"), ("press", "Enter"),
            ("wait", f"{QUEUED}.length === 1"),
            ("eval", "queued", QUEUED), ("eval", "field", FIELD),
            ("eval", "later", "!document.querySelector('#queue-add').hidden"),
            # поле пусто, ответ идёт через сервер — автоперезагрузку запрещает сама очередь
            ("eval", "veto", "!document.dispatchEvent(new Event('studio-before-auto-refresh', { cancelable: true }))"),
            ("eval", "words", "(() => { const q = document.querySelector('#code-queue'); return [q.getAttribute('aria-label'),"
                              " q.querySelector('.small').textContent,"
                              " ...[...q.querySelectorAll('.code-queue-actions button')].map(b => b.getAttribute('aria-label'))]; })()"),
            *[step for n in ("3", "4", "5", "6") for step in (
                ("type", "#chat-input", n), ("click", "#queue-add"), ("wait", f"{QUEUED}.at(-1) === {n!r}"))],
            ("type", "#chat-input", "Шестое"), ("press", "Enter"),
            ("wait", ERROR),
            ("eval", "sixth", f"[{ERROR}, {FIELD}]"),
            ("eval", "clear", "(() => { const f = document.querySelector('#chat-input'); f.value = '';"
                              " f.dispatchEvent(new Event('input', { bubbles: true })); return true; })()"),
            release(marker),
            ("wait", f"{USERS}.length === 6 && {ANSWERED} && {QUEUED}.length === 0"),
            pause(1500),
            ("eval", "users", USERS),
            ("eval", "unveto", "!document.dispatchEvent(new Event('studio-before-auto-refresh', { cancelable: true }))")],
            width=width, mobile=width == 320)
    finally:
        live.gw.chat_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["actions"] == ["Остановить", "Отправить уточнение", True]
    assert v["queued"] == ["Второй"] and v["field"] == "" and v["later"] is True
    assert v["veto"] is True and v["unveto"] is False            # очередь пуста — перезагрузке не мешает
    # слова «Чата», а не «Агентов» (queueView, `labels`)
    assert v["words"] == ["Очередь сообщений", "После ответа", "Изменить ожидающее сообщение", "Удалить ожидающее сообщение"]
    assert v["sixth"] == ["В очереди не больше 5 сообщений", "Шестое"]
    assert v["users"] == ["Первый", "Второй", "3", "4", "5", "6"]
    assert len(live.gw.chat_requests) == before + 6
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_clarify_now_stops_the_answer_and_sends_ahead_of_the_queue(browser, live, width):
    login, marker = f"clarify-{width}", f"go-clarify-{width}"
    live.add_user(login)
    live.gw.chat_hold = held_until(marker)
    picker = "#chat-delivery-pick"
    menu = "#chat-delivery-menu"
    try:
        r = browser.drive(live.url + "/", [*start(login, width == 320),
            ("type", "#chat-input", "Первый"), ("press", "Enter"), ("wait", RUNNING),
            ("type", "#chat-input", "Потом"), ("press", "Enter"), ("wait", f"{QUEUED}.length === 1"),
            ("eval", "placement", f"""(() => {{
              const pick = document.querySelector('{picker}'), action = pick.getBoundingClientRect();
              const stop = document.querySelector('#stop').getBoundingClientRect();
              return [pick.textContent, action.width > 0 && stop.left - action.right >= 0
                && stop.left - action.right < 10 && Math.abs(stop.top + stop.bottom - action.top - action.bottom) < 2];
            }})()"""),
            ("click", picker), ("wait", f"document.querySelector('{menu}:popover-open')"),
            ("click", f"{menu} [role=menuitemradio]:last-child"),
            ("eval", "mode", f"document.querySelector('{picker}').textContent"),
            ("type", "#chat-input", "Уточнение"), ("click", "#queue-add"),
            ("wait", f"{USERS}.length === 2 && {RUNNING} && {QUEUED}.length === 1"),
            ("eval", "during", f"[{USERS}, {QUEUED}]"),
            ("eval", "stopped", f"""(async () => {{ const m = {API};
              return (await m.api('GET', '/api/chats/' + {CHAT})).messages[1].status; }})()"""),
            release(marker), ("wait", f"{USERS}.length === 3 && {ANSWERED} && {QUEUED}.length === 0"),
            ("eval", "sent", USERS)], width=width, mobile=width == 320)
    finally:
        live.gw.chat_hold = False
    assert not r.get("failed"), r
    assert r["values"]["placement"] == ["После ответа", True]
    assert r["values"]["mode"] == "Уточнить сейчас"
    assert r["values"]["during"] == [["Первый", "Уточнение"], ["Потом"]]
    assert r["values"]["stopped"] == "stopped"
    assert r["values"]["sent"] == ["Первый", "Уточнение", "Потом"]
    assert not problems(r), problems(r)


def test_queue_takes_text_without_the_skill_chip(browser, live):
    """Навык (чип над полем) в очередь не встаёт — отказ словами; сообщение очереди уходит без чипа, выбранного в поле
    после постановки, а чип и набранное остаются в поле."""
    live.add_user("queue-skill")
    live.gw.chat_hold = held_until("go-skill")
    skill = """(async () => { const m = await import('/static/js/api.js');
      await m.api('POST', '/api/skills', { name: 'Сократить', text: 'Ты — редактор.', scope: 'chat' }); return true; })()"""
    chip = "document.querySelector('#chat-skill')"
    try:
        r = browser.drive(live.url + "/", [*start("queue-skill"), ("eval", "skill", skill),
            ("type", "#chat-input", "Первый"), ("press", "Enter"), ("wait", RUNNING),
            ("type", "#chat-input", "Потом"), ("press", "Enter"), ("wait", f"{QUEUED}.length === 1"),
            ("type", "#chat-input", "/сокр"), ("wait", "document.querySelector('#slash-menu:not([hidden]) .slash-option')"),
            ("press", "Enter"), ("wait", f"!{chip}.hidden"),
            ("type", "#chat-input", "Ещё"), ("press", "Enter"), ("wait", ERROR),
            ("eval", "refused", f"[{ERROR}, {QUEUED}, {FIELD}]"),
            release("go-skill"),
            ("wait", f"{USERS}.length === 2 && {ANSWERED} && {QUEUED}.length === 0"),
            pause(500),
            ("eval", "after", f"[{USERS}, !{chip}.hidden, {FIELD}]")])
    finally:
        live.gw.chat_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["refused"] == ["В очередь встаёт только текст — навык выберите после ответа", ["Потом"], "Ещё"]
    assert v["after"] == [["Первый", "Потом"], True, "Ещё"]
    assert live.gw.chat_requests[-1]["messages"][-1]["content"] == "Потом"     # без текста навыка
    assert not problems(r), problems(r)


def test_edit_during_an_answer_from_another_device_says_why(browser, live):
    """Правка сообщения открыта, ответ пошёл с другого устройства: Enter уводит в очередь, а правка в неё не встаёт —
    отказ словами, правка остаётся в поле."""
    import state
    live.add_user("queue-edit")
    released = lambda: state.DB.execute("SELECT 1 FROM chats WHERE title = 'go-edit'").fetchone() is not None  # noqa: E731
    live.gw.chat_hold = lambda: ("с телефона" in json.dumps(live.gw.chat_requests[-1], ensure_ascii=False)
                                 and not released())
    phone = f"""(async () => {{
      const r = await {API}.api('POST', '/api/chats/' + {CHAT} + '/turns', {{ text: 'с телефона' }});
      window.held = r.body.getReader(); await window.held.read();
      window.dispatchEvent(new Event('focus')); return true; }})()"""
    edit = "([...document.querySelectorAll('#messages .msg.user')].at(-1).querySelector('.msg-edit').click(), true)"
    field = """(() => { const f = document.querySelector('#chat-input'); f.value = 'Правка';
      f.dispatchEvent(new Event('input', { bubbles: true })); f.focus(); return true; })()"""
    try:
        r = browser.drive(live.url + "/", [*start("queue-edit"),
            ("type", "#chat-input", "Первый"), ("press", "Enter"), ("wait", ANSWERED),
            ("eval", "edit", edit), ("wait", f"{FIELD} === 'Первый'"),
            ("eval", "phone", phone), ("wait", "!document.querySelector('#stop').hidden"),
            ("eval", "field", field), ("press", "Enter"), ("wait", ERROR),
            ("eval", "refused", f"[{ERROR}, {QUEUED}, {FIELD}]"),
            release("go-edit"), ("wait", f"{USERS}.length === 2 && {ANSWERED}")])
    finally:
        live.gw.chat_hold = False
    assert not r.get("failed"), r
    assert r["values"]["refused"] == ["Ответ ещё идёт — сохраните правку после него", [], "Правка"]
    assert not problems(r), problems(r)


def test_queue_survives_a_turn_from_another_device(browser, live):         # Review Focus 4: 409 busy
    """Перед POST хода «Второй» из очереди тот же API начинает удержанный ход «с телефона»: отказ 409 `busy` — элемент
    остаётся в очереди и уходит один раз, когда ответ «телефона» кончился."""
    import state
    live.add_user("queue-busy")
    released = lambda word: state.DB.execute("SELECT 1 FROM chats WHERE title = ?", (word,)).fetchone() is not None  # noqa: E731
    live.gw.chat_hold = lambda: (not released("go-busy-1")
                                 or ("с телефона" in json.dumps(live.gw.chat_requests[-1], ensure_ascii=False)
                                     and not released("go-busy-2")))
    phone = f"""(() => {{ const real = window.fetch; let once = true;
      window.fetch = async (url, opts) => {{
        if (once && opts?.method === 'POST' && /\\/turns$/.test(String(url)) && String(opts.body).includes('"Второй"')) {{
          once = false;
          const r = await {API}.api('POST', '/api/chats/' + location.hash.split('/')[2] + '/turns', {{ text: 'с телефона' }});
          window.held = r.body.getReader(); await window.held.read();
        }}
        return real(url, opts); }};
      return true; }})()"""
    saved = f"""(async () => (await {API}.api('GET', '/api/chats/' + {CHAT})).messages
      .filter(m => m.role === 'user').map(m => m.content))()"""
    try:
        r = browser.drive(live.url + "/", [*start("queue-busy"),
            ("type", "#chat-input", "Первый"), ("press", "Enter"), ("wait", RUNNING),
            ("eval", "phone", phone),
            ("type", "#chat-input", "Второй"), ("press", "Enter"), ("wait", f"{QUEUED}.length === 1"),
            release("go-busy-1"),
            ("wait", f"{ERROR} && {USERS}.length === 2"),
            ("eval", "held", QUEUED), ("eval", "error", ERROR),
            release("go-busy-2"),
            ("wait", f"{USERS}.length === 3 && {ANSWERED} && {QUEUED}.length === 0"),
            pause(1500),
            ("eval", "users", USERS), ("eval", "saved", saved)])
    finally:
        live.gw.chat_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["held"] == ["Второй"] and v["error"] == "Ответ ещё идёт — дождитесь или остановите"
    assert v["users"] == ["Первый", "с телефона", "Второй"] and v["saved"].count("Второй") == 1
    assert not known_refusals(problems(r), 409), problems(r)


def test_queue_pauses_when_the_send_is_uncertain(browser, live):           # Review Focus 4: исход неизвестен
    """POST хода «Второй» из очереди обрывается ошибкой сети до сервера: ушло ли — неизвестно. Сообщение снова в руках
    человека (не «уже отправлено»), очередь на паузе со словами; «Продолжить очередь» отправляет его ровно один раз."""
    live.add_user("queue-unsure")
    before = len(live.gw.chat_requests)
    live.gw.chat_hold = held_until("go-unsure")
    cut = """(() => { const real = window.fetch; let once = true;
      window.fetch = async (url, opts) => {
        if (once && opts?.method === 'POST' && /\\/turns$/.test(String(url)) && String(opts.body).includes('"Второй"')) {
          once = false; throw new TypeError('Failed to fetch');
        }
        return real(url, opts); };
      return true; })()"""
    saved = f"""(async () => (await {API}.api('GET', '/api/chats/' + {CHAT})).messages
      .filter(m => m.role === 'user').map(m => m.content))()"""
    resume = "[...document.querySelectorAll('#code-queue > button')].find(b => b.textContent === 'Продолжить очередь')"
    try:
        r = browser.drive(live.url + "/", [*start("queue-unsure"),
            ("type", "#chat-input", "Первый"), ("press", "Enter"), ("wait", RUNNING),
            ("eval", "cut", cut),
            ("type", "#chat-input", "Второй"), ("press", "Enter"), ("wait", f"{QUEUED}.length === 1"),
            release("go-unsure"),
            ("wait", f"{ANSWERED} && {resume} && {ERROR}.startsWith('Не удалось узнать')"),
            pause(2500),                                   # квитанция: сервер хода не принимал — слова остаются
            ("eval", "paused", f"[{QUEUED}, {ERROR}, {USERS}, !{resume}.disabled]"),
            ("eval", "buttons", "[...document.querySelectorAll('#code-queue .code-queue-actions button')].every(b => !b.disabled)"),
            ("click", "#code-queue button[aria-label='Изменить ожидающее сообщение']"),
            ("wait", "document.querySelector('#code-queue textarea')"),
            ("type", "#code-queue textarea", " изменено"),
            ("click", "#code-queue .code-queue-actions button:first-child"),
            ("wait", f"{ERROR}.startsWith('Исход отправки неизвестен')"),
            ("click", "#code-queue .code-queue-actions button:last-child"),
            ("wait", f"{USERS}.length === 2 && {ANSWERED} && {QUEUED}.length === 0"),
            pause(1500),
            ("eval", "users", USERS), ("eval", "saved", saved)])
    finally:
        live.gw.chat_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    words = "Не удалось узнать, ушло ли сообщение — «Продолжить очередь» повторит его без задвоения"
    assert v["paused"] == [["Второй"], words, ["Первый"], True] and v["buttons"] is True
    assert v["users"] == ["Первый", "Второй"] and v["saved"] == ["Первый", "Второй"]
    assert len(live.gw.chat_requests) == before + 2
    assert not problems(r), problems(r)


@pytest.mark.parametrize("reload_page", [False, True])
def test_cleaner_preview_preserves_the_pending_queue(browser, live, reload_page):
    """Диалог с предпросмотром Cleaner: сообщение очереди открывает «Что получит модель»; «Вернуться» — очередь на
    паузе со словами, сообщение остаётся в очереди, ход не уходит. Признак `cleaner` диалога и предпросмотр — подменой
    ответов в странице (сам Cleaner здесь не нужен)."""
    login = f"queue-cleaner-{int(reload_page)}"
    gate = f"go-cleaner-{int(reload_page)}"
    live.add_user(login)
    before = len(live.gw.chat_requests)
    live.gw.chat_hold = held_until(gate)
    fake = """(() => { const real = window.fetch;
      window.fetch = async (url, opts) => {
        const path = String(url);
        if (window.fakeCleaner && /\\/cleaner-preview$/.test(path)) {
          window.previews = (window.previews || 0) + 1;
          return new Response(JSON.stringify({ messages: [{ role: 'user', content: 'Второй' }], counts: {},
            deliverable: true, ticket: 't', destination: null }), { headers: { 'content-type': 'application/json' } });
        }
        const response = await real(url, opts);
        if (window.fakeCleaner && (!opts?.method || opts.method === 'GET') && /\\/api\\/chats\\/[0-9a-f]+$/.test(path.split('?')[0])
            && response.ok) {
          const data = await response.json();
          data.chat.cleaner = true;
          return new Response(JSON.stringify(data), { headers: { 'content-type': 'application/json' } });
        }
        return response; };
      return true; })()"""
    resume = "[...document.querySelectorAll('#code-queue > button')].find(b => b.textContent === 'Продолжить очередь')"
    back = ("[...document.querySelectorAll('#cleaner-preview-dialog button')]"
            ".find(b => b.textContent === 'Вернуться')")
    stored = f"JSON.parse(JSON.parse(sessionStorage.getItem('studio-chat-queue'))?.items?.[{CHAT}].text).items[0]"
    if reload_page:
        after = [("eval", "hide", "window.dispatchEvent(new Event('pagehide')); true"),
                 ("eval", "kept", f"[{stored}.text, {stored}.uncertain]"),
                 ("eval", "reload", "location.reload()"),
                 ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {USERS}.length === 2 && {ANSWERED}")]
    else:
        after = [("eval", "back", f"{back}.click(); true"), ("wait", f"{resume} && {ERROR}"), pause(500),
                 ("eval", "paused", f"[{QUEUED}, {ERROR}, {USERS}, window.previews]")]
    try:
        r = browser.drive(live.url + "/", [*start(login),
            ("eval", "fake", fake),
            ("type", "#chat-input", "Первый"), ("press", "Enter"), ("wait", RUNNING),
            ("type", "#chat-input", "Второй"), ("press", "Enter"), ("wait", f"{QUEUED}.length === 1"),
            ("eval", "on", "window.fakeCleaner = true"),
            release(gate),
            ("wait", "document.querySelector('#cleaner-preview-dialog[open]')"), *after])
    finally:
        live.gw.chat_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    words = "Сообщение из очереди не отправлено — «Продолжить очередь» снова покажет, что получит модель"
    if reload_page:
        assert v["kept"] == ["Второй", False]
    else:
        assert v["paused"] == [["Второй"], words, ["Первый"], 1]
    assert len(live.gw.chat_requests) == before + (2 if reload_page else 1)
    assert not problems(r), problems(r)


def test_uncertain_message_returns_to_the_queue_with_its_receipt(browser, live):
    """Продолжение восстановленной очереди повторяет неизвестный запрос с прежним идентификатором."""
    live.add_user("queue-receipt")
    before = len(live.gw.chat_requests)
    live.gw.chat_hold = held_until("go-receipt")
    cut = """(() => { const real = window.fetch; let once = true;
      window.fetch = async (url, opts) => {
        if (once && opts?.method === 'POST' && /\\/turns$/.test(String(url)) && String(opts.body).includes('"Второй"')) {
          once = false; window.cutId = JSON.parse(opts.body).request_id; throw new TypeError('Failed to fetch');
        }
        return real(url, opts); };
      return true; })()"""
    stored = f"JSON.parse(JSON.parse(sessionStorage.getItem('studio-chat-queue'))?.items?.[{CHAT}].text).items[0]"
    resume = "[...document.querySelectorAll('#code-queue > button')].find(b => b.textContent === 'Продолжить очередь')"
    sent_id = """(() => { const real = window.fetch;
      window.fetch = async (url, opts) => {
        if (opts?.method === 'POST' && /\\/turns$/.test(String(url))) window.sentId = JSON.parse(opts.body).request_id;
        return real(url, opts); };
      return true; })()"""
    try:
        r = browser.drive(live.url + "/", [*start("queue-receipt"),
            ("type", "#chat-input", "Первый"), ("press", "Enter"), ("wait", RUNNING),
            ("eval", "cut", cut),
            ("type", "#chat-input", "Второй"), ("press", "Enter"), ("wait", f"{QUEUED}.length === 1"),
            release("go-receipt"),
            ("wait", f"{ANSWERED} && {ERROR}.startsWith('Не удалось узнать')"),
            ("eval", "hide", "window.dispatchEvent(new Event('pagehide')); true"),
            ("eval", "draft", f"[{stored}.text, {stored}.id, window.cutId]"),
            ("eval", "reload", "location.reload()"),
            ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"
                     f" && {USERS}.length === 1 && {QUEUED}.length === 1 && {resume}"),
            ("eval", "spy", sent_id),
            ("eval", "resume", f"{resume}.click(); true"), ("wait", f"{USERS}.length === 2 && {ANSWERED}"),
            ("eval", "same", "window.sentId"),
            ("eval", "users", USERS)])
    finally:
        live.gw.chat_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["draft"] == ["Второй", v["same"], v["same"]] and v["same"]
    assert v["users"] == ["Первый", "Второй"] and len(live.gw.chat_requests) == before + 2
    assert not problems(r), problems(r)


def test_queue_receipt_and_draft_survive_a_reload_together(browser, live):
    """Принятый запрос, следующий элемент очереди и поле ввода восстанавливаются раздельно."""
    import state
    live.add_user("queue-twice")
    before = len(live.gw.chat_requests)
    released = lambda word: state.DB.execute("SELECT 1 FROM chats WHERE title = ?", (word,)).fetchone() is not None  # noqa: E731
    live.gw.chat_hold = lambda: (not released("go-twice-1")
                                 or ("Второй" in json.dumps(live.gw.chat_requests[-1], ensure_ascii=False)
                                     and not released("go-twice-2")))
    # POST «Второй» доходит до сервера, но страница видит обрыв; квитанции до закрытия страницы не узнать
    cut = """(() => { const real = window.fetch; let once = true;
      window.fetch = async (url, opts) => {
        const path = String(url);
        if (/\\/turns\\/[^/]+$/.test(path)) throw new TypeError('Failed to fetch');
        if (once && opts?.method === 'POST' && /\\/turns$/.test(path) && String(opts.body).includes('"Второй"')) {
          once = false; window.cutId = JSON.parse(opts.body).request_id;
          const r = await real(url, opts); r.body?.cancel(); window.cut = true; throw new TypeError('Failed to fetch');
        }
        return real(url, opts); };
      return true; })()"""
    stored = f"JSON.parse(JSON.parse(sessionStorage.getItem('studio-chat-queue'))?.items?.[{CHAT}].text).items"
    resume = "[...document.querySelectorAll('#code-queue > button')].find(b => b.textContent === 'Продолжить очередь')"
    saved = f"""(async () => (await {API}.api('GET', '/api/chats/' + {CHAT})).messages
      .filter(m => m.role === 'user').map(m => m.content))()"""
    try:
        r = browser.drive(live.url + "/", [*start("queue-twice"),
            ("eval", "cut", cut),
            ("type", "#chat-input", "Первый"), ("press", "Enter"), ("wait", RUNNING),
            ("type", "#chat-input", "Второй"), ("press", "Enter"), ("wait", f"{QUEUED}.length === 1"),
            ("type", "#chat-input", "Третий"), ("press", "Enter"), ("wait", f"{QUEUED}.length === 2"),
            ("type", "#chat-input", "Черновик"),
            release("go-twice-1"),
            ("wait", f"window.cut && {resume}"),
            ("eval", "hide", "window.dispatchEvent(new Event('pagehide')); true"),
            ("eval", "draft", f"[{stored}.map(i => i.text), {stored}[0].id === window.cutId]"),
            ("eval", "reload", "location.reload()"),
            ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"
                     f" && {USERS}.length === 2 && {FIELD} === 'Черновик' && {QUEUED}.length === 2 && {resume} && {RUNNING}"),
            ("eval", "resume", f"{resume}.click(); true"),
            release("go-twice-2"),
            ("wait", f"{QUEUED}.length === 0 && {ANSWERED}"),
            pause(1500),
            ("eval", "users", USERS), ("eval", "saved", saved), ("eval", "field", FIELD)])
    finally:
        live.gw.chat_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["draft"] == [["Второй", "Третий"], True]
    assert v["users"] == v["saved"] == ["Первый", "Второй", "Третий"] and v["field"] == "Черновик"
    assert len(live.gw.chat_requests) == before + 3
    assert not known_refusals(problems(r), 409), problems(r)


def test_queue_waits_for_the_pending_card(browser, live):                  # Review Focus 4: ждущая карточка
    live.add_user("queue-card")
    before = len(live.gw.chat_requests)
    live.gw.chat_script = [{"text": ["Уточню."], "tool_calls": [("ask_user", ASK)]}, ["Выбран красный."], ["Третий ответ."]]
    live.gw.chat_hold = held_until("go-card")
    try:
        r = browser.drive(live.url + "/", [*start("queue-card"),
            ("type", "#chat-input", "Нарисуй"), ("press", "Enter"), ("wait", RUNNING),
            ("type", "#chat-input", "Потом"), ("press", "Enter"), ("wait", f"{QUEUED}.length === 1"),
            release("go-card"),
            ("wait", f"{CARD} && !document.querySelector('#send').hidden"),
            pause(1500),
            ("eval", "waiting", f"[{QUEUED}, {USERS}.length, !!{CARD}]"),
            ("click", ".msg-pending-card .pending-option"),
            ("wait", f"{USERS}.length === 2 && {ANSWERED} && {QUEUED}.length === 0"
                     " && document.querySelector('#messages .msg.assistant:last-child .md')?.textContent.includes('Третий')"),
            ("eval", "after", USERS)])
    finally:
        live.gw.chat_hold = False
        live.gw.chat_script = []
    assert not r.get("failed"), r
    v = r["values"]
    assert v["waiting"] == [["Потом"], 1, True]
    assert v["after"] == ["Нарисуй", "Потом"] and len(live.gw.chat_requests) == before + 3
    assert not problems(r), problems(r)


def test_closed_page_preserves_the_queue_and_the_separate_draft(browser, live):
    live.add_user("queue-close")
    live.gw.chat_hold = held_until("go-close")
    try:
        r = browser.drive(live.url + "/", [*start("queue-close"),
            ("type", "#chat-input", "Первый"), ("press", "Enter"), ("wait", RUNNING),
            ("type", "#chat-input", "Вернётся"), ("press", "Enter"), ("wait", f"{QUEUED}.length === 1"),
            ("type", "#chat-input", "Набранное"),
            ("eval", "hide", "window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true })); true"),
            ("eval", "back", "window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));"
                             f" {FIELD}"),
            ("eval", "edit", "(() => { const f = document.querySelector('#chat-input'); f.value += '!';"
                             " f.dispatchEvent(new Event('input', { bubbles: true })); return true; })()"),
            ("eval", "kept", draft_of(CHAT)),
            ("eval", "id", CHAT),
            ("eval", "reload", "location.reload()"),
            ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"
                     f" && {USERS}.length === 1 && {FIELD}"),
            ("eval", "stored", draft_of(CHAT)), ("eval", "field", FIELD),
            release("go-close"),
            ("wait", f"{USERS}.length === 2 && {ANSWERED}"),
            ("eval", "users", USERS), ("eval", "queued", QUEUED)])
    finally:
        live.gw.chat_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["back"] == "Набранное" and v["kept"] == "Набранное!"
    assert v["stored"] == "Набранное!" == v["field"]
    assert v["users"] == ["Первый", "Вернётся"] and v["queued"] == []
    assert not problems(r), problems(r)


def test_locked_page_keeps_the_queue_out_of_the_drafts(browser, live):
    """Запирание удаляет очередь и не позволяет возврату из bfcache записать её в черновики."""
    live.add_user("queue-lock")
    live.gw.chat_hold = held_until("go-lock")
    hide = ("eval", "hide", "window.dispatchEvent(new Event('pagehide')); true")
    try:
        r = browser.drive(live.url + "/", [*start("queue-lock"),
            ("type", "#chat-input", "Первый"), ("press", "Enter"), ("wait", RUNNING),
            ("type", "#chat-input", "Тайное"), ("press", "Enter"), ("wait", f"{QUEUED}.length === 1"),
            ("eval", "lock", "document.dispatchEvent(new Event('studio-locked'));"
                             " document.documentElement.classList.add('shrouded'); true"),
            ("eval", "back", "window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }));"
                             " window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));"
                             f" [{QUEUED}, {draft_of(CHAT)}]"),
            hide, pause(100),
            ("eval", "locked", f"[{draft_of(CHAT)}, sessionStorage.getItem('studio-chat-queue')]"),
            ("eval", "unlock", "document.documentElement.classList.remove('shrouded'); document.dispatchEvent(new Event('studio-unlocked')); true"), pause(100),
            ("type", "#chat-input", "Открытое"), ("press", "Enter"), ("wait", f"{QUEUED}.length === 1"),
            hide,
            ("eval", "opened", f"JSON.parse(JSON.parse(sessionStorage.getItem('studio-chat-queue')).items[{CHAT}].text).items.map(i => i.text)"),
            release("go-lock"), ("wait", ANSWERED)])
    finally:
        live.gw.chat_hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["back"] == [[], None]
    assert v["locked"] == [None, None] and v["opened"] == ["Открытое"]
    assert not problems(r), problems(r)


def test_locked_page_keeps_the_field_out_of_the_drafts(browser, live):
    """Блокировка стирает черновики: ввод под ней (`typed`) и уход из диалога (`leave`) в хранилище не пишут; после
    отпирания (с <html> снят `shrouded`) черновик снова пишется."""
    live.add_user("drafts-lock")
    typed = """(() => { const f = document.querySelector('#chat-input'); f.value += '!';
      f.dispatchEvent(new Event('input', { bubbles: true })); return true; })()"""
    r = browser.drive(live.url + "/", [*start("drafts-lock"),
        ("type", "#chat-input", "Первый"), ("press", "Enter"), ("wait", ANSWERED),
        ("eval", "a", f"window.a = {CHAT}"),
        ("type", "#chat-input", "Тайное"), ("eval", "before", draft_of(CHAT)),
        ("eval", "lock", "document.dispatchEvent(new Event('studio-locked'));"
                         " document.documentElement.classList.add('shrouded'); true"),
        ("eval", "typed", typed), ("eval", "afterTyped", f"[{draft_of(CHAT)}, {FIELD}]"),
        ("eval", "leave", "location.hash = '#/chat'"), ("wait", "!document.querySelector('#messages .msg')"),
        ("eval", "afterLeave", f"[{draft_of('window.a')}, sessionStorage.getItem('studio-chat-drafts')]"),
        ("eval", "unlock", "document.documentElement.classList.remove('shrouded'); document.dispatchEvent(new Event('studio-unlocked')); true"), pause(100),
        ("eval", "back", "location.hash = '#/chat/' + window.a"),
        ("wait", "document.querySelector('#messages .msg.user .bubble')?.textContent === 'Первый'"),
        ("type", "#chat-input", "Открытое"), ("eval", "opened", draft_of("window.a"))])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["before"] == "Тайное"
    assert v["afterTyped"] == [None, "Тайное!"]
    assert v["afterLeave"] == [None, None]
    assert v["opened"] == "Открытое"
    assert not problems(r), problems(r)


def test_draft_stays_with_its_dialog(browser, live):
    live.add_user("drafts")
    def to(expr):
        return ("eval", "to", f"location.hash = '#/chat/' + {expr}")
    loaded = lambda word: ("wait", f"document.querySelector('#messages .msg.user .bubble')?.textContent === {word!r}")  # noqa: E731
    r = browser.drive(live.url + "/", [*start("drafts"),
        ("type", "#chat-input", "Диалог А"), ("press", "Enter"), ("wait", ANSWERED),
        ("eval", "a", f"window.a = {CHAT}"),
        ("click", "#chat-tab-add"), ("click", "#chat-new"),
        ("wait", "location.hash === '#/chat?new=1' && !document.querySelector('#messages .msg')"),
        ("type", "#chat-input", "Диалог Б"), ("press", "Enter"), ("wait", ANSWERED),
        ("eval", "b", f"window.b = {CHAT}"),
        to("window.a"), loaded("Диалог А"),
        ("type", "#chat-input", "Для А"),
        to("window.b"), loaded("Диалог Б"),
        ("eval", "in_b", FIELD),
        to("window.a"), loaded("Диалог А"),
        ("eval", "in_a", FIELD),
        ("click", "#chat-tab-add"), ("click", "#chat-new"),
        ("wait", "location.hash === '#/chat?new=1' && !document.querySelector('#messages .msg')"),
        ("type", "#chat-input", "Для нового"),
        to("window.a"), loaded("Диалог А"),
        ("eval", "fresh", "location.hash = '#/chat?new=1'"),
        ("wait", "!document.querySelector('#messages .msg')"),
        ("eval", "new", FIELD),
        to("window.a"), loaded("Диалог А"),
        ("eval", "id", CHAT),
        ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
        loaded("Диалог А"),
        ("eval", "reloaded", FIELD),
        ("press", "Enter"), ("wait", f"{USERS}.length === 2 && {ANSWERED}"),
        ("eval", "sent", f"[{draft_of(CHAT)}, {FIELD}]"),
        ("type", "#chat-input", "Ещё"),
        ("eval", "typed", draft_of(CHAT)),
        ("eval", "lock", "document.dispatchEvent(new Event('studio-locked')); true"),
        ("eval", "locked", draft_of(CHAT))])
    assert not r.get("failed"), r
    v = r["values"]
    assert [v["in_b"], v["in_a"]] == ["", "Для А"] and v["new"] == "Для нового"
    assert v["reloaded"] == "Для А" and v["sent"] == [None, ""]
    assert v["typed"] == "Ещё" and v["locked"] is None
    assert not problems(r), problems(r)


NAV = "document.querySelector('.chat-history .code-message-nav')"
#: свои сообщения и ответы — левее стрелок: последнее сообщение не лежит под ними
CLEAR = f"""(() => {{ const nav = {NAV}.querySelector('button').getBoundingClientRect();
  return [...document.querySelectorAll('#messages .msg')].every(m => m.getBoundingClientRect().right <= nav.left + 0.5); }})()"""
AT_TOP = """(() => { const top = document.querySelector('#messages').getBoundingClientRect().top;
  const u = [...document.querySelectorAll('#messages .msg.user')].find(m => Math.abs(m.getBoundingClientRect().top - top) < 3);
  return u ? u.querySelector('.bubble').textContent : null; })()"""


@pytest.mark.parametrize("width", [320, 1280])
def test_arrows_expand_all_and_fork_button(browser, live, width):
    login = f"arrows-{width}"
    live.add_user(login)
    mobile = width == 320
    long = "".join(f"Строка ответа {i}.\n\n" for i in range(30))
    live.gw.chat_script = [[f"Ответ {n}.\n\n{long}"] for n in (1, 2, 3)]
    turns = [step for n in (1, 2, 3) for step in (
        ("type", "#chat-input", f"Вопрос {n}"), ("press", "Enter"), ("wait", f"{USERS}.length === {n} && {ANSWERED}"))]
    try:
        r = browser.drive(live.url + "/", [*start(login, mobile), *turns,
            ("wait", f"{NAV} && !{NAV}.hidden"),
            ("eval", "ids", f"[...{NAV}.querySelectorAll('button')].map(b => b.id)"),
            ("eval", "clear", CLEAR), ("eval", "fits", NO_OVERFLOW),
            ("click", "#chat-message-up"), ("wait", f"{AT_TOP} === 'Вопрос 3'"),
            ("eval", "up", AT_TOP),
            ("eval", "old", f"window.oldChat = {CHAT}"),
            ("eval", "fork_menu", """document.querySelectorAll('#messages .msg.user')[1]
                .dispatchEvent(new MouseEvent('contextmenu', {bubbles:true, cancelable:true}))"""),
            ("click", "#msg-menu .msg-fork"),
            ("wait", f"{CHAT} && {CHAT} !== window.oldChat && {USERS}.length === 1 && {FIELD} === 'Вопрос 2'"),
            ("eval", "forked", f"[{USERS}, {FIELD}, {ERROR}]"),
            # текст ветки (openWith) — и в черновике: возврат из bfcache его не стирает
            ("eval", "bfcache", "window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }));"
                                " window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }));"
                                f" {FIELD}")],
            width=width, mobile=mobile)
    finally:
        live.gw.chat_script = []
    assert not r.get("failed"), r
    v = r["values"]
    assert v["ids"] == ["chat-find", "chat-read", "chat-message-up", "chat-toggle-steps", "chat-message-down"]
    assert v["up"] == "Вопрос 3" and v["clear"] is True and v["fits"] is True
    assert v["forked"] == [["Вопрос 1"], "Вопрос 2", ""] and v["bfcache"] == "Вопрос 2"
    assert not problems(r), problems(r)


@pytest.mark.parametrize("change", ["delete", "switch"])
def test_fork_menu_ignores_a_message_that_left_the_dialog(browser, live, change):
    login = f"stale-fork-{change}"
    live.add_user(login)
    if change == "delete":
        update = f"""(async () => {{
          const id = document.querySelector('#messages .msg.user').dataset.id;
          await {API}.api('DELETE', '/api/chats/' + {CHAT} + '/turns/' + id);
          window.dispatchEvent(new Event('focus'));
        }})()"""
    else:
        update = "location.hash = '#/chat?new=1'"
    r = browser.drive(live.url + "/", [*start(login),
        ("type", "#chat-input", "Исходное сообщение"), ("press", "Enter"), ("wait", ANSWERED), ("idle",),
        ("eval", "fork_menu", """document.querySelector('#messages .msg.user')
            .dispatchEvent(new MouseEvent('contextmenu', {bubbles:true, cancelable:true}))"""),
        ("eval", "update", update), ("wait", "!document.querySelector('#messages .msg.user')"),
        ("click", "#msg-menu .msg-fork"), ("wait", "!document.querySelector('#msg-menu:popover-open')")])
    assert not r.get("failed"), r
    assert not any(path.endswith("/fork") for path in r["sent"])
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_hidden_steps_leave_project_comments_visible_for_new_turns(browser, live, width):
    login = f"hide-steps-{width}"
    live.add_user(login)
    plan = json.dumps({"items": [{"text": "Проверить", "status": "done"}]}, ensure_ascii=False)
    live.gw.chat_script = [step for answer in ("Готово.", "Проверено.") for step in (
        {"reasoning": ["Проверяю план."], "tool_calls": [("todo_write", plan)]}, {"text": [answer]})]
    steps = "document.querySelectorAll('#messages :is(details.web-steps, details.think)')"
    visible = "[...document.querySelectorAll('#messages :is(.web-steps, .web-badge, .think-box, .assistant .md)')]"
    toggle = ("click", "#chat-toggle-steps")
    try:
        r = browser.drive(live.url + "/", [*start(login, width == 320),
            ("type", "#chat-input", "Выполни план"), ("press", "Enter"),
            ("wait", f"{ANSWERED} && {steps}.length === 2"),
            toggle, ("wait", f"[...{steps}].every(step => step.open)"),
            toggle, ("wait", f"[...{steps}].every(step => !step.open)"),
            ("eval", "hide_label", "document.querySelector('#chat-toggle-steps').getAttribute('aria-label')"),
            toggle, ("eval", "first", f"{visible}.filter(el => el.checkVisibility()).map(el => el.textContent.trim())"),
            ("type", "#chat-input", "Повтори проверку"), ("press", "Enter"),
            ("wait", f"{ANSWERED} && {steps}.length === 4"),
            ("eval", "both", f"{visible}.filter(el => el.checkVisibility()).map(el => el.textContent.trim())"),
            toggle, ("wait", f"[...{steps}].every(step => step.open && step.checkVisibility())"),
            ("eval", "fits", NO_OVERFLOW)], width=width, mobile=width == 320)
    finally:
        live.gw.chat_script = []
    assert not r.get("failed"), r
    v = r["values"]
    assert v["hide_label"] == "Скрыть все шаги"
    assert v["first"] == ["Готово."] and v["both"] == ["Готово.", "Проверено."]
    assert v["fits"] is True
    assert not problems(r), problems(r)


def file_js(name: str, mime: str) -> str:
    if name.endswith(".png"):
        return f"new File([Uint8Array.from(atob({PHOTO!r}), c => c.charCodeAt(0))], {name!r}, {{ type: {mime!r} }})"
    return f"new File(['line of {name}\\n'], {name!r}, {{ type: {mime!r} }})"


def transfer(*files) -> str:
    return ("(() => { const dt = new DataTransfer(); for (const f of [" + ", ".join(file_js(*f) for f in files)
            + "]) dt.items.add(f); return dt; })()")


def test_pasted_and_dropped_files_become_attachments(browser, live):
    live.add_user("paste")
    chips = ("[...document.querySelectorAll('#composer .att-chip')]"
             ".map(n => n.querySelector('img')?.alt || n.querySelector('.att-name')?.textContent)")
    r = browser.drive(live.url + "/", [*start("paste"),
        ("eval", "pasted", f"""(() => {{ const ev = new ClipboardEvent('paste', {{ clipboardData: {transfer(("p.png", "image/png"))},
          bubbles: true, cancelable: true }}); document.querySelector('#chat-input').dispatchEvent(ev); return ev.defaultPrevented; }})()"""),
        ("eval", "over", f"""(() => {{ const ev = new DragEvent('dragover', {{ dataTransfer: {transfer(("notes.txt", "text/plain"))},
          bubbles: true, cancelable: true }}); document.querySelector('#composer').dispatchEvent(ev); return ev.defaultPrevented; }})()"""),
        ("eval", "dropped", f"""(() => {{ const ev = new DragEvent('drop', {{ dataTransfer: {transfer(("notes.txt", "text/plain"))},
          bubbles: true, cancelable: true }}); document.querySelector('#composer').dispatchEvent(ev); return ev.defaultPrevented; }})()"""),
        ("wait", f"{chips}.length === 2"),
        ("eval", "chips", chips),
        ("eval", "bad", f"""(() => {{ const ev = new DragEvent('drop', {{ dataTransfer: {transfer(("tool.exe", "application/x-msdownload"))},
          bubbles: true, cancelable: true }}); document.querySelector('#composer').dispatchEvent(ev); return true; }})()"""),
        ("wait", "document.querySelector('#composer .att-chip.bad')"),
        ("eval", "unfit", "document.querySelector('#composer .att-chip.bad .att-state').textContent"),
        ("eval", "text_paste", """(() => { const dt = new DataTransfer(); dt.setData('text/plain', 'просто текст');
          dt.items.add(new File(['image data'], 'excel.png', { type: 'image/png' }));
          const field = document.querySelector('#chat-input'); field.focus();
          const ev = new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true });
          field.dispatchEvent(ev);
          if (!ev.defaultPrevented) document.execCommand('insertText', false, dt.getData('text/plain'));
          return [ev.defaultPrevented, field.value]; })()"""),
        ("eval", "count", "document.querySelectorAll('#composer .att-chip').length"),
        # Ветка возвращает оба файла в поле. Проверяем и содержимое запроса после повторной отправки.
        ("click", "#composer .att-chip.bad .att-remove"), ("wait", "!document.querySelector('#composer .att-chip.bad')"),
        ("click", "#send"), ("wait", ANSWERED),
        ("eval", "sent", "[...document.querySelectorAll('#messages .msg.user .att')].map(a => a.textContent.includes('notes.txt')"
                         " || !!a.querySelector('img'))"),
        ("eval", "old", f"window.oldChat = {CHAT}"),
        ("eval", "fork_menu", """document.querySelector('#messages .msg.user')
            .dispatchEvent(new MouseEvent('contextmenu', {bubbles:true, cancelable:true}))"""),
        ("click", "#msg-menu .msg-fork"),
        ("wait", f"{CHAT} !== window.oldChat && {FIELD} === 'просто текст' && {chips}.length === 2"),
        ("eval", "forked", f"[{ERROR}, document.querySelectorAll('#messages .msg').length, {chips}]"),
        ("click", "#send"), ("wait", ANSWERED)])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["pasted"] is True and v["over"] is True and v["dropped"] is True
    assert v["chips"] == ["p.png", "notes.txt"]
    # слова — как у скрепки (test_ui_browser: «02:F11»), с заглавной буквы чипа
    assert v["unfit"] == "Поддерживаются PDF, DOCX, XLSX, PPTX, EPUB, FB2, EML, MSG, текстовые файлы и код, фото PNG, JPEG, WebP"
    assert v["text_paste"] == [False, "просто текст"] and v["count"] == 3
    assert v["sent"] == [True, True]
    assert v["forked"] == ["", 0, ["p.png", "notes.txt"]]
    sent = live.gw.chat_requests[-1]["messages"][-1]["content"]
    assert any(p.get("type") == "image_url" for p in sent) and any("line of notes.txt" in p.get("text", "") for p in sent)
    assert not problems(r), problems(r)


def test_delayed_first_role_cannot_redirect_a_turn(browser, live):
    from test_ui_chat_roles import MENU_OPEN, pick

    live.add_user("late-role")
    intercept = """(() => {
      const send = window.fetch;
      window.attempts = [];
      window.fetch = async (target, options) => {
        const path = String(target);
        if (options?.method === 'POST' && path.endsWith('/turns')) window.attempts.push(path);
        const result = await send(target, options);
        if (options?.method === 'PATCH' && path.includes('/api/chats/') && options.body.includes('role_id')) {
          window.originChat = location.hash;
          await new Promise(done => {window.releaseRole = done;});
        }
        return result;
      };
      return true;
    })()"""
    r = browser.drive(live.url + "/", [*start("late-role"),
        ("type", "#chat-input", "Existing"), ("press", "Enter"), ("wait", ANSWERED),
        ("eval", "other", "window.other = location.hash"),
        ("eval", "new", "location.hash = '#/chat?new=1'"),
        ("wait", "!document.querySelector('#messages .msg')"),
        ("click", "#role-chip"),
        ("wait", f"{MENU_OPEN} && document.querySelectorAll('#role-menu .role-option').length"),
        pick("Юрист"), ("wait", "document.querySelector('#role-chip').textContent === 'Юрист'"),
        ("eval", "slow", intercept),
        ("type", "#chat-input", "First message"), ("press", "Enter"), ("wait", "!!window.releaseRole"),
        ("eval", "switch", "location.hash = window.other"), ("wait", ANSWERED),
        ("eval", "release", "window.releaseRole(); true"),
        ("type", "#chat-input", "First message"), ("wait", "!document.querySelector('#send').disabled"),
        ("eval", "kept", FIELD), ("eval", "back", "location.hash = window.originChat"),
        ("wait", f"{FIELD} === 'First message' && !document.querySelector('#messages .msg')"),
        ("eval", "attempts", "window.attempts")])
    assert not r.get("failed"), r
    assert r["values"]["kept"] == "First message" and r["values"]["attempts"] == []
    assert not problems(r), problems(r)


def test_quick_search_and_reading_preserve_input(browser, live):
    live.add_user("quick-reading")
    result = browser.drive(live.url + "/", [*start("quick-reading", True),
        ("eval", "font", "[...document.querySelectorAll('.quick-filter .input, .chat-quick-action')]"
                         ".filter(n=>n.getClientRects().length).map(n=>getComputedStyle(n).fontSize)"),
        ("type", ".quick-filter input", "разворот"),
        ("eval", "matches", "[...document.querySelectorAll('.chat-quick-group:not([hidden]) button:not([hidden])')]"
                            ".map(n=>n.dataset.quickAction)"),
        ("type", "#chat-input", "Example"), ("click", "#send"), ("wait", ANSWERED),
        ("type", "#chat-input", "Draft message"), ("click", "#chat-read"),
        ("wait", "!!document.querySelector('.project-conversation.reading')"),
        ("eval", "backReachable", """(() => {
          const button = document.querySelector('.reading-bar button');
          const {x, y, width, height} = button.getBoundingClientRect();
          return button.contains(document.elementFromPoint(x + width / 2, y + height / 2));
        })()"""),
        ("click", ".reading-bar button"), ("eval", "text", FIELD)], width=440, height=956, mobile=True, touch=True)
    assert not result.get("failed"), result
    assert result["values"]["backReachable"] and len(set(result["values"]["font"])) == 1, result["values"]
    assert result["values"]["matches"] == ["pdf-tool-spread"] and result["values"]["text"] == "Draft message"
    assert not problems(result), problems(result)
