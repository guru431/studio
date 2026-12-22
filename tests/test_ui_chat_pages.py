"""Подгрузка ранних ходов при обновлении ленты и переключении вкладок."""
from contextlib import closing
from pathlib import Path

import httpx
import pytest

import db
from browser import CHROMIUM_ARGS, document_errors, find_browser, run_playwright
from conftest import T0
from test_ui_browser import READY, live, problems, signin

pw = pytest.importorskip("playwright.sync_api")
pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]


def append(conn, cid, start, end):
    conn.executemany("INSERT INTO messages(id, chat_id, role, content, status, via, model, created)"
                     " VALUES (?, ?, ?, ?, 'done', 'server', 'local-gemma-abl', ?)",
                     ((f"{cid}-{i}", cid, "assistant" if i % 2 else "user", f"Message {i}", T0)
                      for i in range(start, end)))


def test_search_earlier_keeps_totals_and_sources(browser, live):
    with closing(db.connect(live.db_path)) as conn:
        conn.execute("INSERT INTO chats(id,user_id,connection_id,model,created,updated)"
                     " SELECT 'pages-counts', user_id, id, 'local-gemma-abl', ?, ? FROM connections LIMIT 1", (T0, T0))
        append(conn, "pages-counts", 0, 76)
        conn.execute("UPDATE messages SET usage = ? WHERE chat_id = 'pages-counts' AND role = 'assistant'",
                     ('{"in":3,"out":2}',))
        conn.execute("UPDATE messages SET tools = ? WHERE id = 'pages-counts-1'",
                     ('[{"kind":"search","query":"first","text":"private"}]',))

    def totals(name):
        return [("click", "#ctx-meter"), ("wait", "document.querySelector('#chat-context-dialog[open]')"),
                ("eval", name, """[...document.querySelectorAll('#chat-context-dialog dd')]
                  .filter(n => ['messages','total_in','total_out'].includes(n.dataset.row)).map(n => n.textContent)"""),
                ("click", "#chat-context-dialog .dialog-close")]

    r = browser.drive(live.url + "/", [*signin(), ("wait", READY),
        ("eval", "chat", "location.hash = '#/chat/pages-counts'"),
        ("wait", "document.querySelectorAll('#messages .msg').length === 12 && !document.querySelector('#ctx-meter').hidden"),
        ("wait", "document.querySelector('#chat-sources .code-changed-count').textContent === '1'"),
        *totals("counts"), ("eval", "start", "document.querySelector('#messages').scrollTop = 0"),
        ("click", "#chat-more"), ("wait", "document.querySelectorAll('#messages .msg').length === 42"),
        *totals("partial"),
        ("click", "#chat-find"), ("type", "#chat-find-input", "Message 0"),
        ("wait", "!document.querySelector('#chat-find-earlier').hidden"), ("click", "#chat-find-earlier"),
        ("wait", "document.querySelector('#chat-find-count').textContent === '1 из 1'"),
        ("eval", "complete", "document.querySelectorAll('#messages .msg').length")])
    assert not r.get("failed") and not problems(r), r
    assert r["values"]["counts"] == r["values"]["partial"] == ["76", "114", "76"]
    assert r["values"]["complete"] == 76


@pytest.mark.parametrize("engine", ["chromium", "webkit"])
@pytest.mark.parametrize("width", [320, 1280])
def test_load_earlier_during_refresh_and_switch(live, engine, width):
    login = f"pages-{engine}-{width}"
    uid = live.add_user(login)
    a, b = f"long-{uid}", f"other-{uid}"
    with closing(db.connect(live.db_path)) as conn:
        for cid, size in [(a, 74), (b, 2)]:
            conn.execute("INSERT INTO chats(id,user_id,title,created,updated,project_id) VALUES (?,?,?,?,?,?)",
                         (cid, uid, cid, T0, T0, f"inbox-{uid}"))
            append(conn, cid, 0, size)
    signed = httpx.post(live.url + "/login", data={"login": login, "password": "password-123"})
    assert signed.status_code == 303
    cookie = "; ".join(f"{key}={value}" for key, value in signed.cookies.items())
    touch = width == 320
    with run_playwright(pw) as driver:
        if engine == "webkit" and not Path(driver.webkit.executable_path).is_file():
            pytest.skip("нет WebKit: .venv/Scripts/python -m playwright install webkit")
        browser = (driver.chromium.launch(executable_path=find_browser(), args=CHROMIUM_ARGS)
                   if engine == "chromium" else driver.webkit.launch())
        page = browser.new_page(viewport={"width": width, "height": 720}, is_mobile=touch, has_touch=touch,
                                extra_http_headers={"Cookie": cookie})
        page.set_default_timeout(10000)
        errors = document_errors(page)
        page.add_init_script("""const real = window.fetch;
          window.fetch = async (...args) => {
            const response = await real(...args);
            if (window.holdEarlier && String(args[0]).includes('before=')) {
              await new Promise(resolve => { window.releasePage = resolve; });
            }
            return response;
          };""")
        page.goto(f"{live.url}/#/chat/{a}")
        messages = page.locator('#messages .msg[data-id]')
        pw.expect(messages).to_have_count(12)
        more = page.locator('#chat-more')
        scroll = page.locator('#messages')
        first = page.locator(f'.msg[data-id="{a}-62"]')
        scroll.evaluate('s => s.scrollTop = 0')
        pw.expect(more).to_be_in_viewport()
        geometry = more.evaluate("""node => {
            const { x, y, width, height } = node.getBoundingClientRect();
            // На телефоне прозрачная область касания ::after намеренно выше кнопки.
            const range = document.createRange();
            range.selectNodeContents(node);
            const r = range.getBoundingClientRect();
            return {text: node.textContent.trim(), fits: r.left >= x && r.right <= x + width &&
              r.top >= y && r.bottom <= y + height, hit: [3, width / 2, width - 3].map(dx =>
                document.elementFromPoint(x + dx, y + height / 2)?.id)};
        }""")
        assert geometry["text"] and geometry["fits"], str(geometry)
        assert geometry["hit"] == ["chat-more"] * 3, str(geometry)
        page.evaluate("window.holdEarlier = true")
        (more.tap if touch else more.click)()
        page.wait_for_function("() => !!window.releasePage")
        with closing(db.connect(live.db_path)) as conn:
            append(conn, a, 74, 76)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        pw.expect(messages).to_have_count(14)
        top = first.bounding_box()["y"]
        page.evaluate("window.holdEarlier = false; window.releasePage()")
        pw.expect(messages).to_have_count(44)
        assert abs(first.bounding_box()["y"] - top) <= 2
        for count in (74, 76):
            scroll.evaluate('s => s.scrollTop = 0')
            (more.tap if touch else more.click)()
            pw.expect(messages).to_have_count(count)
        assert more.is_hidden()
        assert messages.evaluate_all("nodes => nodes.map(n => n.dataset.id)") == [f"{a}-{i}" for i in range(76)]
        page.evaluate("id => location.hash = '#/chat/' + id", b)
        pw.expect(messages).to_have_count(2)
        tab = page.locator(f'#chat-tabbar [data-chat="{a}"]')
        tab.click()
        pw.expect(messages).to_have_count(12)
        scroll.evaluate('s => s.scrollTop = 0')
        page.evaluate("window.holdEarlier = true; window.releasePage = null")
        more.click()
        page.wait_for_function("() => !!window.releasePage")
        page.locator(f'#chat-tabbar [data-chat="{b}"]').click()
        pw.expect(messages).to_have_count(2)
        page.evaluate("window.releasePage()")
        pw.expect(messages.last).to_have_attribute("data-id", f"{b}-1")
        assert more.is_hidden() and not errors
        browser.close()
