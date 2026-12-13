import pytest

import db
from test_ui_browser import NO_OVERFLOW, READY, browser, go, live, live_sql, problems, signin
from test_yandex_disk import available_root

pytestmark = [pytest.mark.integration, pytest.mark.timeout(300)]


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
