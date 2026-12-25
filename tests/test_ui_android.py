"""Панель телефона и чат по настоящему каналу к изолированному Android-профилю."""
import hashlib
import json

import pytest

import agent_release
import studio_cli
from fake_bridge import pid
from test_ui_browser import (DONE_TEXT, GATEWAY_URL, READY, TURN_DONE, browser, code_machine,
                             code_online, code_open, code_requests, code_send, go, live, live_sql, problems, signin)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]


@pytest.mark.parametrize("width", [320, 1280])
def test_settings_shows_published_android_installer(browser, live, monkeypatch, tmp_path, width):
    apk = tmp_path / "studio-agent-android.apk"
    apk.write_bytes(b"android installer fixture")
    apk.with_suffix(".json").write_text(json.dumps({
        "package": "studio.agent.android", "version": "0.1.0", "version_code": 1, "min_api": 30,
        "size": apk.stat().st_size, "sha256": hashlib.sha256(apk.read_bytes()).hexdigest(),
        "certificate_sha256": "1" * 64, "revision": "2" * 40,
    }), encoding="utf-8")
    monkeypatch.setattr(agent_release, "APK", apk)
    login = f"android-settings-{width}"
    live.add_user(login)
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("settings"),
        ("wait", "document.querySelector('.settings #agent-download-android')"),
        ("eval", "link", """(() => {
          const windows = document.querySelector('.settings #agent-download');
          const android = document.querySelector('.settings #agent-download-android');
          return [android.parentElement === windows.parentElement, android.offsetWidth > 0,
            android.getAttribute('href'), android.getAttribute('download'), android.textContent.trim()];
        })()"""),
        ("eval", "fits", "document.documentElement.scrollWidth <= innerWidth")], width=width, mobile=width == 320)
    assert not result.get("failed"), result
    assert result["values"]["link"] == [True, True, "/api/agent/download?platform=android", "studio-agent-android.apk",
                                         "Скачать для Android (.apk)"]
    assert result["values"]["fits"] is True


@pytest.mark.parametrize("width", [320, 1280])
@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_phone_panel_and_chat(browser, live, width, language, theme):
    login = f"android-{width}-{language}-{theme}"
    live.add_user(login, theme=theme)
    settings = studio_cli.Config(api_url=GATEWAY_URL).model_dump_json(exclude={"enabled"})
    live_sql(live, "INSERT OR REPLACE INTO studio_cli VALUES(1,1,"
             " (SELECT id FROM access_groups WHERE system_key='studio_cli'),?,NULL)", (settings,))
    live_sql(live, "INSERT INTO access_group_members SELECT g.id, u.id FROM access_groups g, users u"
             " WHERE g.system_key='studio_cli' AND u.login=?", (login,))
    machine = code_machine()
    machine.platform = "android"
    machine.pin_timeout = machine.passive_requests = True
    machine.script = [{"k": "text", "text": DONE_TEXT}, {"k": "done", "status": "done"}]
    aid, server = code_online(live, login, machine, name="Android " + "A" * 50)
    try:
        result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_open(aid),
            ("wait", "document.querySelector('.code-agent-platform[aria-label=Android]')"),
            ("click", ".code-agent-info"), ("wait", "document.querySelector('#code-phone')?.textContent.includes('72%')"),
            ("click", "#code-phone .row button:nth-child(2)"),
            ("wait", "document.querySelector('#code-phone')?.textContent.includes('org.example.reader')"),
            ("eval", "fits", """(() => {
                const d = document.querySelector('#code-phone');
                const b = d.querySelector('.dialog-close');
                b.scrollIntoView({block: 'center'});
                const r = b.getBoundingClientRect();
                return d.scrollWidth <= d.clientWidth + 1 && [3, r.width/2, r.width-3].every(
                    x => b.contains(document.elementFromPoint(r.left+x, r.top+r.height/2)));
            })()"""),
            ("click", "#code-phone .dialog-close"), *go(f"code/{aid}/{pid('alpha')}?tab=new"),
            ("wait", "document.querySelector('#code-new-studio')"),
            ("click", "#code-new-studio"),
            ("wait", "document.querySelector('#code-chat')?.dataset.loaded === '1'"),
            ("eval", "phone", """['#code-project-mirror','#code-project-access','#code-share-chat',
                '.code-agent-desktop'].every(s => !document.querySelector(s)?.getClientRects().length)
                && document.documentElement.scrollWidth <= innerWidth
                && !!document.querySelector('#code-access option[value=observe]')"""),
            ("eval", "language", "document.documentElement.lang"),
            *code_send("Проверь заряд"), ("wait", TURN_DONE)], width=width, mobile=width == 320, touch=width == 320,
            init=f"localStorage.setItem('studio-language','{language}')")
    finally:
        server.stop()
    assert not result.get("failed"), result
    assert result["values"]["fits"] and result["values"]["phone"], result
    assert result["values"]["language"] == language
    # Первое открытие без PIN ожидаемо получает pin_needed. После ввода PIN отказов нет.
    opens = code_requests(machine, "open")
    assert opens[0]["pin"] is None and opens[1]["pin"] == machine.pin
    errors = problems(result)
    if errors:
        assert len(errors) == 1 and "status of 409 " in errors[0] and f"/agents/{aid}/open)" in errors[0], errors
    [turn] = code_requests(machine, "turn")
    assert turn["turn_receipt"] and turn["engine"] == "studio" and "access" not in turn
