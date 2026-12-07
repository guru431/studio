"""Операции дерева на телефоне и широком экране через сервер и подставной мост."""

import pytest

from fake_bridge import FakeMachine, pid
from test_ui_browser import (CLICKS, CODE_CHAT_A, READY, browser, code_chat, code_item, code_online, code_tab,
                             code_three, live, problems, set_value, signin)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]


def menu(path):
    return ("click", f'#code-files li[data-path="{path}"] > .code-file-menu')


def action(name):
    return ("click", f'#code-file-actions [data-action="{name}"]')


def exists(path):
    return f'!!document.querySelector(\'#code-files li[data-path="{path}"]\')'


DONE = ("wait", "!document.querySelector('#code-file-operation[open]') && !document.querySelector('#code-files[aria-busy]')")


def test_agent_file_tabs_return_after_chat_and_other_project(browser, live):
    login = "agent-file-tabs"
    live.add_user(login)
    machine = code_three()
    machine.projects["alpha"]["files"] = {"one.txt": b"one", "two.md": b"# Two"}
    machine.projects["beta"]["files"] = {"elsewhere.txt": b"other project"}
    machine.file_operations = True
    aid, server = code_online(live, login, machine)
    table = "document.querySelector('.code-file-table')"
    active = "document.querySelector('.file-tabbar [aria-selected=true]')?.textContent.trim()"
    tabs = "document.querySelectorAll('.file-tabbar [role=tab]').length"
    try:
        result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            ("click", "#code-tab-files"), ("wait", exists("one.txt")),
            ("click", code_item("one.txt")), ("wait", f"{active} === 'one.txt'"),
            ("click", code_item("two.md")), ("wait", "document.querySelector('#code-md h1')?.textContent === 'Two'"),
            ("eval", "filesOnly", "!document.querySelector('.code-tabs-host').getClientRects().length"),
            ("eval", "menuFits", f"""(() => {{ const table = {table}.getBoundingClientRect();
                const menu = document.querySelector('#code-files li[data-name="two.md"] > .code-file-menu').getBoundingClientRect();
                return menu.width >= 28 && menu.right <= table.right; }})()"""),
            ("click", "#code-files-select"), ("click", ".code-files-selection button:first-of-type"),
            ("eval", "selected", "document.querySelectorAll('#code-files .code-file-check:checked').length"),
            ("click", "#code-tab-chat"), ("wait", "document.querySelector('.code-tabs-host').getClientRects().length"),
            ("click", "#code-tab-files"), ("wait", f"{active} === 'two.md' && {tabs} === 2"),
            ("eval", "other", f"location.hash = '#/code/{aid}/{pid('beta')}?tab=files'"),
            ("wait", exists("elsewhere.txt")), ("eval", "isolated", f"{tabs} === 0"),
            ("eval", "back", f"location.hash = '#/code/{aid}/{pid('alpha')}?tab=files'"),
            ("wait", f"{active} === 'two.md' && {tabs} === 2 && document.querySelector('#code-md h1')"),
            ("click", '.file-tabbar [title="one.txt"]'), ("wait", "document.querySelector('#code-editor')?.value === 'one'")],
            width=1280)
    finally:
        server.stop()
    assert not result.get("failed"), result
    values = result["values"]
    assert values["filesOnly"] and values["menuFits"] and values["isolated"] and values["selected"] == 2


def test_file_table_sorts_selects_folders_and_keeps_editor_state(browser, live):
    login = "file-workspace"
    live.add_user(login)
    script = b"if ($true) {\r\n    Write-Output '<img src=x>'\r\n}\r\n"
    project = {"files": {"docs/report.txt": b"report", "run.ps1": script, "a.json": b"{}", "readme.md": b"# Intro"},
               "dirs": {"empty"}}
    machine = FakeMachine({"alpha": project})
    machine.file_operations = True
    aid, server = code_online(live, login, machine)
    order = "[...document.querySelectorAll('#code-files > li[data-name]')].map(row => row.dataset.name)"
    editor = "document.querySelector('#code-editor')"
    info = "document.querySelector('.code-editor-info').textContent"
    highlight = "document.querySelector('.code-editor-highlight .hljs-keyword')"
    try:
        result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            ("wait", exists("run.ps1")), ("click", '.code-file-column[data-sort="size"]'),
            ("eval", "ascending", order), ("click", '.code-file-column[data-sort="size"]'),
            ("eval", "descending", order), ("click", '.code-file-column[data-sort="ext"]'),
            ("eval", "byExtension", order),
            ("eval", "icons", """(() => {
                const icons = [...document.querySelectorAll('#code-files > li:not(.dir) .code-file-icon')];
                return [new Set(icons.map(icon => icon.firstElementChild.innerHTML)).size,
                    new Set(icons.map(icon => getComputedStyle(icon).color)).size];
            })()"""),
            ("eval", "extensionGap", """(() => {
                const row = document.querySelector('#code-files li[data-path="run.ps1"]');
                return row.querySelector('.code-file-ext').getBoundingClientRect().left
                    - row.querySelector('.code-file-menu').getBoundingClientRect().right;
            })()"""),
            ("click", "#code-files-select"), ("click", '#code-files li[data-path="docs"] > input'),
            ("click", '#code-files li[data-path="empty"] > input'),
            ("click", '#code-files li[data-path="a.json"] > input'),
            ("eval", "selection", "document.querySelectorAll('.code-file-check:checked').length"),
            ("click", ".code-files-selection .btn-danger"),
            ("eval", "confirmation", "document.querySelector('#code-file-selection-delete').textContent"),
            ("click", "#code-file-selection-delete .btn-danger"), ("wait", "!" + exists("docs") + " && !" + exists("empty")),
            ("click", code_item("readme.md")), ("wait", "document.querySelector('#code-md h1')"),
            ("click", code_item("run.ps1")), ("wait", f"{highlight}?.textContent === 'if'"),
            ("eval", "sourceSafe", "!document.querySelector('.code-editor-highlight img')"),
            ("eval", "lineNumbers", "document.querySelector('.code-editor-numbers').textContent"),
            ("eval", "caret", f"{editor}.setSelectionRange(14, 14)"),
            ("wait", f"{info}.includes('Строка 2, столбец 2')"),
            ("eval", "status", info),
            set_value("#code-editor", "if ($false) {}"),
            ("wait", "document.querySelector('.code-editor-highlight').textContent === 'if ($false) {}'"),
            ("eval", "closeAllSize", """(() => {
                const button = document.querySelector('#code-close-all-files');
                const box = getComputedStyle(button);
                const small = parseFloat(box.getPropertyValue('--h-sm'));
                return parseFloat(box.width) > small && parseFloat(box.height) > small
                    && button.querySelector('svg').getBoundingClientRect().width >= 18;
            })()"""),
            ("click", "#code-close-all-files"), ("click", "#code-unsaved .dialog-close"),
            ("eval", "keptTabs", "document.querySelectorAll('.file-tabbar [role=tab]').length"),
            ("eval", "draft", f"{editor}.value"),
            ("click", "#code-close-all-files"), ("click", "#code-unsaved-leave"),
            ("wait", "document.querySelector('.file-tabs').hidden && document.querySelector('#code-file').hidden")], width=1280)
    finally:
        server.stop()
    assert not result.get("failed"), result
    values = result["values"]
    assert values["ascending"] == ["docs", "empty", "a.json", "readme.md", "run.ps1"]
    assert values["descending"] == ["docs", "empty", "run.ps1", "readme.md", "a.json"]
    assert values["byExtension"] == ["docs", "empty", "a.json", "readme.md", "run.ps1"]
    assert values["icons"] == [3, 3] and values["extensionGap"] >= 8
    assert values["selection"] == 3 and "со всем содержимым" in values["confirmation"]
    assert values["sourceSafe"] and values["lineNumbers"] == "1\n2\n3\n4"
    assert all(text in values["status"] for text in ("Строк: 4", "CRLF", "UTF-8"))
    assert values["keptTabs"] == 2 and values["draft"] == "if ($false) {}"
    assert values["closeAllSize"]
    assert project["files"] == {"run.ps1": script, "readme.md": b"# Intro"}
    assert not problems(result), problems(result)


@pytest.mark.parametrize("width", [320, 1280])
def test_tree_create_rename_move_delete_and_unsaved_guard(browser, live, width, tmp_path):
    login = f"file-operations-{width}"
    live.add_user(login, theme="dark" if width == 320 else "light")
    machine = FakeMachine({"alpha": {"files": {"src/app.txt": b"original", "dest/keep.txt": b"keep"}}})
    machine.file_operations = True
    aid, server = code_online(live, login, machine)
    try:
        result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            ("wait", exists("src")),
            ("click", "#code-new-folder"), set_value("#code-file-operation-path", "new"),
            ("click", "#code-file-operation-submit"), DONE, ("wait", exists("new")),
            ("click", code_item("src")), ("wait", exists("src/app.txt")),
            ("click", "#code-new-file"), set_value("#code-file-operation-path", "draft.txt"),
            ("click", "#code-file-operation-submit"), DONE, ("wait", exists("src/draft.txt")),
            menu("src/draft.txt"), action("rename"), set_value("#code-file-operation-path", "renamed.txt"),
            ("click", "#code-file-operation-submit"), DONE, ("wait", exists("src/renamed.txt")),
            menu("src/renamed.txt"), action("move"), set_value("#code-file-operation-path", "new/renamed.txt"),
            ("click", "#code-file-operation-submit"), DONE,
            ("click", code_item("new")), ("wait", exists("new/renamed.txt")),
            ("eval", "scroll", "document.querySelector('.code-file-table').scrollLeft = 0"),
            ("eval", "menuFits", """(() => {
              const b = document.querySelector('#code-files li[data-path="new/renamed.txt"] > .code-file-menu').getBoundingClientRect();
              const table = document.querySelector('.code-file-table').getBoundingClientRect();
              return b.width >= 28 && b.left >= table.left && b.right <= Math.min(table.right, innerWidth);
            })()"""),
            ("screenshot", str(tmp_path / f"file-tree-operations-{width}.png")),
            ("click", code_item("renamed.txt")), ("wait", "document.querySelector('#code-editor')"),
            set_value("#code-editor", "unsaved"),
            ("click", "#code-open-file-actions"), action("rename"), set_value("#code-file-operation-path", "saved.txt"),
            ("click", "#code-file-operation-submit"),
            ("wait", "document.querySelector('#code-file-operation-error').textContent.includes('Сначала сохраните')"),
            ("eval", "kept", "document.querySelector('#code-editor').value"),
            ("click", "#code-file-operation .dialog-close"), ("click", "#code-save"),
            ("wait", "document.querySelector('#code-file-status').textContent === 'Сохранено'"),
            ("click", "#code-open-file-actions"), action("rename"), set_value("#code-file-operation-path", "saved.txt"),
            ("click", "#code-file-operation-submit"), DONE,
            ("wait", "document.querySelector('#code-editor')?.getAttribute('aria-label') === 'saved.txt'"),
            ("eval", "renamedContent", "document.querySelector('#code-editor').value"),
            ("click", "#code-open-file-actions"), action("delete"),
            ("eval", "confirm", "document.querySelector('#code-file-operation').textContent"),
            ("click", "#code-file-operation .dialog-close"),
            ("eval", "cancelKept", "document.querySelector('#code-editor').value"),
            ("click", "#code-open-file-actions"), action("delete"),
            ("click", "#code-file-operation-submit"), DONE,
            ("wait", "document.querySelector('#code-file').hidden"),
            menu("src/app.txt"), action("move"), set_value("#code-file-operation-path", "dest/keep.txt"),
            ("click", "#code-file-operation-submit"),
            ("wait", "document.querySelector('#code-file-operation-error').textContent.includes('уже существует')"),
            ("click", "#code-file-operation .dialog-close"),
            menu("src"), action("delete"),
            ("eval", "recursive", "document.querySelector('#code-file-operation').textContent"),
            ("screenshot", str(tmp_path / f"file-delete-confirm-{width}.png")),
            ("click", "#code-file-operation-submit"), DONE,
            ("wait", "!" + exists("src")),
            ("eval", "overflow", "document.documentElement.scrollWidth > innerWidth")],
            width=width, mobile=width == 320)
    finally:
        server.stop()
    assert not result.get("failed"), result
    values = result["values"]
    assert values["menuFits"] and not values["overflow"]
    assert values["kept"] == values["renamedContent"] == values["cancelKept"] == "unsaved"
    assert "без возможности отмены" in values["confirm"]
    assert "всё её содержимое" in values["recursive"]
    assert machine.projects["alpha"]["files"] == {"dest/keep.txt": b"keep"}
    assert len([r for r in machine.requests if r["op"] == "file_operation" and r["operation"] == "delete"]) == 2
    errors = problems(result)
    assert len(errors) == 1 and "409 (Conflict)" in errors[0] and "/files/operate" in errors[0], errors


def test_old_bridge_keeps_reading_without_mutation_controls(browser, live):
    login = "file-operations-old"
    live.add_user(login)
    machine = FakeMachine({"alpha": {"files": {"a.txt": b"old bridge"}}})
    aid, server = code_online(live, login, machine)
    try:
        result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            ("wait", exists("a.txt")),
            ("eval", "hidden", """['#code-new-file', '#code-new-folder', '#code-upload', '.code-files-search']
                .every(selector => document.querySelector(selector).hidden)"""),
            ("click", "#code-files-select"), ("click", '#code-files li[data-path="a.txt"] > input'),
            ("eval", "readOnlySelection", """document.querySelector('.code-files-selection .btn-danger').hidden
                && !document.querySelector('.code-files-selection button:nth-of-type(2)').disabled"""),
            menu("a.txt"), ("eval", "actions", "[...document.querySelectorAll('#code-file-actions [data-action]')].map(b => b.dataset.action)"),
            ("click", "#code-file-actions .dialog-close"),
            ("click", code_item("a.txt")), ("wait", "document.querySelector('#code-editor')"),
            ("eval", "content", "document.querySelector('#code-editor').value")])
    finally:
        server.stop()
    assert not result.get("failed"), result
    assert result["values"]["hidden"] and result["values"]["readOnlySelection"] and result["values"]["content"] == "old bridge"
    assert result["values"]["actions"] == ["download"]      # скачать файл можно и старым мостом (`raw`)
    assert not problems(result), problems(result)


def test_phone_searches_contents_downloads_and_uploads_with_replace_confirmation(browser, live, tmp_path):
    login = "file-search-upload"
    live.add_user(login, theme="dark")
    machine = FakeMachine({"alpha": {"files": {"src/app.py": "print('hello')\n# найди меня\n".encode(),
                                               "build/out.bin": b"\x00\x01\x02"}}})
    machine.file_operations = machine.file_upload = machine.file_search = True
    aid, server = code_online(live, login, machine)
    pick = """(() => { const dt = new DataTransfer(); dt.items.add(new File(['%s'], 'заметка.txt'));
      const input = document.querySelector('#code-upload-input'); input.files = dt.files;
      input.dispatchEvent(new Event('change')); return true; })()"""
    try:
        result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            ("wait", exists("src")),
            set_value("#code-files-search", "НАЙДИ"), ("click", "#code-files-search-go"),
            ("wait", "document.querySelector('#code-files-found .code-found-item')"),
            ("eval", "found", "document.querySelector('#code-files-found').textContent"),
            ("screenshot", str(tmp_path / "file-search-320.png")),
            ("click", "#code-files-found .code-found-item"),
            ("wait", "document.querySelector('#code-editor')?.selectionEnd > 0"),
            ("eval", "line", "(e => e.value.slice(e.selectionStart, e.selectionEnd))(document.querySelector('#code-editor'))"),
            ("click", "#code-path .code-path-link"), ("wait", "document.querySelector('#code-file').hidden"),
            ("click", code_item("build")), ("wait", exists("build/out.bin")),
            ("eval", "spy", CLICKS), ("eval", "blobs", """(() => { const real = URL.createObjectURL;
              URL.createObjectURL = (blob) => { window.lastBlob = blob; return real(blob); }; return true; })()"""),
            menu("build/out.bin"), action("download"), ("wait", "window.clicked.length === 1"),
            ("eval", "bytes", "window.lastBlob.arrayBuffer().then(b => [...new Uint8Array(b)])"),
            ("eval", "named", "window.clicked[0][1]"),
            menu("build"), action("upload"), ("eval", "first", pick % "первая"),
            ("wait", exists("build/заметка.txt")),
            menu("build"), action("upload"), ("eval", "second", pick % "вторая"),
            ("wait", "document.querySelector('#code-upload-exists[open]')"),
            ("eval", "ask", "document.querySelector('#code-upload-exists').textContent"),
            ("click", "#code-upload-replace"),
            ("wait", "document.querySelector('#code-upload-status').textContent.includes('build/заметка.txt')"),
            ("eval", "overflow", "document.documentElement.scrollWidth > innerWidth")], width=320, mobile=True)
    finally:
        server.stop()
    assert not result.get("failed"), result
    values = result["values"]
    assert "src/app.py:2" in values["found"] and "# найди меня" in values["found"]
    assert values["line"] == "# найди меня"
    assert values["bytes"] == [0, 1, 2] and values["named"] is True
    assert "заметка.txt" in values["ask"] and not values["overflow"]
    assert machine.projects["alpha"]["files"]["build/заметка.txt"] == "вторая".encode()
    uploads = [r for r in machine.requests if r["op"] == "file_upload"]
    assert [r["replace"] for r in uploads] == [False, False, True]
    errors = problems(result)
    assert len(errors) == 1 and "409 (Conflict)" in errors[0] and "/files/upload" in errors[0], errors


def test_moving_parent_retargets_editor_and_unrelated_operations_keep_draft(browser, live):
    login = "file-operations-parent"
    live.add_user(login)
    machine = FakeMachine({"alpha": {"files": {"src/a.txt": b"original", "dest/keep.txt": b"keep", "other.txt": b"other"}}})
    machine.file_operations = True
    aid, server = code_online(live, login, machine)
    try:
        result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            ("wait", exists("src")), ("click", code_item("src")), ("wait", exists("src/a.txt")),
            ("click", code_item("a.txt")), ("wait", "document.querySelector('#code-editor')"),
            menu("src"), action("move"), set_value("#code-file-operation-path", "dest/moved"),
            ("click", "#code-file-operation-submit"), DONE, ("wait", exists("dest/moved/a.txt")),
            ("wait", "document.querySelector('#code-editor')?.value === 'original'"),
            ("eval", "path", "document.querySelector('#code-path').textContent"),
            set_value("#code-editor", "after move"), ("click", "#code-save"),
            ("wait", "document.querySelector('#code-file-status').textContent === 'Сохранено'"),
            ("click", code_item("other.txt")), ("wait", "document.querySelector('#code-editor')?.value === 'other'"),
            set_value("#code-editor", "draft"), ("click", "#code-new-file"),
            set_value("#code-file-operation-path", "extra.txt"), ("click", "#code-file-operation-submit"), DONE,
            ("wait", exists("extra.txt")), ("eval", "afterCreate", "document.querySelector('#code-editor').value"),
            menu("extra.txt"), action("delete"), ("click", "#code-file-operation-submit"), DONE,
            ("wait", "!" + exists("extra.txt")), ("eval", "afterDelete", "document.querySelector('#code-editor').value")], width=1280)
    finally:
        server.stop()
    assert not result.get("failed"), result
    assert "dest" in result["values"]["path"] and "moved" in result["values"]["path"]
    assert result["values"]["afterCreate"] == result["values"]["afterDelete"] == "draft"
    assert machine.projects["alpha"]["files"] == {"dest/moved/a.txt": b"after move", "dest/keep.txt": b"keep", "other.txt": b"other"}
    assert not problems(result), problems(result)
