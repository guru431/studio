"""Project navigation, chat transfer and upload in the actual Studio browser shell."""
import base64
import io
import json
import zipfile
from datetime import datetime, timezone

import pytest

from live_app import start_live_app
from test_ui_browser import API, READY, live_sql, problems, signin

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    app = start_live_app(tmp_path_factory.mktemp("studio-live-projects"))
    yield app
    app.stop()


@pytest.mark.parametrize("width", [320, 1280])
def test_project_date_and_pin_are_visible_and_persist_after_reload(browser, live, width):
    login = f"project-star-{width}"
    uid = live.add_user(login)
    stamp = int(datetime(2026, 12, 3, 4, 3, tzinfo=timezone.utc).timestamp())
    first_id, second_id = f"pin-first-{width}", f"pin-second-{width}"
    for pid, name, created in ((first_id, "Первый", stamp), (second_id, "Второй", stamp + 1)):
        live_sql(live, "INSERT INTO chat_projects(id,user_id,name,created) VALUES(?,?,?,?)", (pid, uid, name, created))
    first = f".project-list li[data-pid={first_id}]"
    pin = ".code-head .code-project-pin"
    order = "[...document.querySelectorAll('.project-list li[data-pid]')].map(e => e.dataset.pid)"
    unpinned = f"document.querySelector('{pin}[aria-pressed=false]:not([hidden])')"
    selected = f"document.querySelector('{pin}[aria-pressed=true]:not([hidden])')"
    drawer = [("click", "#chats-toggle")] if width == 320 else []
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *drawer,
        ("wait", f"document.querySelector('{first} .code-project-name')"),
        ("eval", "inbox", f"!document.querySelector('{pin}:not([hidden])')"),
        ("eval", "date", f"document.querySelector('{first} .code-project-modified').textContent"),
        ("eval", "before", order),
        ("click", f"{first} .code-project-name"), ("wait", unpinned),
        ("eval", "placement", f"""(() => {{
          const star = document.querySelector('{pin}').getBoundingClientRect();
          const name = document.querySelector('#chat-title').getBoundingClientRect();
          return !document.querySelector('.project-list .code-project-pin') && star.width > 0 && name.width > 0
            && star.right <= name.left && star.top < name.bottom && name.top < star.bottom;
        }})()"""),
        ("click", pin), ("wait", selected),
        ("eval", "after", order), ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {selected}"),
        ("eval", "restored", order),
        ("click", pin), ("wait", unpinned), ("eval", "released", order),
    ], width=width, mobile=width == 320)
    assert not result.get("failed"), result
    values = result["values"]
    assert values["date"] == "03.12.26, 07:03"
    assert values["inbox"] and values["placement"]
    assert values["before"][-2:] == values["released"][-2:] == [second_id, first_id]
    assert values["after"][-2:] == values["restored"][-2:] == [first_id, second_id]


def test_project_sort_uses_latest_message_across_chats_and_survives_reload(browser, live):
    login = "project-last-message"
    uid = live.add_user(login)
    stamp = int(datetime(2026, 12, 3, 4, 3, tzinfo=timezone.utc).timestamp())
    for pid, name in (("old", "Первый"), ("recent", "Второй"), ("empty", "Пустой")):
        live_sql(live, "INSERT INTO chat_projects(id,user_id,name,created) VALUES(?,?,?,?)",
                 (pid, uid, name, stamp))
    for key, pid, updated, created in (("a", "old", 500, 60), ("b", "recent", 300, 30), ("c", "recent", 400, 120)):
        live_sql(live, "INSERT INTO chats(id,user_id,project_id,title,model,created,updated) VALUES(?,?,?,?,'m',?,?)",
                 (key * 32, uid, pid, key, stamp, stamp + updated))
        live_sql(live, "INSERT INTO messages(id,chat_id,role,content,status,via,created)"
                       " VALUES(?,?,'user','Вопрос','done','server',?)",
                 (key * 32, key * 32, stamp + created))
    order = "[...document.querySelectorAll('.project-list > li:not([data-inbox])')].map(e => e.dataset.pid).join(',')"
    sort = "#chat-project-sort"
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("wait", f"{order} === 'old,recent,empty'"), ("click", sort),
        ("wait", "document.querySelector('.code-project-sort-menu:popover-open')"),
        ("click", '.code-project-sort-menu label:has(input[value="last-message"])'),
        ("wait", f"{order} === 'recent,old,empty'"),
        ("eval", "date", "document.querySelector('[data-pid=recent] .code-project-modified').textContent"),
        ("eval", "empty", "!!document.querySelector('[data-pid=empty] .code-project-modified')"),
        ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {order} === 'recent,old,empty'"),
        ("eval", "mode", f"document.querySelector('{sort}').textContent")], width=1280)
    assert not result.get("failed"), result
    assert result["values"]["date"] == "03.12.26, 07:05"
    assert result["values"]["empty"] is False and result["values"]["mode"] == "По последнему сообщению"
    assert not problems(result), result.get("log")


@pytest.mark.parametrize("width", [320, 1280])
def test_project_files_open_inline_create_import_and_download_zip(browser, live, width):
    login = f"project-files-{width}"
    live.add_user(login)
    window = "#chat-project-files"
    tree = f"{window} #code-files"
    action = '.project-actions [title="Файлы проекта"]'
    chat_view = """(() => {
      const chat = document.querySelector('#chat-project-chat');
      const files = chat.parentElement.querySelector('[aria-controls="chat-project-files"]');
      const rect = chat.getBoundingClientRect();
      const fileRect = files.getBoundingClientRect();
      const group = chat.closest('.project-mode-switch');
      const bounds = group.getBoundingClientRect();
      return { placed: group.contains(files) && rect.width > 0 && rect.right <= bounds.right && fileRect.left >= bounds.left
          && rect.left >= fileRect.right && Math.abs(rect.top - fileRect.top) < 2
          && files.nextElementSibling === chat,
        chat: chat.getAttribute('aria-pressed'), files: files.getAttribute('aria-pressed'),
        chatColor: getComputedStyle(chat).backgroundColor, filesColor: getComputedStyle(files).backgroundColor };
    })()"""
    folder_picker = """(() => {
      const input = document.querySelector('#chat-project-files-directory');
      input.click = () => {
        const data = new DataTransfer();
        const file = new File(['# Проверка'], 'readme.md', { type: 'text/markdown', lastModified: 1700000000000 });
        Object.defineProperty(file, 'webkitRelativePath', { value: 'Отчёты/2026/readme.md' });
        data.items.add(file);
        input.files = data.files;
        input.dispatchEvent(new Event('change'));
      };
      return input.webkitdirectory;
    })()"""
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("wait", "document.querySelector('#chat-project-chat')?.getClientRects().length"),
        ("eval", "chat_view", chat_view),
        ("click", action), ("wait", f"document.querySelector('.chat-main > {window}:not([hidden]) #code-files')"),
        ("eval", "files_view", chat_view),
        ("eval", "inline", f"document.querySelector('{window}').tagName === 'SECTION' && "
         "!document.querySelector('dialog[open]') && document.querySelector('.project-history').hidden"),
        ("eval", "route", "location.hash"),
        ("eval", "buttons", """['#code-new-file', '#chat-project-files-import', '#chat-project-files-zip', '#chat-all-files'].map(selector =>
          document.querySelector(selector).textContent)"""),
        ("eval", "zip_root", "new URL(document.querySelector('#chat-project-files-zip').href).search"),
        ("click", "#code-new-folder"), ("type", "#code-file-operation-path", "Документы"),
        ("click", "#code-file-operation-submit"),
        ("click", f"{tree} > li[data-name=Документы] > button"),
        ("click", "#code-new-file"), ("type", "#code-file-operation-path", "Заметки.txt"),
        ("type", "#code-file-operation textarea", "Текст заметки"), ("click", "#code-file-operation-submit"),
        ("wait", f"document.querySelector('{tree} li[data-name=Документы] li[data-name=\"Заметки.txt\"]')"),
        ("eval", "directory", folder_picker), ("click", "#chat-project-files-import"),
        ("click", "#chat-project-import-preview .btn-accent"),
        ("click", f"{tree} > li[data-name=Документы] li[data-name=Отчёты] > button"),
        ("click", f'{tree} li[data-name="2026"] > button'),
        ("click", f'{tree} li[data-name="readme.md"] > button'),
        ("wait", f"document.querySelector('{window} #code-md')?.textContent.includes('Проверка')"),
        ("eval", "fits", f"document.querySelector('{window}').getBoundingClientRect().width <= innerWidth"),
        ("click", f"{window} #code-path button:nth-of-type(2)"),
        ("eval", "capture_zip", """document.querySelector('#chat-project-files-zip').addEventListener('click', event => {
          event.preventDefault();
          event.currentTarget.dataset.request = event.currentTarget.href;
        }, { once: true })"""),
        ("click", "#chat-project-files-zip"),
        ("eval", "zip", """(async () => {
          const response = await fetch(document.querySelector('#chat-project-files-zip').dataset.request);
          if (!response.ok) throw new Error(String(response.status));
          return btoa(String.fromCharCode(...new Uint8Array(await response.arrayBuffer())));
        })()"""),
        ("click", f"{tree} li[data-name=Отчёты] > .code-file-menu"),
        ("click", '#code-file-actions [data-action="delete"]'), ("click", "#code-file-operation-submit"),
        ("wait", f"!document.querySelector('{tree} li[data-name=Отчёты]') && "
         f"!!document.querySelector('{tree} > li[data-name=Документы]')"),
        ("click", "#chat-project-chat"),
        ("wait", f"document.querySelector('{window}').hidden && !document.querySelector('.project-history').hidden"),
        ("eval", "back_to_chat", chat_view),
        ("eval", "returned", "location.hash"),
        ("click", action), ("click", "#chat-all-files"),
        ("wait", "location.hash === '#/myfiles' && document.querySelector('#myfiles-projects button')"),
    ], width=width, mobile=width == 320)
    assert not result.get("failed"), (result.get("failed"), result.get("where"), result.get("log"))
    chat_view = result["values"]["chat_view"]
    files_view = result["values"]["files_view"]
    assert chat_view["placed"] and files_view["placed"]
    assert (chat_view["chat"], chat_view["files"]) == ("true", "false")
    assert (files_view["chat"], files_view["files"]) == ("false", "true")
    assert chat_view["chatColor"] == files_view["filesColor"] != files_view["chatColor"]
    assert result["values"]["back_to_chat"] == chat_view
    assert result["values"]["route"] == result["values"]["returned"]
    assert result["values"]["buttons"] == ["Новый файл", "Импортировать папку", "Скачать ZIP", "Все мои файлы"]
    assert result["values"]["inline"] and result["values"]["fits"] and result["values"]["directory"]
    assert result["values"]["zip_root"] == ""
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(result["values"]["zip"]))) as archive:
        assert archive.read("Заметки.txt").decode() == "Текст заметки"
        assert archive.read("Отчёты/2026/readme.md").decode() == "# Проверка"
    assert not problems(result), problems(result)


@pytest.mark.parametrize("width", [320, 1280])
def test_create_a_project_move_a_chat_and_upload_multiple_files(browser, live, width):
    mobile = width == 320
    login = f"projects-{width}"
    uid = live.add_user(login)
    cid = f"a{width}"
    live_sql(live, "INSERT INTO chats(id, user_id, title, created, updated) VALUES (?, ?, 'Старый диалог', 1, 1)", (cid, uid))
    drawer = [("click", "#chats-toggle")] if mobile else []
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *drawer,
        ("wait", "document.querySelector('.project-list li:first-child[data-inbox] > .project-link')"
         " && document.querySelector('.project-history:not([hidden]) .chat-item')"),
        ("eval", "system_label", "document.querySelector('.project-list [data-inbox] .project-system-label')?.innerText"),
        ("eval", "layout", """(() => {
          const panel = document.querySelector('#chats');
          const footer = panel.querySelector('.code-panel-footer');
          const main = document.querySelector('.project-workspace .code-main');
          const tools = document.querySelector('.code-head .project-actions');
          const plus = document.querySelector('#chat-tab-add');
          const create = footer.querySelector('.project-create');
          return {
            footer: Math.abs(footer.getBoundingClientRect().bottom - panel.getBoundingClientRect().bottom) < 2,
            left: !panel.querySelector('.chat-item') && !!main.querySelector('.project-history .code-chat-link'),
            toolbar: [...tools.querySelectorAll('button:not([hidden])')].map(a => a.textContent),
            plus: plus.parentElement.id === 'chat-tabbar' && !!main.querySelector('.project-history .code-new-chat'),
            create_label: getComputedStyle(create.querySelector('.code-project-create-label')).display !== 'none',
            create_icon: getComputedStyle(create.querySelector('.ico')).display !== 'none',
            create_name: create.getAttribute('aria-label'),
          };
        })()"""),
        ("click", ".project-create"), ("type", "#chat-project-editor input[required]", "Каталог"),
        ("click", "#chat-project-editor .btn-accent"),
        ("wait", "document.querySelector('#chat-title')?.textContent === 'Каталог'"),
        ("wait", "document.querySelector('.project-history:not([hidden]) .chat-list-note')?.textContent === 'Прошлых чатов пока нет'"),
        ("eval", "project_toolbar", """(() => {
          const buttons = [...document.querySelectorAll('.project-actions button:not([hidden])')];
          const boxes = buttons.map(button => button.getBoundingClientRect());
          const center = box => box.top + box.height / 2;
          const title = document.querySelector('.project-workspace .code-location h1').getBoundingClientRect();
          const toggle = document.querySelector('#chats-toggle').getBoundingClientRect();
          return { names: buttons.map(button => button.textContent),
            adjacent: boxes.every((box, i) => box.right <= innerWidth && Math.abs(center(box) - center(boxes[0])) < 2
              && (!i || box.left >= boxes[i - 1].right)),
            titleInline: !toggle.width || (title.width > 20 && Math.abs(center(title) - center(toggle)) < 2) };
        })()"""),
        ("click", "#chat-tab-add"),
        ("wait", "location.hash.includes('history=1') && !document.querySelector('.project-history').hidden"),
        ("click", "#chat-new"),
        ("wait", "location.hash.includes('new=1') && !document.querySelector('.project-conversation').hidden"),
        ("click", "#chat-tab-add"),
        ("wait", "!document.querySelector('.project-history').hidden"),
        *drawer, ("click", ".project-list [data-inbox] a.code-project-name"),
        ("wait", "document.querySelector('.project-list [data-inbox] [aria-current=page]')"
         " && document.querySelector('.project-history:not([hidden]) .chat-item')"),
        ("click", "#chat-project-settings"),
        ("wait", "document.querySelector('#chat-project-editor:popover-open input[required]:disabled')"),
        ("click", "#chat-project-memory-open"),
        ("wait", "document.querySelector('#chat-project-memory:popover-open') && !document.querySelector('#chat-project-editor')"),
        ("press", "Escape"),
        ("wait", "!document.querySelector('#chat-project-memory') && document.activeElement?.id === 'chat-project-memory-open'"),
        ("click", f".project-history .chat-item[data-id='{cid}'] .chat-link"),
        ("wait", "document.querySelector('#chat-title')?.textContent === 'Старый диалог'"),
        ("eval", "reveal_actions", """(() => {
          if (document.querySelector('#chat-title-actions').closest('#chat-status-menu:not(:popover-open)')) {
            document.querySelector('#chat-status-more').click();
          }
          return true;
        })()"""),
        ("click", "#chat-title-actions"), ("click", "#chat-title-move-project"), ("click", "#choose-chat-project .btn-accent"),
        ("wait", "!document.querySelector('#choose-chat-project[open]')"
         " && document.querySelector('.project-list [aria-current=page] .code-project-name')?.textContent === 'Каталог'"),
        ("click", '.code-head .project-actions [title="Файлы проекта"]'),
        ("wait", "document.querySelector('#chat-project-files #code-path')?.textContent === 'Каталог'"),
        ("eval", "upload", """(() => {
          const input = document.querySelector('#chat-project-files #code-upload-input');
          const picked = new DataTransfer();
          for (const name of ['one.txt', 'two.txt']) picked.items.add(new File([name], name, {type:'text/plain'}));
          input.files = picked.files;
          const count = input.files.length;
          input.dispatchEvent(new Event('change'));
          return count;
        })()"""),
        ("wait", "document.querySelectorAll('#chat-project-files #code-files > li[data-name]').length === 2"),
        ("click", "#chat-all-files"),
        ("wait", "location.hash === '#/myfiles' && document.querySelector('#myfiles-projects')"),
        ("eval", "add_for_sort", f"(async () => (await {API}.api('POST', '/api/chat-projects', {{name: 'Зебра'}})).id)()"),
        ("eval", "projects", "location.hash = '#/chat?history=1'"),
        ("wait", "document.querySelectorAll('.project-list .project-link').length === 3"),
        *drawer, ("click", "#chat-project-sort"),
        ("wait", "document.querySelector('.code-project-sort-menu:popover-open')"),
        ("click", ".code-project-sort-menu label:has(input[value=name])"),
        ("eval", "sorted", "[...document.querySelectorAll('.project-list .code-project-name')].map(n => n.textContent)"),
        ("eval", "saved", "Object.entries(localStorage).find(([key]) => key.startsWith('studio-chat-project-sort:'))?.[1]"),
        ("eval", "fits", "document.documentElement.scrollWidth <= innerWidth")], width=width, mobile=mobile)
    assert not result.get("failed"), (result.get("failed"), result.get("where"), result.get("log"))
    assert result["values"].get("system_label") == "Служебный проект"
    assert result["values"]["upload"] == 2 and result["values"]["fits"], result
    assert result["values"]["project_toolbar"] == {
        "names": ["Память", "Настройки", "Доступ", "Файлы", "Чат"], "adjacent": True, "titleInline": True,
    }, result["values"]["project_toolbar"]
    assert result["values"]["layout"] == {
        "footer": True, "left": True, "toolbar": ["Память", "Настройки", "Файлы", "Чат"], "plus": True,
        "create_label": not mobile, "create_icon": mobile, "create_name": "Новый проект",
    }
    assert result["values"]["sorted"] == ["Без проекта", "Зебра", "Каталог"]
    assert result["values"]["saved"] == "name"
    assert not problems(result), problems(result)


@pytest.mark.parametrize("width", [320, 1600])
def test_project_chat_arrows_align_with_composer(browser, live, width):
    login = f"project-arrows-{width}"
    uid = live.add_user(login)
    cid = f"project-arrow-chat-{uid}"
    live_sql(live, "INSERT INTO chats(id, user_id, title, created, updated, project_id) VALUES (?, ?, 'Chat', 1, 1, ?)",
             (cid, uid, f"inbox-{uid}"))
    live_sql(live, "INSERT INTO messages(id, chat_id, role, content, status, via, model, created)"
                   " VALUES (?, ?, 'user', 'Question', 'done', 'server', 'local-gemma-abl', 1)", (f"q-{uid}", cid))
    for index, model in enumerate(("local-gemma-abl", "local-qwen4"), start=2):
        answer = f"Answer {index}\n\n```text\n{'unbroken' * 250}\n```\n\n" + "A paragraph.\n\n" * 40
        live_sql(live, "INSERT INTO messages(id, chat_id, role, content, status, via, model, created)"
                       " VALUES (?, ?, 'assistant', ?, 'done', 'server', ?, ?)", (f"a-{uid}-{index}", cid, answer, model, index))
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "open", f"location.hash = '#/chat/{cid}'"),
        ("wait", "document.querySelectorAll('.msg-answer-footer .msg-model:not([hidden])').length === 2"
                 " && document.querySelectorAll('#messages .md p').length >= 80"),
        ("eval", "models", "[...document.querySelectorAll('.msg-answer-footer .msg-model')].map(node => node.textContent)"),
        ("eval", "offsets", """(() => {
          const field = document.querySelector('#composer');
          const arrows = [...document.querySelectorAll('#chat-message-up, #chat-message-down')];
          const nav = arrows[0].parentElement;
          const feed = document.querySelector('#messages');
          const feedList = feed.querySelector('.feed');
          const pre = feed.querySelector('.md pre');
          const code = pre.querySelector('code');
          const stats = document.querySelector('#chat-stats-open');
          const files = document.querySelector('#chat-files-open');
          return ['normal', 'wide', 'full'].map(mode => {
            document.documentElement.dataset.feed = mode;
            const edge = field.getBoundingClientRect().right;
            const rect = stats.getBoundingClientRect();
            return {
              offsets: arrows.map(arrow => arrow.getBoundingClientRect().right - edge),
              statsHeight: stats.offsetHeight,
              iconHeight: files.offsetHeight,
              navWidth: nav.clientWidth,
              buttonWidth: arrows[0].offsetWidth,
              navOverflowX: getComputedStyle(nav).overflowX,
              navScrollbar: getComputedStyle(nav).scrollbarWidth,
              feedOverflowX: feed.scrollWidth - feed.clientWidth,
              feedOverflowY: feed.scrollHeight - feed.clientHeight,
              feedGap: getComputedStyle(feedList).rowGap,
              feedPadding: getComputedStyle(feedList).paddingBlockStart,
              codeOverflowX: Math.max(pre.scrollWidth - pre.clientWidth, code.scrollWidth - code.clientWidth),
              overlap: arrows.some(arrow => {
                const box = arrow.getBoundingClientRect();
                return rect.left < box.right && box.left < rect.right && rect.top < box.bottom && box.top < rect.bottom;
              }),
            };
          });
        })()""")], width=width, mobile=width < 760)
    assert not result.get("failed"), (result.get("failed"), result.get("where"), result.get("log"))
    assert result["values"]["models"] == ["local-gemma-abl", "local-qwen4"]
    for layout in result["values"]["offsets"]:
        offsets = layout["offsets"]
        assert len(offsets) == 2 and all(abs(offset) <= 1 for offset in offsets), offsets
        assert layout["statsHeight"] == layout["iconHeight"] == 36 and not layout["overlap"], layout
        assert layout["navWidth"] == layout["buttonWidth"], layout
        assert (layout["navOverflowX"], layout["navScrollbar"]) == ("hidden", "none"), layout
        assert layout["feedOverflowX"] == 0, layout
        assert layout["feedOverflowY"] > 0 and layout["codeOverflowX"] > 0, layout
        assert (layout["feedGap"], layout["feedPadding"]) == (("12px", "12px") if width == 320 else ("18px", "20px")), layout
    assert not problems(result), problems(result)


def test_project_owner_can_share_and_viewer_can_read_the_project(browser, cdp_process, live):
    owner = "project-share-owner"
    viewer = "project-share-viewer"
    uid = live.add_user(owner)
    live.add_user(viewer)
    pid, cid = f"shared-{uid}", f"shared-chat-{uid}"
    live_sql(live, "INSERT INTO chat_projects(id, user_id, name, created) VALUES (?, ?, 'Общий проект', 1)", (pid, uid))
    live_sql(live, "INSERT INTO chats(id, user_id, title, created, updated, project_id) VALUES (?, ?, 'Общий чат', 1, 1, ?)",
             (cid, uid, pid))
    result = browser.drive(live.url + "/", [*signin(owner), ("wait", READY),
        ("click", f".project-list li[data-pid='{pid}'] a"),
        ("click", "#chat-project-access"),
        ("wait", "document.querySelector('#chat-project-access-dialog [name=login]:not([disabled])') && "
         "!document.querySelector('#chat-project-access-dialog form').inert"),
        ("type", "#chat-project-access-dialog [name=login]", viewer),
        ("click", "#chat-project-access-dialog button[type=submit]"),
        ("wait", "document.querySelector('#chat-project-access-dialog [aria-label=\"Отозвать доступ · " + viewer + "\"]')"),
        ("click", "#chat-project-access-dialog .dialog-close"),
        ("wait", "document.querySelector('#chat-project-access')?.textContent === 'Доступ · 1'")], width=1280)
    assert not result.get("failed"), (result.get("failed"), result.get("where"), result.get("log"))
    assert not problems(result), problems(result)

    with cdp_process.isolated() as other:
        result = other.drive(live.url + "/", [*signin(viewer), ("wait", READY), ("click", "#chats-toggle"),
            ("click", f".project-list li[data-pid='{pid}'] a"),
            ("wait", "document.querySelector('#chat-project-access').hidden && document.querySelector('#chat-new').hidden"),
            ("click", '.project-actions [title="Файлы проекта"]'),
            ("wait", "document.querySelector('#chat-project-files:not([hidden]) #code-files')"),
            ("eval", "files", """['#code-new-file', '#chat-project-files-import', '#code-upload', '#code-new-folder',
                '#chat-project-files-zip', '#chat-all-files']
                .map(selector => Boolean(document.querySelector(selector).getClientRects().length))"""),
            ("click", "#chat-project-chat"),
            ("click", f".chat-item[data-chat='{cid}'] .chat-link"),
             ("wait", "document.querySelector('#chat-project-dialog-reader[open] h2')?.textContent === 'Общий чат'"),
             ("click", "#chat-project-dialog-reader .dialog-close"),
             ("eval", "private", f"location.hash = '#/chat?p={pid}&history=1&dialog={cid}'"),
             ("wait", "document.querySelector('#chat-project-dialog-reader[open] h2')?.textContent === 'Общий проект'"),
             ("click", "#chat-project-dialog-reader .dialog-close"),
             ("click", "#chat-project-leave"),
             ("wait", "document.querySelector('#chat-project-leave-dialog[open]')?.textContent.includes('Без проекта')"),
             ("click", "#chat-project-leave-dialog .btn-danger"),
             ("wait", f"location.hash.startsWith('#/chat?p=inbox-') && !document.querySelector('.project-list li[data-pid={pid}]')")],
            width=320, mobile=True)
    assert not result.get("failed"), (result.get("failed"), result.get("where"), result.get("log"))
    assert result["values"]["files"] == [False, False, False, False, True, True]
    assert not problems(result), problems(result)


@pytest.mark.parametrize("width", [320, 1280])
def test_each_project_restores_its_own_tabs_and_last_selection(browser, live, width):
    mobile = width == 320
    login = f"project-tabs-{width}"
    uid = live.add_user(login)
    inbox, other = f"inbox-{uid}", f"other-{uid}"
    live_sql(live, "INSERT INTO chat_projects(id, user_id, name, created) VALUES (?, ?, 'Другой проект', 1)", (other, uid))
    for cid, project in [("a1", inbox), ("a2", inbox), ("a3", inbox), ("b1", other)]:
        live_sql(live, "INSERT INTO chats(id, user_id, title, created, updated, project_id) VALUES (?, ?, ?, 1, 1, ?)",
                 (f"{cid}-{uid}", uid, cid, project))
    a1, a2, b1 = (f"{cid}-{uid}" for cid in ("a1", "a2", "b1"))
    old = json.dumps({"user": uid, "ids": [a1, b1, a2]})
    init = f"""if (location.pathname === '/' && !sessionStorage.getItem('legacy-tabs-seeded')) {{
      sessionStorage.setItem('legacy-tabs-seeded', '1');
      localStorage.setItem('studio-chat-tabs', {json.dumps(old)});
    }}"""
    drawer = [("click", "#chats-toggle")] if mobile else []
    tab = "#chat-tabbar .code-tab"
    active = f"document.querySelector('{tab}[aria-selected=true]')?.dataset.chat"
    restored = f"[...document.querySelectorAll('{tab}')].map(node => node.dataset.chat)"
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("wait", f"JSON.stringify({restored}) === JSON.stringify({json.dumps([a1, a2])})"),
        ("eval", "open_counts", """[...document.querySelectorAll('.project-list .code-project-count')].map(el => el.textContent)"""),
        ("click", f"{tab}[data-chat='{a1}']"), ("wait", f"{active} === '{a1}'"),
        ("click", "#chat-tab-add"),
        ("wait", "document.querySelector('.project-history:not([hidden]) .chat-item')"
         " && document.querySelector('#chat-tab-add[aria-pressed=true]')"),
        ("eval", "picker", "document.querySelector('.project-history #chat-new').textContent"),
        *drawer, ("click", f".project-list li[data-pid='{other}'] a"), ("wait", f"{active} === '{b1}'"),
        ("eval", "other_tabs", restored),
        *drawer, ("click", f".project-list li[data-pid='{inbox}'] a"), ("wait", f"{active} === '{a1}'"),
        ("eval", "inbox_tabs", restored),
        ("eval", "reload_project", f"history.replaceState(history.state, '', '#/chat?p={inbox}'); location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"
         f" && location.hash === '#/chat/{a1}' && {active} === '{a1}'"),
        *drawer, ("click", f".project-list li[data-pid='{other}'] a"), ("wait", f"{active} === '{b1}'"),
        ("click", f"{tab}[data-chat='{b1}'] .code-tab-close"),
        ("wait", "document.querySelector('.project-history:not([hidden]) .chat-item')"
         f" && !document.querySelector(\".project-list li[data-pid='{other}'] .code-project-count\")"),
        ("eval", "after_close", restored),
    ], width=width, mobile=mobile, init=init)
    assert not result.get("failed"), (result.get("failed"), result.get("where"), result.get("log"))
    assert result["values"]["open_counts"] == ["2", "1"]
    assert result["values"]["picker"] == "Создать новый чат"
    assert result["values"]["other_tabs"] == [b1]
    assert result["values"]["inbox_tabs"] == [a1, a2]
    assert result["values"]["after_close"] == []
    assert not problems(result), problems(result)
