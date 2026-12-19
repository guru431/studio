"""Глоссарий и тон перевода на странице (идея 05:I7): «Настройки → Перевод», блок `#translate-glossary` — строка без
«=» отказывается словами до запроса, сохранённые пары и тон приходят с сервера обратно в поле."""
import pytest

from test_ui_browser import NO_OVERFLOW, READY, add_gateway, browser, go, live, problems, set_value, signin  # noqa: F401

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]


def test_early_save_waits_for_the_untouched_field(browser, live):
    live.add_user("early-glossary")
    delay = """(() => { const send = window.fetch;
      window.fetch = async (url, opts) => {
        if (String(url).endsWith('/api/translate/glossary')) {
          if (opts.method === 'GET') {
            await new Promise(resolve => { window.release = resolve; });
            return Response.json({tone: 'formal', glossary: []});
          }
          window.sent = JSON.parse(opts.body);
        }
        return send(url, opts);
      }; })()"""
    r = browser.drive(live.url + "/", [*signin("early-glossary"), ("wait", READY),
        ("eval", "delay", delay), *go("settings/translate"), ("wait", "window.release"),
        set_value("#translate-glossary-terms", "North = Север"), ("click", "#translate-glossary-save"),
        ("eval", "get", "window.release(); true"),
        ("wait", "document.querySelector('#translate-glossary-status').classList.contains('ok')"),
        ("eval", "sent", "window.sent")], width=320, mobile=True)
    assert not r.get("failed"), r
    assert r["values"]["sent"] == {"tone": "formal", "glossary": [{"term": "North", "translation": "Север"}]}


def test_late_glossary_replies_preserve_newer_input(browser, live):
    live.add_user("late-glossary")
    delay = """(() => { const send = window.fetch;
      window.fetch = async (url, opts) => {
        const response = await send(url, opts);
        if (String(url).endsWith('/api/translate/glossary')) {
          await new Promise(resolve => { window.release = resolve; });
          window.release = null;
        }
        return response;
      }; })()"""
    r = browser.drive(live.url + "/", [*signin("late-glossary"), ("wait", READY),
        ("eval", "delay", delay), *go("settings/translate"), ("wait", "window.release"),
        set_value("#translate-tone", "formal"), set_value("#translate-glossary-terms", "North = Север"),
        ("eval", "get", "window.release(); true"), ("wait", "!window.release"),
        ("click", "#translate-glossary-save"), ("wait", "window.release"),
        set_value("#translate-tone", "plain"), set_value("#translate-glossary-terms", "North = Север\nSouth = Юг"),
        ("eval", "put", "window.release(); true"),
        ("wait", "!document.querySelector('#translate-glossary-save').disabled"),
        ("eval", "state", """[document.querySelector('#translate-tone').value,
          document.querySelector('#translate-glossary-terms').value,
          document.querySelector('#translate-glossary-status').textContent]""")], width=393, mobile=True)
    assert not r.get("failed"), r
    assert r["values"]["state"] == ["plain", "North = Север\nSouth = Юг", "Остались несохранённые изменения"]


@pytest.mark.parametrize("width", [320, 1280])
def test_glossary_and_tone_are_saved_from_settings(browser, live, width):
    login = f"glossary-{width}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), *go("settings/translate"),
        ("wait", "document.querySelector('#translate-glossary-terms')"),
        set_value("#translate-glossary-terms", "Acme Corp"), ("click", "#translate-glossary-save"),
        ("wait", "document.querySelector('#translate-glossary-status').classList.contains('error')"),
        ("eval", "refused", "document.querySelector('#translate-glossary-status').textContent"),
        set_value("#translate-tone", "formal"),
        set_value("#translate-glossary-terms", "Acme  Corp → АО «Акме»\n\nдоговор=agreement"),
        ("click", "#translate-glossary-save"),
        ("wait", "document.querySelector('#translate-glossary-status').classList.contains('ok')"),
        ("eval", "shown", "document.querySelector('#translate-glossary-terms').value"),
        ("eval", "saved", """(async () => (await (await import('/static/js/api.js')).api('GET',
          '/api/translate/glossary')))()"""),
        ("eval", "fits", NO_OVERFLOW)], width=width, mobile=width < 1000)
    assert not r.get("failed"), r
    assert "1" in r["values"]["refused"]
    assert r["values"]["shown"] == "Acme Corp = АО «Акме»\nдоговор = agreement"
    saved = r["values"]["saved"]
    assert saved["tone"] == "formal" and [p["term"] for p in saved["glossary"]] == ["Acme Corp", "договор"]
    assert r["values"]["fits"] is True
    assert not problems(r), r.get("log")
