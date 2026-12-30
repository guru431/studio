"""Рабочие записи из настроек и быстрых действий, включая управление на сенсорном экране."""
import pytest

from scans import photo
from test_ui_browser import API, READY, add_gateway, browser, go, live, open_new_chat, problems, put_files, set_value, signin
from test_ui_webkit import iphone, webkit

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]

FITS = """(() => {
  const box = document.querySelector('#work-notes .dialog-content');
  return box.scrollWidth <= box.clientWidth + 1 && [...box.querySelectorAll('button')].every(b =>
    b.scrollWidth <= b.clientWidth + 2 && b.scrollHeight <= b.clientHeight + 2);
})()"""


def assert_fits(page):
    overflow = page.locator("#work-notes .dialog-content").evaluate("""box => {
      const failures = box.scrollWidth > box.clientWidth + 1 ? ['dialog'] : [];
      for (const el of box.querySelectorAll('button')) {
        const rect = el.getBoundingClientRect();
        if (!rect.height) continue;
        const range = document.createRange();
        range.selectNodeContents(el);
        for (const text of range.getClientRects()) {
          if (text.top < rect.top - 1 || text.bottom > rect.bottom + 1 ||
              text.left < rect.left - 1 || text.right > rect.right + 1) failures.push(el.textContent);
        }
      }
      return failures;
    }""")
    assert not overflow, overflow


@pytest.mark.parametrize("width", [320, 1280])
def test_trip_in_chat(browser, live, width):
    login = f"work-{width}"
    live.add_user(login)
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), *open_new_chat(width < 760),
        ("wait", "document.querySelector('[data-quick-action=work-trip]')"),
        ("click", "[data-quick-action=work-trip]"), ("wait", "document.querySelector('#work-title')"),
        set_value("#work-title", "Встреча в Казани"), set_value("#work-place", "Казань"),
        ("eval", "fits", FITS), ("click", "#work-save"),
        ("wait", "document.querySelector('#work-propose')"), ("eval", "brief", FITS),
        ("click", "#work-propose"), ("wait", "document.querySelector('#work-steps .work-card')"),
        ("eval", "count", "document.querySelectorAll('#work-steps .work-card').length"),
        ("eval", "proposed", FITS), ("click", "#work-save"),
        ("wait", "document.querySelector('#work-edit')"),
        ("eval", "closed", "document.querySelector('#work-notes .dialog-close').click()"),
        ("click", "[data-quick-action=handwriting]"),
        ("wait", "document.querySelector('#ocr-quick-result')?.textContent.includes('числа')"),
        put_files("#ocr-add input", [("page.png", photo("PNG"))]),
        ("wait", "document.querySelector('#ocr-note')"), ("click", "#ocr-note"),
        ("wait", "document.querySelector('#work-text')?.value.includes('Страница 1')"),
        ("eval", "scan", FITS)],
        width=width, mobile=width < 760)
    assert not result.get("failed"), result
    assert result["values"]["count"] == 2
    assert all(result["values"][key] for key in ("fits", "brief", "proposed", "scan")), result["values"]
    assert not problems(result), result.get("log")


def test_notification_targets_record_and_prepares_draft_without_sending(browser, live):
    login = "work-alert"
    live.add_user(login)
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), *go("settings/chat"),
        ("wait", "document.querySelector('#work-open')"),
        ("eval", "alert", f"""(async () => {{
          const m = {API};
          const base = '/api/knowledge/work/items';
          await m.api('POST', base, {{note: {{kind:'task', title:'Check contract', place:'Port', status:'active'}}}});
          const event = await m.api('POST', base, {{note: {{kind:'trip', title:'Board meeting', place:'Port', status:'active'}}}});
          const jobs = 'chat?new=1&work=1&item=' + event.id;
          navigator.serviceWorker.dispatchEvent(new MessageEvent('message', {{data: {{jobs}}}}));
          return jobs;
        }})()"""),
        ("wait", "document.querySelector('#work-result')?.textContent.includes('Check contract')"),
        ("click", "#work-result > button"),
        ("wait", "document.querySelector('#chat-input')?.value.includes('Check contract')"),
        ("eval", "message", "document.querySelector('#chat-input').value"),
        ("eval", "sent", "!!document.querySelector('#messages .msg')")], width=1280)
    assert not result.get("failed"), result
    assert "Board meeting" in result["values"]["message"] and not result["values"]["sent"]
    assert not problems(result), result.get("log")


@pytest.mark.parametrize("iphone", [(320, 740), (1280, 800)], indirect=True)
def test_touch_notes_and_versions(iphone):
    page, _ = iphone
    page.goto(page.url.split('/#')[0] + "/#/settings/chat")
    page.locator("#work-open").tap()
    page.locator("#work-new").tap()
    page.locator("#work-title").fill("Протокол " + "длинный" * 20)
    page.locator("#work-text").fill("Редакция первая")
    assert_fits(page)
    page.locator("#work-save").tap()
    page.locator("#work-edit").tap()
    page.locator("#work-text").fill("Редакция вторая")
    page.locator("#work-save").tap()
    page.locator("#work-notes").get_by_role("button", name="Сравнить версии").tap()
    page.locator("#work-notes").get_by_text("Редакция первая", exact=False).wait_for()
    assert_fits(page)
    page.locator("#work-notes .dialog-close").tap()
    page.locator("#work-notes").wait_for(state="detached")
