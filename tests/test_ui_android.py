"""Панель телефона и чат по настоящему каналу к изолированному Android-профилю."""
import hashlib
import json
from pathlib import Path

import httpx
import pytest

import agent_release
import studio_cli
from browser import document_errors, run_playwright
from fake_bridge import pid
from test_ui_browser import (CODE_FILE_STATUS, DONE_TEXT, GATEWAY_URL, READY, TURN_DONE, browser, code_item, code_machine,
                             code_online, code_open, code_requests, code_send, go, live, live_sql, problems, set_value, signin, wait_for)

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
def test_phone_projects_explain_sources_and_wait_for_local_confirmation(browser, live, width):
    login = f"android-projects-{width}"
    live.add_user(login)
    phone = code_machine()
    phone.platform = "android"
    phone.pin_timeout = phone.passive_requests = True
    phone.projects["beta"].update(label="Studio", available=False)
    phone.projects["other"] = {"label": "Studio"}
    aid, server = code_online(live, login, phone)
    try:
        rows = "document.querySelectorAll('#code-projects li[data-pid]')"
        remove = f"#code-projects [data-pid='{pid('beta')}'] .code-phone-remove"
        result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_open(aid)[:-1],
            ("wait", f"{rows}.length === 3"),
            ("eval", "projects", """(() => {
                const list = document.querySelector('#code-projects');
                return [list.textContent.includes('Управление телефоном'), list.textContent.includes('Папка недоступна'),
                    !list.querySelector('.code-project-journals,.code-project-git'),
                    new Set([...list.querySelectorAll('.code-project-name')].map(e => e.textContent)).size,
                    list.querySelectorAll('.code-phone-remove').length];
            })()"""),
            ("eval", "fits", f"""(() => {{
                const btn = document.querySelector("{remove}");
                btn.scrollIntoView({{block:'center'}});
                const r = btn.getBoundingClientRect();
                return document.documentElement.scrollWidth <= innerWidth && r.width >= 24 &&
                    [3, r.width/2, r.width-3].every(x => btn.contains(document.elementFromPoint(r.left+x, r.top+r.height/2)));
            }})()"""),
            ("click", remove), ("wait", "document.querySelector('#phone-project-send')"),
            ("click", "#phone-project-send"), ("wait", f"{rows}.length === 2"),
            ("click", "#code-project-create"), ("wait", "document.querySelector('#phone-project-send')"),
            ("click", "#phone-project-send"),
            ("wait", "document.querySelector('#phone-project')?.textContent.includes('Активность')"),
            ("wait", "document.querySelector('#code-place .code-place-project')?.textContent === 'AndroidFolder'"),
            ("eval", "count", f"{rows}.length")], width=width, mobile=width == 320, touch=width == 320)
    finally:
        server.stop()
    assert not result.get("failed"), result
    assert result["values"]["projects"] == [True, True, True, 3, 2]
    assert result["values"]["fits"] and result["values"]["count"] == 3
    removed, created = code_requests(phone, "android_project_action")
    assert removed["project"] == pid("beta") and removed["action"] == "remove"
    assert "project" not in created and created["action"] == "create"
    assert all(r["passive"] for r in code_requests(phone, "android_action_status"))


@pytest.mark.parametrize("width", [320, 1280])
@pytest.mark.parametrize("edit", [False, True])
def test_android_folder_edit_requires_explicit_grant(browser, live, width, edit):
    login = f"android-files-{width}-{int(edit)}"
    live.add_user(login)
    machine = code_machine()
    machine.platform = "android"
    machine.pin_timeout = machine.passive_requests = True
    files = {"notes.txt": b"old"}
    machine.projects["beta"].update(files=files, upload=True, edit=edit)
    aid, server = code_online(live, login, machine)
    try:
        save = [set_value("#code-editor", "changed"), ("click", "#code-save"),
                ("wait", f"{CODE_FILE_STATUS} === 'Сохранено'")] if edit else []
        result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_open(aid),
            ("click", f"#code-projects li[data-pid='{pid('beta')}'] a"),
            ("wait", "document.querySelector('#code-tab-files')?.getClientRects().length"),
            ("click", "#code-tab-files"),
            ("wait", "document.querySelector('#code-files li[data-name]')"), ("click", code_item("notes.txt")),
            ("wait", "document.querySelector('#code-editor')?.value === 'old'"),
            ("eval", "edit", "!document.querySelector('#code-editor').readOnly && !!document.querySelector('#code-save')"),
            *save], width=width, mobile=width == 320)
    finally:
        server.stop()
    assert not result.get("failed"), result
    assert result["values"]["edit"] == edit
    assert files["notes.txt"] == (b"changed" if edit else b"old")


@pytest.mark.parametrize("width", [320, 1280])
@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_phone_panel_and_chat(browser, live, width, language, theme, monkeypatch, tmp_path):
    apk = tmp_path / "studio-agent-android.apk"
    apk.write_bytes(b"android update")
    apk.with_suffix(".json").write_text(json.dumps({
        "package": "studio.agent.android", "version": "1.0.0", "version_code": 100, "min_api": 30,
        "size": apk.stat().st_size, "sha256": hashlib.sha256(apk.read_bytes()).hexdigest(),
        "certificate_sha256": "1" * 64, "revision": "2" * 40,
    }), encoding="utf-8")
    monkeypatch.setattr(agent_release, "APK", apk)
    login = f"android-{width}-{language}-{theme}"
    live.add_user(login, theme=theme)
    settings = studio_cli.Config(api_url=GATEWAY_URL).model_dump_json(exclude={"enabled"})
    live_sql(live, "INSERT OR REPLACE INTO studio_cli VALUES(1,1,"
             " (SELECT id FROM access_groups WHERE system_key='studio_cli'),?,NULL)", (settings,))
    live_sql(live, "INSERT INTO access_group_members SELECT g.id, u.id FROM access_groups g, users u"
             " WHERE g.system_key='studio_cli' AND u.login=?", (login,))
    machine = code_machine()
    machine.platform = "android"
    machine.desktop = machine.desktop_enabled = True
    machine.pin_timeout = machine.passive_requests = True
    machine.script = [{"k": "text", "text": DONE_TEXT}, {"k": "done", "status": "done"}]
    aid, server = code_online(live, login, machine, name="Android " + "A" * 50)
    try:
        result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_open(aid),
            ("wait", "document.querySelector('.code-agent-platform[aria-label=Android]')"),
            ("wait", "document.querySelector('.code-agent-update-status')?.textContent.includes('1.0.0')"),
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
            ("click", "#code-phone .dialog-close"),
            ("click", ".code-agent-screen"),
            ("wait", "document.querySelector('#code-phone .phone-tabs button:nth-child(3)[aria-pressed=true]')"),
            ("wait", "document.querySelector('.phone-display')?.naturalWidth === 160"),
            ("click", "#code-phone .phone-details .btn"),
            ("wait", "document.querySelector('.phone-display.controlled')"),
            ("wait", "!document.querySelector('#code-phone .phone-details .btn').disabled"),
            ("click", ".phone-display"),
            ("wait", "!document.querySelector('#code-phone .phone-details .btn').disabled"),
            ("eval", "controls", """(() => {
                const d = document.querySelector('#code-phone');
                const b = d.querySelector('.phone-details .btn');
                b.scrollIntoView({block:'center'});
                const r = b.getBoundingClientRect();
                return d.scrollWidth <= d.clientWidth + 1 && b.scrollWidth <= b.clientWidth + 1 &&
                    b.contains(document.elementFromPoint(r.left + r.width/2, r.top + r.height/2));
            })()"""),
            ("click", "#code-phone .phone-details .btn"),
            ("wait", "!document.querySelector('.phone-display.controlled')"),
            ("click", "#code-phone .phone-tabs button:nth-child(4)"),
            ("click", ".bridge-open"), ("wait", "document.querySelector('.xterm-helper-textarea')"),
            ("click", ".bridge-keys button:nth-child(2)"),
            ("wait", "document.querySelector('.xterm-rows') && document.querySelector('.bridge-terminal').clientHeight > 100"),
            ("click", "#code-phone .dialog-close"), *go(f"code/{aid}/{pid('alpha')}?tab=new"),
            ("wait", "document.querySelector('#code-new-studio')"),
            ("click", "#code-new-studio"),
            ("wait", "document.querySelector('#code-chat')?.dataset.loaded === '1'"),
            ("eval", "phone", """['#code-project-mirror','#code-project-access','#code-share-chat',
                '.code-agent-desktop:not(.code-agent-screen)'].every(s => !document.querySelector(s)?.getClientRects().length)
                && document.documentElement.scrollWidth <= innerWidth
                && !!document.querySelector('#code-access option[value=observe]')
                && !!document.querySelector('#code-access option[value=system]')"""),
            ("eval", "language", "document.documentElement.lang"),
            *code_send("Проверь заряд"), ("wait", TURN_DONE)], width=width, mobile=width == 320, touch=width == 320,
            init=f"localStorage.setItem('studio-language','{language}')")
    finally:
        server.stop()
    assert not result.get("failed"), result
    assert result["values"]["fits"] and result["values"]["phone"], result
    assert result["values"]["controls"], result
    events = code_requests(machine, "desktop_input")
    assert [r["events"][0]["type"] for r in events] == ["takeover", "tap", "release"]
    assert len({r["frame_id"] for r in events}) == 3 and all(r["orientation"] == 90 for r in events)
    assert len(code_requests(machine, "desktop_stop")) == 1
    assert code_requests(machine, "terminal_io")[0]["action"] == "start"
    assert result["values"]["language"] == language
    # Первое открытие без PIN ожидаемо получает pin_needed. После ввода PIN отказов нет.
    opens = code_requests(machine, "open")
    assert opens[0]["pin"] is None and opens[1]["pin"] == machine.pin
    errors = problems(result)
    if errors:
        assert len(errors) == 1 and "status of 409 " in errors[0] and f"/agents/{aid}/open)" in errors[0], errors
    [turn] = code_requests(machine, "turn")
    assert turn["turn_receipt"] and turn["engine"] == "studio" and "access" not in turn


@pytest.mark.parametrize("engine,width", [("webkit", 320), ("firefox", 1280)])
def test_phone_screen_gestures_and_close(live, engine, width):
    pw = pytest.importorskip("playwright.sync_api")
    login = f"android-screen-{engine}"
    live.add_user(login)
    phone = code_machine()
    phone.platform = "android"
    phone.pin_timeout = phone.passive_requests = phone.desktop = phone.desktop_enabled = True
    _, server = code_online(live, login, phone)
    try:
        signed = httpx.post(live.url + "/login", data={"login": login, "password": "password-123"})
        assert signed.status_code == 303
        cookie = "; ".join(f"{key}={value}" for key, value in signed.cookies.items())
        with run_playwright(pw) as driver:
            engine_type = getattr(driver, engine)
            if not Path(engine_type.executable_path).is_file():
                pytest.skip(f"Нет {engine}")
            with engine_type.launch() as browser, browser.new_context(viewport={"width": width, "height": 740},
                    has_touch=True, is_mobile=engine == "webkit", extra_http_headers={"Cookie": cookie}) as context:
                page = context.new_page()
                errors = document_errors(page)
                page.set_default_timeout(10000)
                page.goto(live.url + "/#/code")
                page.locator("#code-pin-input").fill(phone.pin)
                page.locator("#code-pin-open").tap()
                page.locator("#code-projects li[data-pid]").first.wait_for()
                for selector in (".code-phone-remove", "#code-project-create"):
                    page.locator(selector).tap()
                    prompt = page.locator("#phone-project")
                    pw.expect(prompt.locator("#phone-project-send")).to_be_visible()
                    assert prompt.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                    prompt.locator(".dialog-close").tap()
                assert not code_requests(phone, "android_project_action")
                assert page.locator(".code-agent-desktop, .code-agent-terminal").count() == 1
                page.locator(".code-agent-screen").tap()
                dialog = page.locator("#code-phone")
                dialog.get_by_role("button", name="Перехватить").tap()
                image = dialog.locator(".phone-display.controlled")
                image.wait_for()
                toggle = dialog.get_by_role("button", name="Вернуть агенту")
                pw.expect(toggle).to_be_enabled()
                image.scroll_into_view_if_needed()
                rect = image.bounding_box()
                page.mouse.move(rect["x"] + 20, rect["y"] + 20)
                page.mouse.down()
                page.mouse.move(rect["x"] + 90, rect["y"] + 50)
                page.mouse.up()
                wait_for(lambda: len(code_requests(phone, "desktop_input")) == 2)
                assert code_requests(phone, "desktop_input")[-1]["events"][0]["type"] == "swipe"
                assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
                dialog.get_by_role("button", name="Завершить", exact=True).tap()
                pw.expect(image).to_have_count(0)
                wait_for(lambda: phone.desktop_active is None)
                dialog.get_by_role("button", name="Терминал", exact=True).tap()
                dialog.locator(".bridge-open").tap()
                dialog.locator(".xterm-helper-textarea").press("a")
                wait_for(lambda: any(r.get("data") == "YQ==" for r in code_requests(phone, "terminal_io")))
                dialog.get_by_role("button", name="Система", exact=True).tap()
                wait_for(lambda: code_requests(phone, "terminal_io")[-1]["action"] == "stop")
                dialog.locator(".dialog-close").tap()
                assert not errors
    finally:
        server.stop()
