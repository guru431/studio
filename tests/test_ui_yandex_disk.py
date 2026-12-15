from base64 import b64encode
from urllib.parse import quote

import httpx
import pytest

import db
import media_library
from test_ui_browser import NO_OVERFLOW, READY, browser, go, live, live_sql, problems, signin
from test_ui_chat_focus import focus_browser
from test_ui_webkit import pw
from test_yandex_disk import LOGIN, available_root, multistatus

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]


@pytest.mark.parametrize("width", [320, 1280])
def test_media_tree_sends_folder_and_file_and_disk_handles_multiple_items(focus_browser, live, width, tmp_path, monkeypatch):
    engine = focus_browser.browser_type.name
    login = f"disk-batch-{engine}-{width}"
    uid = live.add_user(login)
    live_sql(live, "INSERT INTO access_group_members SELECT id, ? FROM access_groups WHERE name_key = ?",
             (uid, db.YANDEX_DISK_GROUP.casefold()))
    root = tmp_path / "work"
    monkeypatch.setenv("STUDIO_MEDIA_WORKBENCH", str(root))
    job = root / ("b" * 32)
    names = ["Канал/Плейлист/Запись.mp4", "Канал/Звуковая дорожка с очень длинным названием.mp3"]
    for name in names:
        target = job / "output" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"sample")
    media_library.publish(job, {"owner": uid, "created": 1730655321}, names)
    live.gw.hosts["webdav.yandex.ru:443"] = available_root
    signed = httpx.post(live.url + "/login", data={"login": login, "password": "password-123"})
    headers = {"Cookie": "; ".join(f"{key}={value}" for key, value in signed.cookies.items())}
    csrf = httpx.get(live.url + "/api/me", headers=headers).json()["csrf"]
    for account in ["old", "new"]:
        saved = httpx.post(live.url + "/api/me/yandex-disk", json={**LOGIN, "login": account},
                           headers={**headers, "x-studio-csrf": csrf, "Origin": live.url})
        assert saved.status_code == 201, saved.text

    folders = {"/", "/Media/", "/Inbox/"}
    stored = {"/note.txt": b"data"}
    calls = []

    async def webdav(request):
        path = request.url.path
        if request.method in {"MKCOL", "PUT"}:
            expected = b64encode(("new:" + LOGIN["password"]).encode()).decode()
            assert request.headers["authorization"] == "Basic " + expected
        if request.method == "PROPFIND":
            items = [(quote(p), p in folders) for p in folders | stored.keys() if p == path or (
                request.headers["depth"] == "1" and p.startswith(path) and "/" not in p[len(path):].rstrip("/"))]
            return multistatus(items) if items else httpx.Response(404)
        calls.append((request.method, path))
        if request.method == "MKCOL":
            if path in folders:
                return httpx.Response(405)
            folders.add(path)
        elif request.method == "PUT":
            if path in stored:
                return httpx.Response(412)
            stored[path] = await request.aread()
        elif request.method == "COPY":
            assert request.headers["destination"].startswith("/Inbox/")
        elif request.method == "DELETE":
            if path in folders:
                folders.remove(path)
            else:
                del stored[path]
        else:
            pytest.fail(request.method)
        return httpx.Response(201 if request.method != "DELETE" else 204)

    live.gw.hosts["webdav.yandex.ru:443"] = webdav
    phone = width == 320 and engine != "firefox"
    with focus_browser.new_context(viewport={"width": width, "height": 900}, has_touch=phone, is_mobile=phone,
                                    service_workers="block", extra_http_headers=headers,
                                    color_scheme="dark" if phone else "light") as context:
        page = context.new_page()
        page.set_default_timeout(6000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(live.url + "/#/media")
        library = page.locator(".media-library")
        library.locator(".media-folder").wait_for()
        if width == 320:
            library.locator(".media-tree-toggle").click()
        library.locator(".media-tree-name", has_text="Канал").click()
        pw.expect(library.locator(".media-entry")).to_have_count(2)
        if width > 320:
            pw.expect(library.locator(".media-entry .media-col-files").first).to_have_text("1")
            library.locator("[data-column=bytes]").click()
            pw.expect(library.locator("th.media-col-bytes")).to_have_attribute("aria-sort", "ascending")
        else:
            library.locator(".media-compact-sort select").select_option("bytes")
            library.locator(".media-compact-sort button").click()
            pw.expect(library.locator("th.media-col-bytes")).to_have_attribute("aria-sort", "descending")
        library.locator("label > input").first.check()
        for w in ([360, 393, 485, 760, 320] if width == 320 else [1920, 1000, 768, 1280]):
            page.set_viewport_size({"width": w, "height": 520 if w == 760 else 900})
            page.evaluate("""width => {
              const s = document.documentElement.style;
              s.setProperty('--font-scale', width === 393 || width === 1000 ? '1.25' : '1');
              s.setProperty('--ui-scale', width === 485 ? '0.85' : '1');
              s.zoom = width === 485 ? '0.85' : '1';
            }""", w)
            overflowing = page.evaluate("""() => [...document.querySelectorAll(
              '.media-workbench, .media-library, .media-selected, .media-file-list, .media-sort, .media-library .btn')]
              .filter(e => e.getClientRects().length && e.scrollWidth > e.clientWidth + 1)
              .map(e => [e.className, e.scrollWidth, e.clientWidth, e.textContent.slice(0, 40)])""")
            if overflowing:
                page.screenshot(path=str(tmp_path / "overflow.png"))
            assert not overflowing, (w, overflowing)
        library.locator(".media-entry").last.scroll_into_view_if_needed()
        page.screenshot(path=str(tmp_path / "library.png"))
        library.get_by_role("button", name="На Яндекс Диск", exact=True).click()
        dialog = page.locator("#media-disk-target")
        dialog.locator("select").select_option(label="new")
        dialog.locator(".disk-entry-open", has_text="Media").click()
        pw.expect(dialog.locator(".disk-path")).to_have_text("/Media")
        dialog.locator(".btn-accent").click()
        pw.expect(dialog.locator("[role=status]")).to_have_text("Выгружено 2, пропущено 0 · Создано папок: 1")
        assert all(stored["/Media/" + name.removeprefix("Канал/")] == b"sample" for name in names)
        dialog.locator(".dialog-close").click()
        library.get_by_role("button", name="На Яндекс Диск", exact=True).click()
        dialog.locator("select").select_option(label="new")
        dialog.locator(".disk-entry-open", has_text="Media").click()
        pw.expect(dialog.locator(".disk-path")).to_have_text("/Media")
        dialog.locator(".btn-accent").click()
        pw.expect(dialog.locator("[role=status]")).to_contain_text("Ничего не выгружено. Пропущено: 2")
        for name in names:
            pw.expect(dialog.locator("[role=status]")).to_contain_text(name.removeprefix("Канал/"))
        dialog.locator(".dialog-close").click()
        page.locator("#media-tab-yandex-disk").click()
        disk = page.locator(".disk-browser")
        disk.get_by_role("checkbox", name="Media", exact=True).check()
        disk.get_by_role("checkbox", name="note.txt", exact=True).check()
        page.screenshot(path=str(tmp_path / "disk.png"))
        disk.get_by_role("button", name="Копировать", exact=True).click()
        dialog.locator(".disk-entry-open", has_text="Inbox").click()
        pw.expect(dialog.locator(".disk-path")).to_have_text("/Inbox")
        dialog.locator(".btn-accent").click()
        pw.expect(disk.locator(".disk-report")).to_contain_text("2 из 2")
        assert sorted(p for method, p in calls if method == "COPY") == ["/Media/", "/note.txt"]
        disk.locator("thead input").check()
        disk.get_by_role("button", name="Удалить", exact=True).click()
        assert all(method != "DELETE" for method, _ in calls)
        page.locator("#disk-confirm-selection .btn-danger").click()
        pw.expect(disk.locator(".disk-report")).to_contain_text("3 из 3")
        assert all(p in ["/note.txt", "/Media/", "/Inbox/"] for method, p in calls if method == "DELETE")
        assert page.evaluate("document.querySelector('.media-workbench').scrollWidth <= document.querySelector('.media-workbench').clientWidth")
        assert not errors


@pytest.mark.parametrize("width", [320, 1280])
def test_media_disk_upload_keeps_selected_folder_and_empty_subfolders(browser, live, width, tmp_path):
    login = f"disk-{width}"
    uid = live.add_user(login)
    live_sql(live, "INSERT INTO access_group_members SELECT id, ? FROM access_groups WHERE name_key = ?",
             (uid, db.YANDEX_DISK_GROUP.casefold()))
    live.gw.hosts["webdav.yandex.ru:443"] = available_root
    mock = """(() => {
      const fetcher = window.fetch.bind(window);
      const prefix = '/api/media-workbench/yandex-disk';
      window.diskRequests = [];
      window.fetch = async (url, options) => {
        if (typeof url !== 'string' || !url.startsWith(prefix)) return fetcher(url, options);
        const path = url.slice(prefix.length);
        const body = typeof options.body === 'string' ? JSON.parse(options.body) : null;
        if (!path) return Response.json({upload_max: 1000, accounts: [
          {id: 1, login: 'yandex-login', connection: 'work'}, {id: 2, login: 'personal', connection: 'personal'},
        ]});
        const account = options.headers['x-studio-disk-connection'];
        if (path.endsWith('/list')) {
          const names = !body.path ? [account === 'personal' ? 'Архив' : 'Работа']
            : body.path === 'Архив' ? ['Готовые', 'Исходники'] : [];
          const items = names.map(name => ({name, kind: 'folder'}));
          if (body.path === 'Архив') items.push({name: 'ролик.mp4', kind: 'file', size: 1024,
            modified: 'Sat, 12 Dec 2026 10:00:00 GMT'});
          return Response.json({items});
        }
        if (account !== 'personal') throw new Error('wrong account');
        const sent = body ?? [decodeURIComponent(options.headers['x-studio-filename']), await options.body.text()];
        window.diskRequests.push([options.method, sent]);
        if (path === '/public-link') return Response.json({url: 'https://yadi.sk/d/public-test'});
        return new Response(null, {status: 204});
      };
      const folder = (name, children) => ({name, kind: 'directory', async *entries() { yield* children; }});
      window.showDirectoryPicker = async () => folder('Съёмка', [
        ['Пусто', folder('Пусто', [])], ['клип.mp4', {kind: 'file', getFile: async () => new File(['video'], 'клип.mp4')}]
      ]);
    })()"""
    panel = "#media-yandex-disk"
    choose = f"[...document.querySelectorAll('{panel} button')].find(b => b.textContent === 'Выбрать папку')"
    submit = f"[...document.querySelectorAll('{panel} button')].find(b => b.textContent === 'Выгрузить на Яндекс Диск')"
    archive = f"[...document.querySelectorAll('{panel} .disk-entry-open')].find(b => b.textContent === 'Архив')"
    create = f"[...document.querySelectorAll('{panel} button')].find(b => b.textContent === 'Создать папку')"
    rename = f"[...document.querySelectorAll('{panel} button')].find(b => b.textContent === 'Переименовать папку')"
    dialog = "#yandex-disk-folder-dialog"
    folder_name = dialog + " input"
    save = dialog + " .btn-accent"
    account_status = "document.querySelector('#yandex-disk-settings [role=status]')?.textContent"
    configured = f"{account_status} === 'Аккаунт подключёнyandex-login'"
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("settings/data"),
        ("wait", "document.querySelector('#yandex-disk-settings fieldset')?.disabled === false"),
        ("wait", f"{account_status} === 'Аккаунт не подключён'"),
        ("type", "input[name=yandex-disk-login]", "yandex-login"),
        ("type", "input[name=yandex-disk-password]", "fake-webdav-pass"),
        ("click", "#yandex-disk-settings button[type=submit]"), ("wait", configured),
        ("eval", "reload", "location.reload(); true"),
        ("wait", "performance.getEntriesByType('navigation')[0]?.type === 'reload'"), ("wait", configured),
        ("eval", "passwordCleared", "!document.querySelector('input[name=yandex-disk-password]').value"),
        ("eval", "addAccount", """(() => { const select = document.querySelector('#yandex-disk-account');
          select.value = ''; select.dispatchEvent(new Event('change')); return true; })()"""),
        ("type", "input[name=yandex-disk-login]", "personal"),
        ("type", "input[name=yandex-disk-password]", "personal-webdav-pass"),
        ("click", "#yandex-disk-settings button[type=submit]"),
        ("wait", f"{account_status} === 'Аккаунт подключёнpersonal'"),
        ("eval", "accountOptions", "[...document.querySelector('#yandex-disk-account').options].map(option => option.text)"),
        ("screenshot", str(tmp_path / f"yandex-accounts-{width}.png")),
        ("eval", "mock", mock), *go("media/yandex-disk"),
        ("wait", "!document.querySelector('#media-disk-account')?.disabled && document.querySelector('#media-disk-account')?.value === '1'"),
        ("eval", "selectAccount", """(() => { const select = document.querySelector('#media-disk-account');
          select.value = '2'; select.dispatchEvent(new Event('change')); return true; })()"""),
        ("wait", f"{archive} && document.querySelector('#media-tab-yandex-disk[aria-selected=true]')"),
        ("eval", "openArchive", f"{archive}.click()"),
        ("wait", f"document.querySelector('{panel} .disk-path').textContent === '/Архив'"),
        ("eval", "pick", f"{choose}.click()"), ("wait", f"{submit}.disabled === false"),
        ("screenshot", str(tmp_path / f"yandex-disk-{width}.png")),
        ("eval", "upload", f"{submit}.click()"),
        ("wait", f"document.querySelector('{panel} .disk-actions [role=status]').textContent === 'Выгрузка завершена'"),
        ("click", '#media-yandex-disk button[aria-label="Публичная ссылка для «ролик.mp4»"]'),
        ("click", "#yandex-disk-public-link button.btn-accent:not([hidden])"),
        ("wait", "document.querySelector('#yandex-disk-public-link input').value === 'https://yadi.sk/d/public-test'"),
        ("click", "#yandex-disk-public-link .dialog-close"),
        ("wait", f"{create}.disabled === false"), ("eval", "create", f"{create}.click()"),
        ("type", folder_name, "Готово"), ("click", save),
        ("wait", f"document.querySelector('{panel} .disk-path').textContent === '/Архив/Готово'"),
        ("eval", "rename", f"{rename}.click()"), ("eval", "name", f"document.querySelector('{folder_name}').value = 'Финал'"),
        ("click", save), ("wait", f"document.querySelector('{panel} .disk-path').textContent === '/Архив/Финал'"),
        ("eval", "sent", "window.diskRequests"), ("eval", "fits", NO_OVERFLOW),
    ], width=width, mobile=width == 320)
    assert not result.get("failed"), result
    assert not problems(result), problems(result)
    assert result["values"]["passwordCleared"] and result["values"]["fits"]
    assert result["values"]["accountOptions"] == ["yandex-login", "personal", "Добавить аккаунт"]
    assert result["values"]["sent"] == [
        ["POST", {"path": "Архив", "name": "Съёмка", "existing": True}],
        ["POST", {"path": "Архив/Съёмка", "name": "Пусто", "existing": True}],
        ["PUT", ["Архив/Съёмка/клип.mp4", "video"]],
        ["POST", {"path": "Архив/ролик.mp4", "folder": False}],
        ["POST", {"path": "Архив", "name": "Готово"}],
        ["PATCH", {"path": "Архив/Готово", "name": "Финал"}],
    ]
