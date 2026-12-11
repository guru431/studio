import pytest

import db
from test_ui_browser import NO_OVERFLOW, READY, browser, go, live, live_sql, problems, signin

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]


@pytest.mark.parametrize("width", [320, 1280])
def test_media_disk_upload_keeps_selected_folder_and_empty_subfolders(browser, live, width, tmp_path):
    login = f"disk-{width}"
    uid = live.add_user(login)
    live_sql(live, "INSERT INTO access_group_members SELECT id, ? FROM access_groups WHERE name_key = ?",
             (uid, db.YANDEX_DISK_GROUP.casefold()))
    mock = """(() => {
      const fetcher = window.fetch.bind(window);
      const prefix = '/api/media-workbench/yandex-disk';
      window.diskRequests = [];
      window.fetch = async (url, options) => {
        if (typeof url !== 'string' || !url.startsWith(prefix)) return fetcher(url, options);
        const path = url.slice(prefix.length);
        const body = typeof options.body === 'string' ? JSON.parse(options.body) : null;
        if (!path) return Response.json({configured: true, connection: 'test-disk', upload_max: 1000});
        if (options.headers['x-studio-disk-connection'] !== 'test-disk') throw new Error('missing connection');
        if (path.endsWith('/list')) return Response.json({
          folders: !body.path ? ['Архив'] : body.path === 'Архив' ? ['Готовые', 'Исходники'] : [],
        });
        const sent = body ?? [decodeURIComponent(options.headers['x-studio-filename']), await options.body.text()];
        window.diskRequests.push([options.method, sent]);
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
    archive = f"[...document.querySelectorAll('{panel} .disk-folders button')].find(b => b.textContent === 'Архив')"
    create = f"[...document.querySelectorAll('{panel} button')].find(b => b.textContent === 'Создать папку')"
    rename = f"[...document.querySelectorAll('{panel} button')].find(b => b.textContent === 'Переименовать папку')"
    dialog = "#yandex-disk-folder-dialog"
    folder_name = dialog + " input"
    save = dialog + " .btn-accent"
    configured = "document.querySelector('#yandex-disk-settings [role=status]').textContent === 'Сохранено'"
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("settings/data"),
        ("wait", "document.querySelector('#yandex-disk-settings fieldset')?.disabled === false"),
        ("type", "input[name=yandex-disk-login]", "yandex-login"),
        ("type", "input[name=yandex-disk-password]", "fake-webdav-pass"),
        ("click", "#yandex-disk-settings button[type=submit]"), ("wait", configured),
        ("eval", "passwordCleared", "!document.querySelector('input[name=yandex-disk-password]').value"),
        ("eval", "mock", mock), *go("media/yandex-disk"),
        ("wait", f"{archive} && document.querySelector('#media-tab-yandex-disk[aria-selected=true]')"),
        ("eval", "openArchive", f"{archive}.click()"),
        ("wait", f"document.querySelector('{panel} .disk-path').textContent === '/Архив'"),
        ("eval", "pick", f"{choose}.click()"), ("wait", f"{submit}.disabled === false"),
        ("screenshot", str(tmp_path / f"yandex-disk-{width}.png")),
        ("eval", "upload", f"{submit}.click()"),
        ("wait", f"document.querySelector('{panel} .media-card:last-child [role=status]').textContent === 'Выгрузка завершена'"),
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
    assert result["values"]["sent"] == [
        ["POST", {"path": "Архив", "name": "Съёмка", "existing": True}],
        ["POST", {"path": "Архив/Съёмка", "name": "Пусто", "existing": True}],
        ["PUT", ["Архив/Съёмка/клип.mp4", "video"]],
        ["POST", {"path": "Архив", "name": "Готово"}],
        ["PATCH", {"path": "Архив/Готово", "name": "Финал"}],
    ]
