from test_ui_browser import (
    API, CODE_ACTIVE_TAB, CODE_APP, CODE_CHATS_SPY, CODE_CHAT_A, CODE_CHAT_B, CODE_CHAT_C,
    CODE_CONFLICT, CODE_COUNTS, CODE_FAST_IDLE, CODE_FILE_NAMES, CODE_FILE_STATUS, CODE_FOCUS,
    CODE_LOCK_NOW, CODE_MARK, CODE_MSGS, CODE_PANEL_OPEN, CODE_PATH, CODE_PIN, CODE_PIN_SHOWN,
    CODE_PLACE, CODE_PROJECTS, CODE_SLOW_OPEN, CODE_STEPS, CODE_STORED, CODE_TABS, CODE_UNLOAD_ASKS,
    CODE_UNSAVED, LOCK_OPEN, NO_OVERFLOW, PASSKEY_READY, PHONE, READY, add_gateway, browser, code_chat,
    code_files_machine, code_free_machine, code_from_list, code_from_menu, code_item, code_loaded,
    code_machine, code_online, code_open, code_permission, code_project, code_requests, code_root_names,
    code_send, code_session, code_start_elsewhere, code_tab, code_tab_click, code_tab_ready, code_three,
    code_workspace_rows, enroll_live, fake_bridge, go, hide, json, known_refusals, later, live,
    live_sql, open_new_chat, phone_with_key, problems, pytest, pytestmark, set_value, settled, show,
    signin, threading, time, wait_for,
)


def test_code_late_closed_answer_does_not_pull_the_owner_back(browser, live):
    """Ответ 409 closed на «Остановить» пришёл, когда владелец уже ушёл из чата в другой раздел: страница его
    никуда не уводит."""
    login = "code-late"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [{"k": "text", "text": "Работаю"}]
    aid, sb = code_online(live, login, machine)
    late = """(() => { const real = window.fetch; window.fetch = (u, o) => String(u).endsWith('/stop')
      ? new Promise((r) => setTimeout(r, 500)).then(() => new Response(JSON.stringify({ detail: { code: 'closed',
        message: 'компьютер закрыт' } }), { status: 409, headers: { 'content-type': 'application/json' } }))
      : real(u, o); return true; })()"""
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *code_send("Работай"), ("wait", "document.querySelector('#code-chat').dataset.running === '1'"),
            ("eval", "late", late), ("click", "#code-stop"), *go("chat"),
            ("eval", "hash", settled("location.hash", 1200))], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["hash"] == "#/chat"
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_draft_goes_once_the_turn_is_accepted_even_after_leaving(browser, live):
    """«Отправить», и сразу уход из чата, пока ответ ещё не пришёл: запрос не обрывается, ход принят — черновика
    больше нет, и вернувшись в чат, задание в поле снова не появится (второй раз его не отправить по ошибке)."""
    from fake_bridge import pid
    login = "code-sent"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [{"k": "text", "text": "Работаю"}]
    aid, sb = code_online(live, login, machine)
    # ответ на ход приходит странице на 800 мс позже; оборванный за это время запрос — AbortError, как у fetch
    slow = """(() => { const real = window.fetch; window.fetch = (u, o) => !String(u).endsWith('/turn') ? real(u, o)
      : real(u, o).then((r) => new Promise((ok, fail) => setTimeout(() => (o && o.signal && o.signal.aborted
        ? fail(new DOMException('aborted', 'AbortError')) : ok(r)), 800))); return true; })()"""
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            ("eval", "slow", slow), *code_send("Один раз"), *go("chat"),
            ("wait", "location.hash === '#/chat'"), ("eval", "pause", settled("true", 1200)),
            *go(f"code/{aid}/{pid('alpha')}/{CODE_CHAT_A}"), code_loaded(CODE_CHAT_A),
            ("eval", "field", "document.querySelector('#code-text').value")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["field"] == ""
    assert len(code_requests(machine, "turn")) == 1 and CODE_CHAT_A in machine.running
    assert not known_refusals(problems(r), 409), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_code_compact_header_and_git_file_tree(browser, live, width):
    """Компактная шапка без кнопок создания; дерево раскрывается на месте и помечает изменения Git."""
    from test_codex import CATALOG
    login = f"code-tree-{width}"
    live.add_user(login, theme="dark" if width == 320 else "light")
    machine = code_files_machine()
    machine.codex = CATALOG
    machine.projects["alpha"]["git"] = {
        "branch": "stage-5g", "upstream": "origin/stage-5g", "ahead": 2, "behind": 1,
        "files": [{"path": "src/app.py", "status": " M"}, {"path": "src/lib/util.py", "status": "??"},
                  {"path": "README.md", "status": "M "}]}
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            ("wait", "!!document.querySelector('#code-files > li[data-name=\"README.md\"]')"),
            ("wait", "document.querySelector('#code-repo-status')?.textContent.includes('stage-5g')"),
            ("eval", "header", "document.querySelector('#code-repo-status').textContent"),
            ("eval", "duplicates", "document.querySelectorAll('#code-chats .code-new-chat').length"),
            ("eval", "oneLine", "!document.querySelector('.code-starts')"),
            ("eval", "gitBeforeControls", "(() => { const g = document.querySelector('#code-repo-status').getBoundingClientRect();"
                                             " const c = document.querySelector('.code-views').getBoundingClientRect();"
                                             " return g.right <= c.left && Math.abs(g.top + g.height/2 - c.top - c.height/2) < 2; })()"),
            ("click", code_item("src")), ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("eval", "rootStays", "!!document.querySelector(\"#code-files > li[data-name='README.md']\")"),
            ("eval", "expanded", "document.querySelector(\"#code-files li[data-name='src']\").getAttribute('aria-expanded')"),
            ("eval", "modified", "document.querySelector(\"#code-files li[data-path='src/app.py'] .code-file-git\").textContent"),
            ("eval", "parentMark", "document.querySelector(\"#code-files li[data-path='src'] .code-file-git\").textContent"),
            ("click", code_item("lib")), ("wait", "document.querySelector(\"#code-files li[data-name='util.py']\")"),
            ("eval", "untracked", "document.querySelector(\"#code-files li[data-path='src/lib/util.py'] .code-file-git\").textContent"),
            ("eval", "fits", NO_OVERFLOW),
            ("click", code_item("src")),
            ("eval", "collapsed", "document.querySelector(\"#code-files li[data-name='src'] > ul\").hidden"),
            ("click", code_item("src")),
            ("eval", "nestedKept", "document.querySelector(\"#code-files li[data-name='lib']\").getAttribute('aria-expanded')")],
            width=width, mobile=width == 320)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert "stage-5g*" in v["header"] and "↑2" in v["header"] and "↓1" in v["header"]
    assert v["duplicates"] == 0 and (width == 320 or v["oneLine"])
    assert v["gitBeforeControls"]
    assert v["rootStays"] and v["expanded"] == "true" and v["modified"] == "M"
    assert v["parentMark"] == "•" and v["untracked"] == "U" and v["fits"]
    assert v["collapsed"] and v["nestedKept"] == "true"
    assert [q["path"] for q in code_requests(machine, "files")] == ["", "src", "src/lib"]
    assert not problems(r), problems(r)


def test_code_git_refresh_updates_tree_without_losing_the_editor(browser, live):
    """Сохранение обновляет общий статус; внешняя правка добавляет файл в раскрытое дерево, редактор остаётся."""
    login = "code-tree-refresh"
    live.add_user(login)
    machine = code_files_machine()
    project = machine.projects["alpha"]
    save = machine._op_save
    read_git = machine._op_git

    def changed(req, events):
        result = save(req, events)
        project["git"]["files"] = [{"path": "src/app.py", "status": " M"}]
        return result

    def external_commit(req, events):
        if len(code_requests(machine, "git")) >= 3:
            project["files"]["src/new.py"] = b"new = 1\n"
            project["git"] = {"branch": "release", "upstream": None, "ahead": 0, "behind": 0,
                              "files": [{"path": "src/new.py", "status": "??"}]}
        return read_git(req, events)

    machine._op_save = changed
    machine._op_git = external_commit
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            code_root_names(5), ("click", code_item("src")),
            ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("click", code_item("app.py")), ("wait", "document.querySelector('#code-editor')"),
            set_value("#code-editor", "print('saved')\n"),
            ("click", code_item("src")), ("eval", "kept", "document.querySelector('#code-editor').value"),
            ("eval", "noDialog", f"!{CODE_UNSAVED}"), ("click", code_item("src")),
            ("click", "#code-save"),
            ("wait", "document.querySelector('#code-repo-status').textContent.includes('main*')"
                     " && document.querySelector(\"li[data-path='src/app.py'] > button\").dataset.git === 'modified'"),
            ("click", "#code-repo-status"),
            ("wait", "document.querySelector('#code-git .code-git-branch')?.textContent === 'release'"
                     " && document.querySelector(\"li[data-path='src/new.py']\")"),
            ("eval", "header", "document.querySelector('#code-repo-status').textContent"),
            ("click", "#code-tab-files"),
            ("wait", "document.querySelector('#code-tab-files').getAttribute('aria-selected') === 'true'"
                     " && document.querySelector('#code-files').getClientRects().length > 0"),
            ("eval", "editor", "document.querySelector('#code-editor').value"),
            ("eval", "mark", "document.querySelector(\"li[data-path='src/new.py'] .code-file-git\").textContent"),
            ("eval", "oldClean", "document.querySelector(\"li[data-path='src/app.py'] > button\").dataset.git"),
            ("eval", "focus", "document.querySelector(\"li[data-path='src'] > button\").focus()"),
            ("press", "ArrowRight"),
            ("wait", "document.activeElement.closest('li')?.dataset.path === 'src/lib'"),
            ("eval", "keyChild", "document.activeElement.closest('li').dataset.path"),
            ("press", "ArrowLeft"),
            ("eval", "keyParent", "document.activeElement.closest('li').dataset.path")], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["kept"] == v["editor"] == "print('saved')\n" and v["noDialog"]
    assert "release*" in v["header"] and v["mark"] == "U" and v["oldClean"] == ""
    assert v["keyChild"] == "src/lib" and v["keyParent"] == "src"
    assert not problems(r), problems(r)


def test_code_tree_refresh_closed_keeps_unsaved_text_for_the_pin(browser, live):
    """Фоновое обновление дерева получило closed: PIN возвращает несохранённый текст с прежней версией."""
    login = "code-tree-pin"
    live.add_user(login)
    machine = code_files_machine()
    read_git = machine._op_git

    def close_before_refresh(req, events):
        if len(code_requests(machine, "git")) == 2:
            machine.projects["alpha"]["git"]["files"] = [{"path": "src/app.py", "status": " M"}]
            machine.pin = CODE_PIN
            machine.open_sessions.clear()
        return read_git(req, events)

    machine._op_git = close_before_refresh
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            code_root_names(5), ("click", code_item("src")),
            ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("click", code_item("app.py")), ("wait", "document.querySelector('#code-editor')"),
            set_value("#code-editor", "print('unsaved')\n"),
            ("eval", "refresh", "document.dispatchEvent(new Event('visibilitychange'))"),
            ("wait", CODE_PIN_SHOWN), ("type", "#code-pin-input", CODE_PIN), ("click", "#code-pin-open"),
            ("wait", "document.querySelector('#code-editor')?.value === \"print('unsaved')\\n\""),
            ("click", "#code-save"), ("wait", f"{CODE_FILE_STATUS} === 'Сохранено'")], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert machine.projects["alpha"]["files"]["src/app.py"] == b"print('unsaved')\r\n"
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_files_open_edit_and_save(browser, live):
    """«Файлы»: корень (папки сначала), папка src, app.py в моноширинном редакторе; правка — «Сохранить» →
    «Сохранено», у машины новые байты с прежними концами строк \\r\\n, второе сохранение — с новым version; путь
    — только в теле запросов: ни в адресе, ни в хранилищах; 320 px без прокрутки вбок."""
    from fake_bridge import _version, pid
    login = "code-files"
    live.add_user(login)
    machine = code_files_machine()
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            code_root_names(5), ("eval", "root", CODE_FILE_NAMES), ("eval", "rootPath", CODE_PATH),
            ("click", code_item("src")), ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("eval", "src", CODE_FILE_NAMES), ("eval", "srcPath", CODE_PATH),
            ("click", code_item("app.py")), ("wait", "document.querySelector('#code-editor')"),
            ("eval", "text", "document.querySelector('#code-editor').value"),
            ("eval", "filePath", CODE_PATH),
            ("eval", "save", "document.querySelector('#code-save').textContent"),
            ("eval", "mono", "getComputedStyle(document.querySelector('#code-editor')).fontFamily"),
            ("eval", "fits", NO_OVERFLOW),
            set_value("#code-editor", "print(1)\nprint(3)\n"), ("click", "#code-save"),
            ("wait", f"{CODE_FILE_STATUS} !== ''"), ("eval", "status", CODE_FILE_STATUS),
            set_value("#code-editor", "print(4)\n"), ("eval", "cleared", CODE_FILE_STATUS), ("click", "#code-save"),
            ("wait", f"{CODE_FILE_STATUS} === 'Сохранено'"),
            ("eval", "hash", "location.hash"), ("eval", "stored", CODE_STORED),
            ("click", "#code-path .code-path-link"), code_root_names(5),
            ("eval", "back", CODE_PATH)], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["root"] == ["src", "README.md", "a.pdf", "big.txt", "bin.dat"] and v["rootPath"] == ["alpha"]
    assert v["src"] == ["src", "lib", "app.py", "README.md", "a.pdf", "big.txt", "bin.dat"] and v["srcPath"] == ["alpha", "src"]
    assert v["text"] == "print(1)\nprint(2)\n" and v["filePath"] == ["alpha", "src", "app.py"]
    assert v["save"] == "Сохранить" and "monospace" in v["mono"] and v["fits"] is True
    assert v["status"] == "Сохранено" and v["cleared"] == ""
    assert v["hash"] == f"#/code/{aid}/{pid('alpha')}?tab=files"
    assert "app.py" not in v["stored"] and "print" not in v["stored"]
    assert v["back"] == ["alpha"]
    assert machine.projects["alpha"]["files"]["src/app.py"] == b"print(4)\r\n"
    saves = code_requests(machine, "save")
    assert [(q["path"], q["text"], q["version"]) for q in saves] == [
        ("src/app.py", "print(1)\r\nprint(3)\r\n", _version(CODE_APP)),
        ("src/app.py", "print(4)\r\n", _version(b"print(1)\r\nprint(3)\r\n"))]
    listed = [q["path"] for q in code_requests(machine, "files")]
    assert listed[:2] == ["", "src"] and len(listed) >= 3 and all(path == "src" for path in listed[2:])
    assert [q["path"] for q in code_requests(machine, "read")] == ["src/app.py"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("choice", ["take", "overwrite"])
def test_code_file_conflict_is_said_in_words(browser, live, choice):
    """Файл открыт, а машина его меняет (его поправил Claude): «Сохранить» — 409 conflict, слова из «Текстов»;
    на машине — её правка, в редакторе — своя; сравнение двух версий и выбор: взять версию компьютера (правка не
    сохраняется, файл не правлен) или сохранить свою поверх (второй save с version прочитанной заново)."""
    login = f"code-conflict-{choice}"
    live.add_user(login)
    machine = code_files_machine()
    read = machine._op_read

    def read_then_change(req, events):
        out = read(req, events)
        machine.projects["alpha"]["files"]["src/app.py"] = b"x = 1\ny = 2\nprint('claude')\n"
        return out

    machine._op_read = read_then_change
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            code_root_names(5), ("click", code_item("src")),
            ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("click", code_item("app.py")), ("wait", "document.querySelector('#code-editor')"),
            set_value("#code-editor", "x = 1\ny = 2\nprint('мой')\n"), ("click", "#code-save"),
            ("wait", f"{CODE_FILE_STATUS} !== ''"), ("eval", "status", CODE_FILE_STATUS),
            ("eval", "error", "document.querySelector('#code-file-status').classList.contains('error')"),
            ("eval", "text", "document.querySelector('#code-editor').value"),
            ("wait", "document.querySelector('#code-conflict')"),
            ("eval", "diff", "document.querySelector('#code-conflict .code-diff-unified').textContent"),
            ("eval", "rows", "[...document.querySelectorAll('#code-conflict .code-diff-unified .code-change-line')].map((n) =>"
                     " [n.classList[1], n.querySelector('.code-change-number').textContent, n.lastChild.textContent])"),
            ("eval", "fits", NO_OVERFLOW), ("click", f"#code-conflict-{choice}"),
            ("wait", "!document.querySelector('#code-conflict')"),
            ("wait", f"![{json.dumps(CODE_CONFLICT)}, ''].includes({CODE_FILE_STATUS})"),
            ("eval", "after", "document.querySelector('#code-editor').value"),
            ("eval", "final", CODE_FILE_STATUS)], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["status"] == CODE_CONFLICT and v["error"] is True and v["fits"] is True
    assert v["text"] == "x = 1\ny = 2\nprint('мой')\n"
    assert "print('claude')" in v["diff"] and "print('мой')" in v["diff"]
    # неизменённые строки целого файла — контекст с номерами строк, а не заголовки
    assert v["rows"] == [["context", "1", "x = 1"], ["context", "2", "y = 2"],
                         ["removed", "3", "print('claude')"], ["added", "3", "print('мой')"]]
    saves = code_requests(machine, "save")
    if choice == "take":
        assert v["after"] == "x = 1\ny = 2\nprint('claude')\n" and v["final"] == "Открыта версия компьютера"
        assert machine.projects["alpha"]["files"]["src/app.py"] == b"x = 1\ny = 2\nprint('claude')\n"
        assert len(saves) == 1
    else:
        assert v["after"] == "x = 1\ny = 2\nprint('мой')\n" and v["final"] == "Сохранено"
        assert machine.projects["alpha"]["files"]["src/app.py"] == "x = 1\ny = 2\nprint('мой')\n".encode()
        assert len(saves) == 2 and saves[1]["version"] != saves[0]["version"]
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_unsaved_edit_asks_before_leaving(browser, live, tmp_path):
    """Правка не сохранена, а уходят на папку (путь) или вкладку — окно студии «Изменения не сохранены»:
    «Остаться» — файл и правка на месте; «Уйти без сохранения» — правка отброшена. Сохранённое — без окна."""
    login = "code-unsaved"
    live.add_user(login)
    machine = code_files_machine()
    aid, sb = code_online(live, login, machine)
    editor = "document.querySelector('#code-editor').value"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            code_root_names(5), ("click", code_item("src")),
            ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("click", code_item("app.py")), ("wait", "document.querySelector('#code-editor')"),
            set_value("#code-editor", "print('правка')\n"),
            ("click", "#code-path .code-path-link"), ("wait", CODE_UNSAVED),
            ("eval", "dialog", """(() => { const d = document.querySelector('#code-unsaved');
              return [d.querySelector('h2').textContent, [...d.querySelectorAll('.actions button')].map((b) => b.textContent)]; })()"""),
            ("eval", "fits", NO_OVERFLOW),
            ("click", "#code-unsaved .dialog-close"), ("wait", f"!{CODE_UNSAVED}"),
            ("eval", "stayed", f"[{editor}, !document.querySelector('#code-file').hidden]"),
            ("click", "#code-repo-status"), ("wait", "document.querySelector('#code-git-dialog:popover-open')"),
            ("eval", "gitKeepsFile", f"[{editor}, !{CODE_UNSAVED}, location.hash.endsWith('?tab=files')]"),
            ("click", "#code-repo-status"), ("wait", "!document.querySelector('#code-git-dialog')"),
            ("click", "#code-tab-chat"), ("wait", CODE_UNSAVED),
            ("click", "#code-unsaved-leave"),
            ("wait", f"!{CODE_UNSAVED} && document.querySelector('#code-tab-chat').getAttribute('aria-selected') === 'true'"),
            ("click", "#code-tab-files"),
            ("wait", "document.querySelector('#code-tab-files').getAttribute('aria-selected')==='true' && document.querySelector('#code-editor').getBoundingClientRect().width>0"),
            ("eval", "reverted", editor), set_value("#code-editor", "print('ещё')\n"),
            ("screenshot", str(tmp_path / 'unsaved-return.png')), ("click", "#code-path .code-path-link"),
            ("wait", CODE_UNSAVED), ("click", "#code-unsaved-save"), code_root_names(5),
            ("eval", "noDialog", f"!{CODE_UNSAVED}")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["dialog"] == ["Изменения не сохранены", ["Остаться", "Уйти без сохранения", "Сохранить и перейти"]] and v["fits"] is True
    assert v["stayed"] == ["print('правка')\n", True]
    assert v["gitKeepsFile"] == ["print('правка')\n", True, True]
    assert v["reverted"] == "print(1)\nprint(2)\n" and v["noDialog"] is True
    assert [q["text"] for q in code_requests(machine, "save")] == ["print('ещё')\r\n"]
    assert not known_refusals(problems(r), 409), problems(r)             # git: у проекта нет репозитория


def test_code_unsaved_edit_survives_a_project_link(browser, live):
    """Правка не сохранена, а уходят по ссылке проекта в панели или в другой раздел студии: адрес возвращается, окно
    «Изменения не сохранены»; «Остаться» — файл, правка и адрес на месте; «Уйти без сохранения» — туда, куда шли.
    Закрытие вкладки с правкой — beforeunload; без правки и после ухода — нет."""
    from fake_bridge import pid
    login = "code-unsaved-level"
    live.add_user(login)
    machine = code_files_machine()
    machine.projects["beta"] = {"files": {}, "chats": {}}
    aid, sb = code_online(live, login, machine)
    here = f"#/code/{aid}/{pid('alpha')}?tab=files"
    editor = "document.querySelector('#code-editor')?.value"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            code_root_names(5), ("click", code_item("src")),
            ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("click", code_item("app.py")), ("wait", "document.querySelector('#code-editor')"),
            ("eval", "clean", CODE_UNLOAD_ASKS),
            set_value("#code-editor", "print('правка')\n"), ("eval", "dirty", CODE_UNLOAD_ASKS),
            ("click", "#code-panel-toggle"), ("wait", CODE_PANEL_OPEN),
            ("click", f"#code-projects li[data-pid='{pid('beta')}'] a"), ("wait", CODE_UNSAVED),
            ("eval", "asked", "location.hash"),
            ("click", "#code-unsaved .dialog-close"), ("wait", f"!{CODE_UNSAVED}"),
            ("eval", "stayed", f"[location.hash, {editor}, document.querySelector('#code-place .code-place-project').textContent]"),
            *go("chat"), ("wait", CODE_UNSAVED),
            ("eval", "kept", "[location.hash, document.querySelector('#rail .tab[aria-current=page]').dataset.section]"),
            ("click", "#code-unsaved-leave"),
            ("wait", "location.hash === '#/chat'"
                     " && document.querySelector('#rail .tab[aria-current=page]')?.dataset.section === 'chat'"
                     " && !document.querySelector('#code-editor')"),
            ("eval", "left", CODE_UNLOAD_ASKS)], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["clean"] is False and v["dirty"] is True
    assert v["asked"] == here and v["stayed"] == [here, "print('правка')\n", "alpha"]
    assert v["kept"] == [here, "code"] and v["left"] is False
    assert code_requests(machine, "save") == []
    assert not problems(r), problems(r)


def test_code_unsaved_edit_back_and_stay_keeps_the_history(browser, live):
    """Ревью: «Назад» с несохранённой правкой и «Остаться» писали адрес файла в прежнюю запись истории — запись, с
    которой пришли к файлу, пропадала. Теперь «Остаться» — файл, правка и адрес на месте, записей столько же;
    «Сохранить» и снова «Назад» — проект, откуда пришли."""
    from fake_bridge import pid
    login = "code-unsaved-back"
    live.add_user(login)
    machine = code_files_machine()
    machine.projects["beta"] = {"files": {}, "chats": {}}
    aid, sb = code_online(live, login, machine)
    here = f"#/code/{aid}/{pid('alpha')}?tab=files"
    editor = "document.querySelector('#code-editor')?.value"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "beta"),
            ("click", "#code-panel-toggle"), ("wait", CODE_PANEL_OPEN), *code_project(aid, "alpha"),
            ("click", "#code-tab-files"),
            code_root_names(5), ("click", code_item("src")),
            ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("click", code_item("app.py")), ("wait", "document.querySelector('#code-editor')"),
            set_value("#code-editor", "print('правка')\n"),
            ("eval", "length", "window.length0 = history.length"),
            ("eval", "back", "history.back()"), ("wait", CODE_UNSAVED),
            ("click", "#code-unsaved .dialog-close"), ("wait", f"!{CODE_UNSAVED}"),
            ("eval", "stayed", f"[location.hash, {editor}, history.length === window.length0]"),
            ("click", "#code-save"), ("wait", f"{CODE_FILE_STATUS} === 'Сохранено'"),
            ("eval", "again", "history.back()"),
            ("wait", f"location.hash === '#/code/{aid}/{pid('beta')}' && !!document.querySelector('#code-chats')"),
            ("eval", "landed", f"[location.hash, !{CODE_UNSAVED}]")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["stayed"] == [here, "print('правка')\n", True]
    assert v["landed"] == [f"#/code/{aid}/{pid('beta')}", True]
    assert [q["text"] for q in code_requests(machine, "save")] == ["print('правка')\r\n"]
    assert not problems(r), problems(r)


def test_code_unsaved_edit_back_to_another_section_keeps_the_history(browser, live):
    """«Назад» с несохранённой правкой ведёт на запись другого раздела (чат): метку записи ставит роутер app.js
    всем разделам, и «Остаться» не затирает запись чата; «Сохранить» и снова «Назад» — чат."""
    from fake_bridge import pid
    login = "code-unsaved-back-chat"
    live.add_user(login)
    machine = code_files_machine()
    aid, sb = code_online(live, login, machine)
    files = f"#/code/{aid}/{pid('alpha')}?tab=files"
    editor = "document.querySelector('#code-editor')?.value"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            code_root_names(5), *go("chat"), ("wait", "location.hash === '#/chat'"),
            ("eval", "go", f"location.hash = '{files}'"), code_root_names(5), ("click", code_item("src")),
            ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("click", code_item("app.py")), ("wait", "document.querySelector('#code-editor')"),
            set_value("#code-editor", "print('правка')\n"),
            ("eval", "back", "history.back()"), ("wait", CODE_UNSAVED),
            ("click", "#code-unsaved .dialog-close"), ("wait", f"!{CODE_UNSAVED}"),
            ("eval", "stayed", f"[location.hash, {editor}]"),
            ("click", "#code-save"), ("wait", f"{CODE_FILE_STATUS} === 'Сохранено'"),
            ("eval", "again", "history.back()"), ("wait", "location.hash === '#/chat'"),
            ("eval", "landed", f"[location.hash, !{CODE_UNSAVED}]")], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["stayed"] == [files, "print('правка')\n"]
    assert v["landed"] == ["#/chat", True]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("claude_edits", [False, True])
def test_code_save_on_a_closed_computer_keeps_the_edit_through_the_pin(browser, live, claude_edits):
    """Студия заперлась с правленым файлом: «Сохранить» — отпирание, 409 closed, панель PIN; верный PIN — снова
    «Файлы» с этим файлом и правкой, version — прежний; «Сохранить» — у машины новые байты. Поправил файл за это
    время Claude — 409 conflict, его правка цела. Правки нет ни в хранилищах, ни в адресе."""
    from fake_bridge import _version, pid
    login = f"code-save-pin-{int(claude_edits)}"
    live.add_user(login)
    machine = code_files_machine()
    machine.pin = CODE_PIN
    handle = machine.handle
    expired = [False]

    def claude_then(req):                    # отказ closed «Сохранить» — и Claude правит файл, пока вводят PIN
        if req.get('op') == 'save' and not expired[0]:
            expired[0] = True
            machine.open_sessions.clear()
        out = handle(req)
        if claude_edits and req.get("op") == "save" and not out[0]["ok"]:
            machine.projects["alpha"]["files"]["src/app.py"] = b"print('claude')\n"
        return out

    machine.handle = claude_then
    aid, sb = code_online(live, login, machine)
    editor = "document.querySelector('#code-editor')?.value"
    try:
        r = browser.drive(live.url + "/", [*phone_with_key(login), *code_open(aid)[:-1],   # проект у машины один
            ("wait", f"document.querySelector(\"#code-projects li[data-pid='{pid('alpha')}']\")"),
            ("click", f"#code-projects li[data-pid='{pid('alpha')}'] a"),
            ("wait", "!!document.querySelector('#code-tab-files')"), ("click", "#code-tab-files"),
            code_root_names(5), ("click", code_item("src")),
            ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("click", code_item("app.py")), ("wait", "document.querySelector('#code-editor')"),
            set_value("#code-editor", "print('моё')\n"),
            ("eval", "lock", CODE_LOCK_NOW), ("click", "#code-save"),
            ("wait", LOCK_OPEN), ("wait", PASSKEY_READY), ("click", "#lock-open"), ("wait", f"!{LOCK_OPEN}"),
            ("wait", CODE_PIN_SHOWN),
            ("type", "#code-pin-input", CODE_PIN), ("click", "#code-pin-open"),
            ("wait", f"{editor} === \"print('моё')\\n\""),
            ("eval", "where", f"[location.hash, {CODE_PATH}]"),
            ("eval", "stored", f"{CODE_STORED}.includes('моё')"),
            ("click", "#code-save"), ("wait", f"{CODE_FILE_STATUS} !== ''"),
            ("eval", "status", CODE_FILE_STATUS)], **PHONE)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["where"] == [f"#/code/{aid}/{pid('alpha')}?tab=files", ["alpha", "src", "app.py"]]
    assert v["stored"] is False
    saves = code_requests(machine, "save")              # первый — отказ closed, второй — после PIN
    if claude_edits:
        assert v["status"] == CODE_CONFLICT
        assert machine.projects["alpha"]["files"]["src/app.py"] == b"print('claude')\n"
        assert [q["version"] for q in saves] == [_version(CODE_APP)] * 2     # не version перечитанного файла
    else:
        assert v["status"] == "Сохранено"
        assert machine.projects["alpha"]["files"]["src/app.py"] == "print('моё')\r\n".encode()
        assert [(q["text"], q["version"]) for q in saves] == [("print('моё')\r\n", _version(CODE_APP))] * 2
    assert not known_refusals(problems(r), 409, 423), problems(r)


def test_project_markdown_resolves_headings_and_loads_only_local_images(browser, live):
    result = browser.drive(live.url + "/", [*signin(), ("wait", READY), ("eval", "render", r"""(async () => {
      const {renderProjectMarkdown} = await import('/static/js/code-markdown.js');
      const host = document.createElement('section');
      document.body.append(host);
      const controller = new AbortController();
      const loaded = [], revoked = [];
      const revoke = URL.revokeObjectURL.bind(URL);
      URL.revokeObjectURL = url => { revoked.push(url); revoke(url); };
      try {
        const source = '# Intro\n\n# Intro\n\n[Outside](../../elsewhere.txt)\n\n'
          + '![Local](logo.svg)\n\n![External](https://img.example.net/logo.svg)';
        const svg = new Blob(['<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>'], {type:'image/svg+xml'});
        await renderProjectMarkdown(host, source, {source:'docs/readme.md', signal:controller.signal,
          valid:() => !controller.signal.aborted, open:() => {}, image:async path => { loaded.push(path); return svg; }});
        await new Promise(resolve => requestAnimationFrame(resolve));
        const blob = host.querySelector('img')?.src;
        const data = {headings:[...host.querySelectorAll('h1')].map(h=>h.dataset.heading),
          outside:host.querySelector('a')?.hasAttribute('href'), external:host.querySelector('.code-md-external-image')?.href,
          images:host.querySelectorAll('img').length, loaded};
        controller.abort();
        return {...data, released:!!blob && revoked.includes(blob)};
      } finally { controller.abort(); URL.revokeObjectURL = revoke; host.remove(); }
    })()""")])
    assert not result.get("failed"), result
    assert result["values"]["render"] == {"headings": ["intro", "intro-1"], "outside": False,
        "external": "https://img.example.net/logo.svg", "images": 1, "loaded": ["docs/logo.svg"], "released": True}
    assert not problems(result), problems(result)


def test_code_markdown_and_pdf_view(browser, live):
    """README.md: сначала «Разметка» с h1, затем «Исходный»; a.pdf — страница картинкой, «›» — «Страница 2 из 2»,
    прежний blob URL освобождён (и при уходе со страницы файла); двоичный и больше 2 МиБ — слова. Широкий экран:
    список папки рядом с файлом."""
    login = "code-view"
    live.add_user(login)
    machine = code_files_machine()
    aid, sb = code_online(live, login, machine)
    spy = """(() => { window.revoked = []; const real = URL.revokeObjectURL.bind(URL);
      URL.revokeObjectURL = (u) => { window.revoked.push(u); real(u); }; return true; })()"""
    page_is = ("document.querySelector('#code-pdf-page')?.textContent === 'Страница {n} из 2'"
               " && document.querySelector('#code-pdf img').complete"
               " && document.querySelector('#code-pdf img').naturalWidth > 0")
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            code_root_names(5), ("eval", "spy", spy),
            ("click", code_item("README.md")), ("wait", "document.querySelector('#code-editor')"),
            ("eval", "modes", "[...document.querySelectorAll('#code-md-view button')].map((b) => [b.textContent,"
                              " b.getAttribute('aria-pressed')])"),
            ("eval", "listShown", "getComputedStyle(document.querySelector('#code-files')).display !== 'none'"),
            ("wait", "document.querySelector('#code-md h1')"),
            ("eval", "md", "[document.querySelector('#code-md h1').textContent,"
                           " document.querySelector('#code-md strong').textContent,"
                           " document.querySelector('#code-editor').hidden]"),
            ("click", "#code-md-view [data-mode='text']"),
            ("eval", "textAgain", "[document.querySelector('#code-editor').hidden, document.querySelector('#code-md').hidden]"),
            ("click", code_item("README.md")), ("wait", "document.querySelector('#code-md h1')"),
            ("eval", "reopened", "document.querySelector('#code-editor').hidden && !document.querySelector('#code-md').hidden"),
            ("click", code_item("a.pdf")), ("wait", page_is.format(n=1)),
            ("eval", "first", "[document.querySelector('#code-pdf img').src, document.querySelector('#code-pdf-prev').disabled,"
                              " document.querySelector('#code-pdf-next').disabled,"
                              " document.querySelector('#code-pdf-prev').textContent,"
                              " document.querySelector('#code-pdf-next').textContent]"),
            ("click", "#code-pdf-next"), ("wait", page_is.format(n=2)),
            ("eval", "second", "[document.querySelector('#code-pdf img').src, document.querySelector('#code-pdf-prev').disabled,"
                               " document.querySelector('#code-pdf-next').disabled, [...window.revoked]]"),
            ("eval", "fits", NO_OVERFLOW),
            ("click", code_item("bin.dat")), ("wait", f"{CODE_FILE_STATUS} !== ''"),
            ("eval", "binary", CODE_FILE_STATUS), ("eval", "revoked", "window.revoked"),
            ("eval", "noEditor", "!document.querySelector('#code-editor')"),
            ("click", code_item("big.txt")), ("wait", f"{CODE_FILE_STATUS} !== ''"),
            ("eval", "large", CODE_FILE_STATUS)])
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["modes"] == [["Разметка", "true"], ["Исходный", "false"]] and v["listShown"] is True
    assert v["md"] == ["Заголовок", "жирный", True] and v["textAgain"] == [False, True]
    assert v["reopened"] is True
    first, second = v["first"], v["second"]
    assert first[0].startswith("blob:") and first[1:] == [True, False, "‹", "›"]
    assert second[0].startswith("blob:") and second[0] != first[0] and second[1:3] == [False, True]
    assert second[3] == [first[0]]                           # прежняя страница освобождена
    assert v["revoked"] == [first[0], second[0]] and v["fits"] is True
    assert v["binary"] == "Двоичный файл — не открывается" and v["noEditor"] is True
    assert v["large"] == "Файл больше 2 МиБ — не открывается"
    assert [q["path"] for q in code_requests(machine, "raw")] == ["a.pdf"]          # листание — из памяти службы
    assert not known_refusals(problems(r), 413, 415), problems(r)


def test_code_large_text_preview_pages_without_editing(browser, live):
    login = "code-large-view"
    live.add_user(login)
    machine = code_files_machine()
    machine.file_read_parts = True
    # Символ занимает две единицы UTF-16 и пересекает границу первой страницы.
    sample = "x" * (64 * 1024 - 1) + "😀" + "page two\n"
    machine.projects["alpha"]["files"]["big.txt"] = sample.encode() + b"x" * (4 * 1024 * 1024) + b"END"
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            code_root_names(5), ("click", code_item("big.txt")), ("wait", "document.querySelector('.code-text-page')"),
            ("eval", "first", """(() => { const editor = document.querySelector('#code-editor');
              return [editor.readOnly, editor.value.endsWith('😀'), !document.querySelector('#code-save')]; })()"""),
            ("click", ".code-pdf-nav button:last-child"),
            ("eval", "second", "document.querySelector('#code-editor').value.startsWith('page two')"),
            ("eval", "last", """(() => { const page = document.querySelector('.code-text-page');
              page.value = page.max; page.dispatchEvent(new Event('change'));
              return document.querySelector('#code-editor').value.endsWith('END'); })()""")])
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["first"] == [True, True, True]
    assert r["values"]["second"] and r["values"]["last"]
    assert [q["offset"] for q in code_requests(machine, "read_part")] == [0, 4 * 1024 * 1024]


def test_code_git_panel(browser, live):
    """«Git»: ветка, «впереди на N» / «позади на N» при upstream, изменённые файлы; чистый без upstream — «Изменений
    нет»; не репозиторий — «Не репозиторий git»."""
    from fake_bridge import FakeMachine, pid
    login = "code-git"
    live.add_user(login)
    machine = FakeMachine(projects={
        "alpha": {"git": {"branch": "main", "upstream": "origin/main", "ahead": 2, "behind": 1,
                          "files": [{"path": "src/app.py", "status": "M"}, {"path": "новое/очень-длинное-имя-файла-без-"
                                    "пробелов-которое-не-влезет-в-узкий-экран.txt", "status": "??"}]}},
        "beta": {"git": None},
        "gamma": {"git": {"branch": "work", "upstream": None, "ahead": 0, "behind": 0, "files": []}}})
    aid, sb = code_online(live, login, machine)
    head = """(() => { const g = document.querySelector('#code-git');
      return [g.querySelector('.code-git-head').firstChild.textContent, g.querySelector('.code-git-branch').textContent,
        g.querySelector('.code-git-ahead')?.textContent ?? null, g.querySelector('.code-git-behind')?.textContent ?? null]; })()"""
    rows = "[...document.querySelectorAll('#code-git .code-git-files li')].map((li) => [li.querySelector('.code-git-status').textContent, li.querySelector('.code-git-path').textContent])"

    def project_git(name):
        return [*go(f"code/{aid}/{pid(name)}"),
                ("wait", f"document.querySelector('#code-place .code-place-project')?.textContent === '{name}'"),
                ("click", "#code-repo-status")]

    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "git"),
            ("wait", "document.querySelector('#code-git .code-git-head')"),
            ("eval", "alpha", head), ("eval", "rows", rows), ("eval", "fits", NO_OVERFLOW),
            *project_git("gamma"), ("wait", "document.querySelector('#code-git .code-git-empty')"),
            ("eval", "gamma", head), ("eval", "empty", "document.querySelector('#code-git .code-git-empty').textContent"),
            *project_git("beta"), ("wait", "document.querySelector('#code-git .code-git-none')"),
            ("eval", "beta", "document.querySelector('#code-git').textContent")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["alpha"] == ["Ветка ", "main", "впереди на 2", "позади на 1"] and v["fits"] is True
    assert v["rows"] == [["M", "src/app.py"], ["??", "новое/очень-длинное-имя-файла-без-пробелов-которое-не-влезет-в-узкий-экран.txt"]]
    assert v["gamma"] == ["Ветка ", "work", None, None] and v["empty"] == "Изменений нет"
    assert v["beta"] == "Не репозиторий git"
    assert {q["project"] for q in code_requests(machine, "git")} == {pid("alpha"), pid("beta"), pid("gamma")}
    assert not known_refusals(problems(r), 409), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_code_git_compares_the_selected_file_and_opens_it(browser, live, width):
    from fake_bridge import FakeMachine

    login, path = f"code-git-compare-{width}", "src/app.py"
    live.add_user(login)
    comparison = {"before": "print('before')\n", "after": "print('after')\n", "exists": True}
    machine = FakeMachine(projects={"alpha": {"files": {path: comparison["after"].encode()},
        "git": {"branch": "main", "files": [{"path": path, "status": "M"}]},
        "git_comparisons": {path: comparison}}})
    machine.git_compare = True
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "files"),
            ("click", "#code-repo-status"), ("wait", "document.querySelector('#code-git-dialog:popover-open')"),
            ("click", "#code-git button.code-git-path"),
            ("wait", "document.querySelector('#code-git-compare .code-change-line.removed')"),
            ("eval", "heading", "document.querySelector('#code-git-compare-title .code-git-compare-summary').textContent"),
            ("eval", "diff", "['removed', 'added'].map(kind => document.querySelector("
                             "`#code-git-compare .code-change-line.${kind} .code-change-code`).textContent)"),
            ("click", "#code-git-open-file"),
            ("wait", "!document.querySelector('#code-git-dialog') && document.querySelector('#code-editor')?.value === \"print('after')\\n\"")],
            width=width, mobile=width == 320)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["diff"] == ["print('before')", "print('after')"]
    assert r["values"]["heading"] == f"{path} · Изменённый фрагмент · +1 −1"
    assert [q["path"] for q in code_requests(machine, "git_compare")] == [path]
    assert not problems(r), problems(r)


def test_git_hides_zero_ahead_behind(browser, live):
    """«Git» при upstream: нулевые «впереди на 0» и «позади на 0» не показываются, ненулевые — да."""
    from fake_bridge import FakeMachine, pid
    login = "code-git-zero"
    live.add_user(login)
    clean = {"branch": "main", "upstream": "origin/main", "ahead": 0, "behind": 0, "files": []}
    machine = FakeMachine(projects={"alpha": {"git": {**clean, "behind": 3}}, "beta": {"git": clean}})
    aid, sb = code_online(live, login, machine)
    marks = """(() => { const g = document.querySelector('#code-git');
      return [g.querySelector('.code-git-upstream')?.textContent ?? null, g.querySelector('.code-git-ahead')?.textContent ?? null,
        g.querySelector('.code-git-behind')?.textContent ?? null, g.querySelector('.code-git-head').textContent]; })()"""
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_tab(aid, "git"),
            ("wait", "document.querySelector('#code-git .code-git-head')"), ("eval", "alpha", marks),
            *go(f"code/{aid}/{pid('beta')}"),
            ("wait", "document.querySelector('#code-place .code-place-project')?.textContent === 'beta'"),
            ("click", "#code-repo-status"), ("wait", "document.querySelector('#code-git .code-git-head')"),
            ("eval", "beta", marks)], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["alpha"] == ["origin/main", None, "позади на 3", "Ветка mainorigin/mainпозади на 3"]
    assert v["beta"] == ["origin/main", None, None, "Ветка mainorigin/main"]
    assert not problems(r), problems(r)


def test_code_step_file_link_opens_the_file(browser, live):
    """Шаг Edit с file_path внутри проекта — «Открыть файл»: вкладка «Файлы», папка файла и сам файл в редакторе;
    путь — не в адресе и не в хранилищах. Шаг с путём вне проекта — без ссылки."""
    from fake_bridge import T0, pid
    login = "code-step-file"
    live.add_user(login)
    step = {"id": "s1", "tool": "Edit", "text": "ok", "error": False,
            "input": {"file_path": "C:\\work\\projects\\alpha\\src\\app.py", "old_string": "2", "new_string": "3"}}
    outside = {"id": "s2", "tool": "Edit", "text": "ok", "error": False,
               "input": {"file_path": "C:\\work\\projects\\beta\\x.py", "old_string": "a", "new_string": "b"}}
    messages = [{"id": "m-0", "role": "user", "text": "Поправь", "steps": [], "time": T0},
                {"id": "m-1", "role": "assistant", "text": "Готово.", "steps": [step, outside], "time": T0}]
    machine = code_files_machine({CODE_CHAT_A: code_session("Чат A", messages=messages)})
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            ("eval", "steps", CODE_STEPS),
            ("click", ".code-step-file"), ("wait", "document.querySelector('#code-editor')"),
            ("eval", "tab", "document.querySelector('#code-tab-files').getAttribute('aria-selected')"),
            ("eval", "text", "document.querySelector('#code-editor').value"),
            ("eval", "path", CODE_PATH), ("eval", "hash", "location.hash"), ("eval", "stored", CODE_STORED),
            ("eval", "fits", NO_OVERFLOW)], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["steps"] == [["Edit", "C:\\work\\projects\\alpha\\src\\app.py", "ok", False, "Открыть файл"],
                          ["Edit", "C:\\work\\projects\\beta\\x.py", "ok", False, None]]
    assert v["tab"] == "true" and v["text"] == "print(1)\nprint(2)\n"
    assert v["path"] == ["alpha", "src", "app.py"] and v["fits"] is True
    assert v["hash"] == f"#/code/{aid}/{pid('alpha')}?tab=files"
    assert "app.py" not in v["stored"]
    assert [q["path"] for q in code_requests(machine, "files")] == ["", "src"]    # раскрывает дерево до файла
    assert [q["path"] for q in code_requests(machine, "read")] == ["src/app.py"]
    assert not problems(r), problems(r)


def test_code_tabs_open_from_the_menu_and_switch(browser, live):
    """Сессия из списка — первая вкладка; «+» — меню остальных сессий проекта, выбранная — новой вкладкой в конце и
    активной; нажатие на вкладку — её чат с историей. Смена вкладки заменяет запись истории: «Назад» — к прежнему
    проекту, а не к прежней вкладке."""
    from fake_bridge import pid
    login = "code-tabs"
    live.add_user(login)
    machine = code_three()
    aid, sb = code_online(live, login, machine)
    alpha = pid("alpha")
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "beta"),
            ("wait", "!!document.querySelector('#code-chats')"), *code_project(aid, "alpha"),
            ("eval", "len0", "history.length"),
            *code_from_list(CODE_CHAT_A), ("eval", "hashA", "location.hash"),
            ("click", "#code-tab-add"), ("wait", "document.querySelector('#code-tab-menu li[data-chat]')"),
            ("eval", "menu", "[document.querySelector('#code-tab-menu #code-new-chat')?.textContent,"
                             " [...document.querySelectorAll('#code-tab-menu li[data-chat]')].map((li) => li.dataset.chat)]"),
            ("click", f"#code-tab-menu li[data-chat='{CODE_CHAT_B}'] .code-chat-link"), code_tab_ready(CODE_CHAT_B),
            ("eval", "menuGone", "!document.querySelector('#code-tab-menu li')"),
            ("eval", "tabs", CODE_TABS),
            *code_tab_click(CODE_CHAT_A), ("eval", "msgs", CODE_MSGS),
            ("eval", "hash", "location.hash"), ("eval", "len1", "history.length"),
            ("eval", "back", "history.back()"),
            ("wait", f"location.hash === '#/code/{aid}/{pid('beta')}' && !!document.querySelector('#code-chats')"),
            ("eval", "fits", NO_OVERFLOW)], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["hashA"] == f"#/code/{aid}/{alpha}/{CODE_CHAT_A}"
    assert v["menu"] == ["Claude", [CODE_CHAT_B, CODE_CHAT_C]] and v["menuGone"] is True
    assert v["tabs"] == [[CODE_CHAT_A, "Чат A", "false"], [CODE_CHAT_B, "Чат B", "true"]]
    assert v["msgs"] == [["user", "про A"]] and v["hash"] == f"#/code/{aid}/{alpha}/{CODE_CHAT_A}"
    assert v["len1"] == v["len0"] and v["fits"] is True
    assert not problems(r), problems(r)


def test_code_new_chat_is_a_tab(browser, live):
    """«Новый чат» из списка и из «+» — новая вкладка «Новый чат», активна; строка code_chats у каждого."""
    import db
    from fake_bridge import pid
    login = "code-new-tab"
    uid = live.add_user(login)
    aid, sb = code_online(live, login, code_three())
    new_tab = ("wait", f"{CODE_ACTIVE_TAB}?.length === 36 && {CODE_ACTIVE_TAB} === location.hash.split('/').pop()"
                       " && document.querySelector('#code-chat')?.dataset.chat === location.hash.split('/').pop()")
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "beta"),
            ("wait", "!!document.querySelector('#code-new-chat')"), ("click", "#code-new-chat"), new_tab,
            ("eval", "first", "window.firstTab = location.hash.split('/').pop()"),
            ("click", "#code-tab-add"), ("wait", "document.querySelector('#code-tab-menu #code-new-chat')"),
            ("click", "#code-tab-menu #code-new-chat"),
            ("wait", f"{CODE_ACTIVE_TAB} !== window.firstTab && document.querySelectorAll('#code-tabbar .code-tab').length === 2"),
            new_tab, ("eval", "tabs", CODE_TABS), ("eval", "fits", NO_OVERFLOW)], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    first, second = v["tabs"][0][0], v["tabs"][1][0]
    assert first == v["first"] and v["tabs"] == [[first, "Новый чат", "false"], [second, "Новый чат", "true"]]
    conn = db.connect(live.db_path)
    try:
        rows = {tuple(x) for x in conn.execute("SELECT session_id, project, state FROM code_chats WHERE user_id = ?", (uid,))}
    finally:
        conn.close()
    assert rows == {(first, pid("beta"), "open"), (second, pid("beta"), "open")} and v["fits"] is True
    assert not known_refusals(problems(r), 404), problems(r)          # история нового чата без хода — норма


def test_code_tab_close_picks_the_right_neighbour(browser, live):
    """[A, B, C], активна B: «×» B — активна C (справа); «×» C — A (слева); «×» A — сессии проекта во всю ширину.
    «×» сессию не закрывает: мосту ничего, в отметках студии «закрыт» нет, у машины все три."""
    import db
    from fake_bridge import pid
    login = "code-tab-close"
    uid = live.add_user(login)
    machine = code_three()
    aid, sb = code_online(live, login, machine)
    close = "#code-tabbar .code-tab[data-chat='{}'] .code-tab-close"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A), *code_from_menu(CODE_CHAT_B), *code_from_menu(CODE_CHAT_C),
            *code_tab_click(CODE_CHAT_B),
            ("click", close.format(CODE_CHAT_B)), code_tab_ready(CODE_CHAT_C), ("eval", "afterB", CODE_TABS),
            ("click", close.format(CODE_CHAT_C)), code_tab_ready(CODE_CHAT_A), ("eval", "afterC", CODE_TABS),
            ("click", close.format(CODE_CHAT_A)),
            ("wait", f"location.hash === '#/code/{aid}/{pid('alpha')}'"
                     " && document.querySelectorAll('#code-chats li[data-chat]').length === 3"),
            ("eval", "bar", "!document.querySelector('#code-tabbar .code-tab')")], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["afterB"] == [[CODE_CHAT_A, "Чат A", "false"], [CODE_CHAT_C, "Чат C", "true"]]
    assert v["afterC"] == [[CODE_CHAT_A, "Чат A", "true"]] and v["bar"] is True
    wait_for(lambda: code_workspace_rows(live, uid) == [])
    conn = db.connect(live.db_path)
    try:
        # живая служба общая для файла: «закрытые» других сценариев сюда не относятся
        assert conn.execute("SELECT count(*) FROM code_chats WHERE state = 'closed' AND user_id = ?",
                            (uid,)).fetchone()[0] == 0
    finally:
        conn.close()
    assert set(machine.projects["alpha"]["chats"]) == {CODE_CHAT_A, CODE_CHAT_B, CODE_CHAT_C}
    assert not problems(r), problems(r)


def test_code_tabs_are_restored_per_project(browser, live):
    """alpha — [A, B], beta — [C]: у каждого проекта свой ряд, переход между проектами его не трогает; страница
    заново — тот же проект, тот же ряд и активная вкладка."""
    from fake_bridge import pid
    login = "code-tabs-restore"
    uid = live.add_user(login)
    machine = code_three()
    machine.projects["beta"]["chats"] = {"d4444444-4444-4444-8444-444444444444": code_session("Чат D")}
    chat_d = "d4444444-4444-4444-8444-444444444444"
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A), *code_from_menu(CODE_CHAT_B),
            *code_project(aid, "beta"), *code_from_list(chat_d), ("eval", "beta", CODE_TABS),
            *code_project(aid, "alpha"), code_tab_ready(CODE_CHAT_B), ("eval", "alpha", CODE_TABS),
            *code_project(aid, "beta"), code_tab_ready(chat_d), ("eval", "beta2", CODE_TABS)], width=1280)
        assert not r.get("failed"), r
        wait_for(lambda: len(code_workspace_rows(live, uid)) == 2)
        again = browser.drive(live.url + "/#/code", [("wait", READY), code_tab_ready(chat_d),
            ("eval", "beta", CODE_TABS), ("eval", "hash", "location.hash"),
            *code_project(aid, "alpha"), code_tab_ready(CODE_CHAT_B), ("eval", "alpha", CODE_TABS)], width=1280)
    finally:
        sb.stop()
    assert not again.get("failed"), again
    v, w = r["values"], again["values"]
    assert v["beta"] == v["beta2"] == w["beta"] == [[chat_d, "Чат D", "true"]]
    assert v["alpha"] == w["alpha"] == [[CODE_CHAT_A, "Чат A", "false"], [CODE_CHAT_B, "Чат B", "true"]]
    assert w["hash"] == f"#/code/{aid}/{pid('beta')}/{chat_d}"
    assert not problems(again), problems(again)


def test_code_twenty_first_tab_pushes_out_the_leftmost(browser, live):
    """20 вкладок открыто; 21-я из «+» — в конце и активна, самая левая ушла."""
    from fake_bridge import pid
    login = "code-tabs-21"
    live.add_user(login)
    chats = [f"{i:08x}-1111-4111-8111-111111111111" for i in range(1, 22)]
    machine = code_free_machine({c: {**code_session(f"Сессия {i}"), "modified": 100 - i} for i, c in enumerate(chats)})
    aid, sb = code_online(live, login, machine)
    opens = "(async () => { for (const chat of %s) await %s.api('PATCH', '/api/code/workspace'," \
            " { op: 'open', aid: %d, pid: '%s', chat }); return true; })()" % (json.dumps(chats[:20]), API, aid, pid("alpha"))
    wheel = """(() => {
        const bar = document.querySelector('#code-tabbar');
        const before = bar.scrollLeft;
        const event = new WheelEvent('wheel', { deltaY: -120, cancelable: true });
        bar.dispatchEvent(event);
        return before > 0 && bar.scrollLeft < before && event.defaultPrevented;
    })()"""
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "opens", opens), *go("code"),
            code_tab_ready(chats[19]), ("eval", "before", "document.querySelectorAll('#code-tabbar .code-tab').length"),
            ("eval", "wheel", wheel), *code_from_menu(chats[20]), ("eval", "tabs", CODE_TABS)], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["before"] == 20 and v["wheel"] and [t[0] for t in v["tabs"]] == chats[1:]
    assert v["tabs"][-1] == [chats[20], "Сессия 20", "true"]
    assert not problems(r), problems(r)


def test_code_missing_session_tab_goes_away(browser, live):
    """Вкладка сессии, которой нет на машине (история — 404 not_found), уходит сама, активна соседняя. Сессия вне
    списка машины (старше 200 новейших) — вкладка «Сессия» остаётся, её история показана."""
    from fake_bridge import T0, pid
    login = "code-tab-gone"
    live.add_user(login)
    old = "0ff00000-0000-4000-8000-000000000000"
    gone = "9a900000-0000-4000-8000-000000000000"
    machine = code_three()
    machine.projects["alpha"]["chats"][old] = {**code_session("Старая", messages=[{"id": "m-0", "role": "user",
                                                                                  "text": "давно", "steps": [], "time": T0}]),
                                              "listed": False}
    aid, sb = code_online(live, login, machine)
    opens = "(async () => { for (const chat of %s) await %s.api('PATCH', '/api/code/workspace'," \
            " { op: 'open', aid: %d, pid: '%s', chat }); return true; })()" % (json.dumps([CODE_CHAT_A, gone]), API, aid,
                                                                              pid("alpha"))
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "opens", opens), *go("code"),
            code_tab_ready(CODE_CHAT_A), ("eval", "tabs", CODE_TABS), ("eval", "hash", "location.hash"),
            *go(f"code/{aid}/{pid('alpha')}/{old}"), code_tab_ready(old), ("eval", "old", CODE_TABS),
            ("eval", "msgs", CODE_MSGS)], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["tabs"] == [[CODE_CHAT_A, "Чат A", "true"]]
    assert v["hash"] == f"#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}"
    assert v["old"] == [[CODE_CHAT_A, "Чат A", "false"], [old, "Сессия", "true"]] and v["msgs"] == [["user", "давно"]]
    assert not known_refusals(problems(r), 404), problems(r)


def test_code_fast_tab_clicks_end_on_the_last(browser, live):
    """История A отвечает медленно: нажали A, затем сразу B — на экране B, ответ A её не перерисовывает."""
    login = "code-tab-race"
    live.add_user(login)
    aid, sb = code_online(live, login, code_three())
    slow = """(() => { const real = window.fetch; window.fetch = (u, o) => String(u).endsWith('/chats/%s')
      ? real(u, o).then((r) => new Promise((ok) => setTimeout(() => ok(r), 1500))) : real(u, o); return true; })()""" % CODE_CHAT_A
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A), *code_from_menu(CODE_CHAT_B), ("eval", "slow", slow),
            ("click", f"#code-tabbar .code-tab[data-chat='{CODE_CHAT_A}'] .code-tab-title"),
            ("click", f"#code-tabbar .code-tab[data-chat='{CODE_CHAT_B}'] .code-tab-title"),
            code_tab_ready(CODE_CHAT_B),
            ("eval", "after", settled(f"[{CODE_ACTIVE_TAB}, document.querySelector('#code-chat').dataset.chat,"
                                      f" {CODE_MSGS}, location.hash.split('/').pop()]", 2500))], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["after"] == [CODE_CHAT_B, CODE_CHAT_B, [["user", "про B"]], CODE_CHAT_B]
    assert not problems(r), problems(r)


def test_code_tab_opens_when_the_workspace_write_fails(browser, live):
    """Запись рабочего места отвечает 500: вкладка всё равно открылась и показывает чат; необработанных отказов нет."""
    login = "code-tab-ws-500"
    live.add_user(login)
    aid, sb = code_online(live, login, code_three())
    broken = """(() => { const real = window.fetch; window.fetch = (u, o) => String(u) === '/api/code/workspace'
      && o && o.method === 'PATCH' ? Promise.resolve(new Response('{}', { status: 500,
        headers: { 'content-type': 'application/json' } })) : real(u, o); return true; })()"""
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "broken", broken), *go("code"),
            *code_project(aid, "alpha"), *code_from_list(CODE_CHAT_A), *code_from_menu(CODE_CHAT_B),
            ("eval", "tabs", settled(CODE_TABS, 500))], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["tabs"] == [[CODE_CHAT_A, "Чат A", "false"], [CODE_CHAT_B, "Чат B", "true"]]
    assert not [p for p in problems(r) if "status of 500" not in p], problems(r)


@pytest.mark.parametrize("target", ["chat", "root"])
def test_code_unsaved_edit_asks_before_a_tab_switch(browser, live, target):
    """Вкладка «Чат» и переход к корню папки защищают несохранённую правку: «Остаться» — правка цела;
    «Уйти без сохранения» — выбранный чат или корневая папка."""
    login = "code-tab-unsaved-" + target
    live.add_user(login)
    machine = code_files_machine({CODE_CHAT_A: code_session("Чат A")})
    aid, sb = code_online(live, login, machine)
    editor = "document.querySelector('#code-editor')?.value"
    tab = "#code-tab-chat" if target == "chat" else "#code-path .code-path-link"
    ready = code_root_names(5) if target == "root" else code_tab_ready(CODE_CHAT_A)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A), ("click", "#code-tab-files"), code_root_names(5),
            ("eval", "selected", "[...document.querySelectorAll('#code-tabbar .code-tab')].map((t) => t.getAttribute('aria-selected'))"),
            ("click", code_item("src")), ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("click", code_item("app.py")), ("wait", "document.querySelector('#code-editor')"),
            set_value("#code-editor", "print('правка')\n"),
            ("click", tab), ("wait", CODE_UNSAVED), ("click", "#code-unsaved .dialog-close"), ("wait", f"!{CODE_UNSAVED}"),
            ("eval", "stayed", f"[{editor}, location.hash.endsWith('?tab=files')]"),
            ("click", tab), ("wait", CODE_UNSAVED), ("click", "#code-unsaved-leave"), ready,
            ("eval", "left", "document.querySelector('#code-file').hidden" if target == "root" else "location.hash.split('/').pop()")], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["selected"] == ["false"] and v["stayed"] == ["print('правка')\n", True]
    assert v["left"] == (True if target == "root" else CODE_CHAT_A)
    assert code_requests(machine, "save") == []
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_code_long_tab_titles_fit(browser, live, width):
    """Пять вкладок с названиями по 120 знаков: ряд — одна строка, страница не шире экрана; на телефоне ряд
    листается вбок, активная — в видимой части. У ряда и подписей нет вертикальной прокрутки."""
    from fake_bridge import pid
    login = f"code-tab-long-{width}"
    live.add_user(login)
    chats = [f"{i:08x}-2222-4222-8222-222222222222" for i in range(1, 6)]
    machine = code_free_machine({c: {**code_session(f"{i}-" + "длинное-название-сессии-" * 5), "modified": 100 - i}
                                 for i, c in enumerate(chats)})
    aid, sb = code_online(live, login, machine)
    opens = "(async () => { for (const chat of %s) await %s.api('PATCH', '/api/code/workspace'," \
            " { op: 'open', aid: %d, pid: '%s', chat }); return true; })()" % (json.dumps(chats), API, aid, pid("alpha"))
    shape = """(() => { const bar = document.querySelector('#code-tabbar'); const tabs = [...bar.querySelectorAll('.code-tab')];
      const tops = new Set(tabs.map((t) => Math.round(t.getBoundingClientRect().top)));
      const a = bar.querySelector('.code-tab[aria-selected=true]').getBoundingClientRect(); const b = bar.getBoundingClientRect();
      const title = tabs[0].querySelector('.code-tab-title');
      return [tops.size, bar.scrollWidth > bar.clientWidth, a.left >= b.left - 1 && a.right <= b.right + 1,
        title.scrollWidth > title.clientWidth, title.title.length > 100,
        b.top >= document.querySelector('.code-head').getBoundingClientRect().bottom]; })()"""
    vertical = """(() => {
      const root = document.documentElement, bar = document.querySelector('#code-tabbar');
      const titles = [...bar.querySelectorAll('.code-tab-title')];
      return [1, .85, .75].map(zoom => {
        root.style.setProperty('--font-scale', '1.5');
        root.style.setProperty('--ui-scale', zoom);
        root.style.zoom = zoom;
        return [getComputedStyle(bar).overflowY, bar.scrollTop, ...titles.map(title => title.scrollTop)];
      });
    })()"""
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "opens", opens), *go("code"),
            code_tab_ready(chats[4]), ("eval", "shape", settled(shape, 400)), ("eval", "fits", NO_OVERFLOW),
            ("eval", "vertical", vertical)],
            width=width, mobile=width < 760)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["shape"][0] == 1 and v["shape"][2:] == [True, True, True, True] and v["fits"] is True
    if width < 760:
        assert v["shape"][1] is True
    assert v["vertical"] == [["hidden", 0, 0, 0, 0, 0, 0]] * 3, v["vertical"]
    assert not problems(r), problems(r)


def test_code_tab_marks_follow_the_machine(browser, live):
    """Вкладки A и B, на экране A: на машине в B начался ход — у вкладки B метка «идёт ход» в пределах опроса
    (GET …/chats проекта раз в IDLE_POLL_SEC); агент спросил — «ждёт ответа»; ход кончился — меток нет."""
    login = "code-marks"
    live.add_user(login)
    machine = code_three()
    machine.passive_requests = True
    aid, sb = code_online(live, login, machine)
    mark = CODE_MARK.format(CODE_CHAT_B)

    def after_polls(n=2):
        start = len(code_requests(machine, "chats"))
        wait_for(lambda: len(code_requests(machine, "chats")) >= start + n, 60)

    def a_after_b():
        chats = [q.get("chat") for q in code_requests(machine, "watch")]
        return CODE_CHAT_B in chats and CODE_CHAT_A in chats[chats.index(CODE_CHAT_B):]

    def play():
        wait_for(a_after_b, 60)                 # на экране снова A, B — фоновая вкладка
        code_start_elsewhere(machine, CODE_CHAT_B, "Где-то ещё", [{"k": "text", "text": "работаю"}])
        after_polls()
        machine.running[CODE_CHAT_B]["asks"]["r1"] = code_permission("r1", False)
        after_polls()
        machine._finish(CODE_CHAT_B, [], {"k": "done", "status": "done"})

    player = threading.Thread(target=play, daemon=True)
    player.start()
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A), *code_from_menu(CODE_CHAT_B), *code_tab_click(CODE_CHAT_A),
            ("wait", f"{mark} === 'code-tab-mark running'"), ("eval", "label", f"document.querySelector(\"#code-tabbar"
                     f" .code-tab[data-chat='{CODE_CHAT_B}'] .code-tab-mark\").textContent"),
            ("wait", f"{mark} === 'code-tab-mark asking'"),
            ("wait", f"{mark} === null"),
            ("eval", "a", CODE_MARK.format(CODE_CHAT_A))], width=1280, init=CODE_FAST_IDLE)
        player.join(10)
        assert not player.is_alive(), "Проверка завершилась до окончания фонового хода"
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["label"] == "идёт ход" and r["values"]["a"] is None
    # Опрос меток и Git — фоновые просьбы; открытие проекта — нет.
    assert any(q.get("passive") is True for q in code_requests(machine, "chats"))
    assert any(q.get("passive") is True for q in code_requests(machine, "git"))
    assert "passive" not in code_requests(machine, "chats")[0]
    assert not problems(r), problems(r)


def test_code_tab_marks_stop_polling_after_half_an_hour(browser, live):
    """Опрос меток — не дольше IDLE_POLL_FOR_SEC после действия владельца в разделе: дальше GET …/chats нет (забытая
    вкладка не держит компьютер открытым); нажатие в разделе — опрос снова."""
    login = "code-marks-idle"
    live.add_user(login)
    aid, sb = code_online(live, login, code_three())
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A), ("wait", "window.chatsCalls >= 3"),
            later(1801000), ("eval", "c1", settled("window.chatsCalls", 700)),
            ("eval", "c2", settled("window.c2 = window.chatsCalls", 1200)),
            ("click", "#code-place"), ("wait", "window.chatsCalls > window.c2 + 1")],
            width=1280, init=CODE_FAST_IDLE + CODE_CHATS_SPY)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["c1"] == r["values"]["c2"]
    assert not problems(r), problems(r)


def test_code_hidden_page_does_not_poll_marks(browser, live):
    """Страница ушла с экрана — меток не опрашивает; вернулась — опрос снова."""
    login = "code-marks-hidden"
    live.add_user(login)
    aid, sb = code_online(live, login, code_three())
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A), ("wait", "window.chatsCalls >= 3"),
            hide(), ("eval", "c1", settled("window.chatsCalls", 400)),
            ("eval", "c2", settled("window.c2 = window.chatsCalls", 1200)),
            show(), ("wait", "window.chatsCalls > window.c2")], width=1280, init=CODE_FAST_IDLE + CODE_CHATS_SPY)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["c1"] == r["values"]["c2"]
    assert not problems(r), problems(r)


def test_code_panel_counts_open_tabs(browser, live):
    """Счётчики и порядок проектов обновляются при открытии и закрытии вкладок."""
    from fake_bridge import pid
    login = "code-counts"
    live.add_user(login)
    machine = code_three()
    chat_d = "d4444444-4444-4444-8444-444444444444"
    machine.projects["beta"]["chats"][chat_d] = code_session("Чат D")
    aid, sb = code_online(live, login, machine)
    first = "document.querySelector('#code-projects li .code-project-name')?.textContent"
    close = "#code-tabbar .code-tab[data-chat='{}'] .code-tab-close"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "beta"),
            *code_from_list(chat_d), ("wait", f"{first} === 'alpha'"), ("click", "#code-project-sort-open"),
            ("click", "#code-project-sort-options input[value=open_sessions]"), ("wait", f"{first} === 'beta'"),
            *code_project(aid, "alpha"), *code_from_list(CODE_CHAT_A), ("wait", f"{first} === 'alpha'"),
            *code_from_menu(CODE_CHAT_B), ("eval", "two", CODE_COUNTS),
            *code_from_menu(CODE_CHAT_C), ("eval", "three", CODE_COUNTS),
            ("click", close.format(CODE_CHAT_C)), code_tab_ready(CODE_CHAT_B),
            ("click", close.format(CODE_CHAT_B)), code_tab_ready(CODE_CHAT_A),
            ("click", close.format(CODE_CHAT_A)), ("wait", f"{first} === 'beta'"),
            ("eval", "savedWorkspace", "import('/static/js/code-workspace.js').then(m => m.load())"),
            ("eval", "reload", "location.reload(); true"), ("wait", READY), ("wait", f"{first} === 'beta'"),
            ("eval", "label", "document.querySelector('.code-project-sort-text').textContent")], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["two"] == {pid("alpha"): "2", pid("beta"): "1"} and v["three"] == {pid("alpha"): "3", pid("beta"): "1"}
    assert v["label"] == "По числу открытых сессий"
    assert not problems(r), problems(r)


def test_code_return_to_the_screen_refreshes_without_jumping(browser, live):
    """Другое устройство открыло вкладку C в alpha и проект beta; эта страница (alpha, вкладка A) вернулась на экран —
    ряд alpha с C и число у alpha «2», а на экране по-прежнему alpha/A, адрес прежний."""
    from fake_bridge import pid
    login = "code-return"
    live.add_user(login)
    aid, sb = code_online(live, login, code_three())
    other = ("(async () => { const { api } = %s; await api('PATCH', '/api/code/workspace', { op: 'open', aid: %d,"
             " pid: '%s', chat: '%s' }); await api('PATCH', '/api/code/workspace', { op: 'place', aid: %d, pid: '%s',"
             " view: 'chat' }); return true; })()") % (API, aid, pid("alpha"), CODE_CHAT_C, aid, pid("beta"))
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A), ("eval", "hash0", "location.hash"),
            hide(), ("eval", "other", other), show(),
            ("wait", f"!!document.querySelector(\"#code-tabbar .code-tab[data-chat='{CODE_CHAT_C}']\")"),
            ("eval", "tabs", CODE_TABS), ("eval", "counts", CODE_COUNTS),
            ("eval", "here", f"[location.hash, document.querySelector('#code-chat').dataset.chat, {CODE_PLACE}]")],
            width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["tabs"] == [[CODE_CHAT_A, "Чат A", "true"], [CODE_CHAT_C, "Чат C", "false"]]
    assert v["counts"][pid("alpha")] == "2"
    assert v["here"] == [v["hash0"], CODE_CHAT_A, "Рабочий ПК / alpha"]
    assert not problems(r), problems(r)


def test_code_background_tab_keeps_no_stream(browser, live):
    """Вкладки A и B, на экране B; на машине ход и в A, и в B: у службы нет наблюдателя A (push о нём уйдёт), а B
    смотрят (поток держит только показанная вкладка)."""
    import bridge
    login = "code-background"
    live.add_user(login)
    machine = code_three()
    aid, sb = code_online(live, login, machine)
    seen = []

    def look():
        wait_for(lambda: any(q.get("chat") == CODE_CHAT_B for q in code_requests(machine, "watch")), 60)
        code_start_elsewhere(machine, CODE_CHAT_A, "Где-то ещё", [{"k": "text", "text": "работаю"}])
        code_start_elsewhere(machine, CODE_CHAT_B, "И тут", [{"k": "text", "text": "тоже"}])
        wait_for(lambda: bridge.watching(aid, CODE_CHAT_B), 10)        # опрос live показанной увидел ход
        time.sleep(1)
        seen.extend([bridge.watching(aid, CODE_CHAT_A), bridge.watching(aid, CODE_CHAT_B)])

    looker = threading.Thread(target=look, daemon=True)
    looker.start()
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A), *code_from_menu(CODE_CHAT_B),
            ("wait", "document.querySelector('#code-chat').dataset.running === '1'"), ("eval", "pause", settled("true", 1500))],
            width=1280, init=CODE_FAST_IDLE)
        looker.join(15)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert seen == [False, True], seen
    assert not problems(r), problems(r)


def test_code_computer_back_online_redraws_the_right_side(browser, live):
    """Ревью: раздел открыт на проекте спящего компьютера — справа «не на связи»; мост вернулся, владелец нажал компьютер
    в панели — справа сам проект, без ухода из раздела."""
    import bridge
    from fake_bridge import SocketBridge, pid
    login = "code-back-online"
    live.add_user(login)
    machine = code_free_machine()
    aid, sb = code_online(live, login, machine)
    state = {}
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            ("wait", "!!document.querySelector('#code-chats')")], width=1280)
        assert not r.get("failed"), r
        sb.stop()
        wait_for(lambda: aid not in bridge.LINKS)

        def wake():
            time.sleep(3)                                  # страница уже показала «не на связи»
            state["sb"] = SocketBridge(live.url, sb.key, machine).start()
            wait_for(lambda: aid in bridge.LINKS)
            live_sql(live, "UPDATE agents SET name = ? WHERE id = ?", ("Проснулся", aid))

        waker = threading.Thread(target=wake, daemon=True)
        waker.start()
        offline = "Компьютер не на связи — включите его и запустите мост"
        r = browser.drive(live.url + "/#/code", [("wait", READY),
            ("wait", f"location.hash === '#/code/{aid}/{pid('alpha')}'"
                     f" && document.querySelector('#code-status')?.textContent === '{offline}'"),
            ("wait", "fetch('/api/agents').then((r) => r.json()).then((j) => j.items.some((a) => a.name === 'Проснулся'))"),
            ("click", f"#code-agents li[data-id='{aid}'] .code-agent"),
            ("wait", "!!document.querySelector('#code-chats')"
                     " && !document.querySelector('#code-status')?.textContent"),
            ("eval", "hash", "location.hash")], width=1280)
        waker.join(10)
    finally:
        sb.stop()
        if "sb" in state:
            state["sb"].stop()
    assert not r.get("failed"), r
    assert r["values"]["hash"] == f"#/code/{aid}/{pid('alpha')}"
    assert not problems(r), problems(r)


def test_code_pin_query_keeps_the_pin_with_a_remembered_place(browser, live):
    """Ревью: ссылка #/code?pin=<aid> при запомненном месте — поле PIN в панели (телефон — панель открыта), к месту
    не уводит: «Выберите проект слева»."""
    from fake_bridge import pid
    login = "code-pin-place"
    live.add_user(login)
    machine = code_machine()
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_open(aid), *code_project(aid, "alpha"),
            ("wait", "!!document.querySelector('#code-chats')"), *go(f"code?pin={aid}"),
            ("wait", f"{CODE_PIN_SHOWN} && location.hash === '#/code'"),
            ("eval", "open", settled(CODE_PANEL_OPEN, 400)),
            ("eval", "rest", "[location.hash, document.querySelector('#code-pick')?.textContent]")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["open"] is True and r["values"]["rest"] == ["#/code", "Выберите проект слева"]
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_open_menu_survives_a_poll(browser, live):
    """Ревью: опрос меток (раз в IDLE_POLL_SEC) не пересобирает открытое меню «+»: пункт под рукой тот же, выбор
    после опросов — вкладкой."""
    login = "code-menu-poll"
    live.add_user(login)
    aid, sb = code_online(live, login, code_three())
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A), ("click", "#code-tab-add"),
            ("wait", f"document.querySelector(\"#code-tab-menu li[data-chat='{CODE_CHAT_B}']\")"),
            # меню сначала показывает сохранённый список и само сверяет его с компьютером: совпавшая сверка строк
            # не пересобирает (code-sessions.js), поэтому строку запоминаем до её ответа
            ("eval", "keep", f"!!(window.menuRow = document.querySelector(\"#code-tab-menu li[data-chat='{CODE_CHAT_B}']\"))"
                             " && (window.polls0 = window.chatsCalls) >= 0"),
            ("wait", "document.querySelector('#code-tab-menu #code-chats')?.getAttribute('aria-busy') === 'false'"),
            ("wait", "window.chatsCalls >= window.polls0 + 2"),
            ("eval", "same", f"document.querySelector(\"#code-tab-menu li[data-chat='{CODE_CHAT_B}']\") === window.menuRow"),
            ("click", f"#code-tab-menu li[data-chat='{CODE_CHAT_B}'] .code-chat-link"), code_tab_ready(CODE_CHAT_B)],
            width=1280, init=CODE_FAST_IDLE + CODE_CHATS_SPY)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["same"] is True
    assert not problems(r), problems(r)


def test_code_workspace_actions_reach_the_server_in_order(browser, live):
    """Ревью: запись «открыть» вкладку медленная. Страница вернулась на экран, пока она идёт, — ответ GET её не теряет
    (у проекта в панели «1»); «открыть» B и сразу «×» B — на сервер в том же порядке: у учётки только A."""
    from fake_bridge import pid
    login = "code-ws-order"
    uid = live.add_user(login)
    aid, sb = code_online(live, login, code_three())
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            ("wait", "!!document.querySelector('#code-chats')"), ("eval", "slow", CODE_SLOW_OPEN),
            *code_from_list(CODE_CHAT_A), hide(), show(), ("eval", "counts", settled(CODE_COUNTS, 3000)),
            *code_from_menu(CODE_CHAT_B),
            ("click", f"#code-tabbar .code-tab[data-chat='{CODE_CHAT_B}'] .code-tab-close"), code_tab_ready(CODE_CHAT_A),
            ("eval", "settle", settled("true", 3000))], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["counts"][pid("alpha")] == "1"
    assert code_workspace_rows(live, uid) == [(pid("alpha"), [CODE_CHAT_A], CODE_CHAT_A)]
    assert not problems(r), problems(r)


def test_code_selected_computer_click_rereads_its_projects(browser, live):
    """Ревью: нажатие на уже выбранный компьютер — его проекты заново (папка, заведённая на машине, видна) без второго
    открытия; сессия закрылась за это время (срок, перезапуск моста) — как вход: открытие и проекты."""
    login = "code-reread"
    live.add_user(login)
    machine = code_free_machine()
    aid, sb = code_online(live, login, machine)
    agent = f"#code-agents li[data-id='{aid}'] .code-agent"

    def named(name):
        return f"fetch('/api/agents').then((r) => r.json()).then((j) => j.items.some((a) => a.name === '{name}'))"

    def play():                                 # пауза — машина успевает ответить на увиденную просьбу
        wait_for(lambda: code_requests(machine, "projects"), 60)
        time.sleep(0.3)
        machine.projects["gamma"] = {}
        live_sql(live, "UPDATE agents SET name = ? WHERE id = ?", ("С гаммой", aid))
        wait_for(lambda: len(code_requests(machine, "projects")) >= 3, 60)
        time.sleep(0.3)
        machine.open_sessions.clear()
        machine.projects["delta"] = {}
        live_sql(live, "UPDATE agents SET name = ? WHERE id = ?", ("Закрытый", aid))

    player = threading.Thread(target=play, daemon=True)
    player.start()
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"),
            ("wait", "document.querySelectorAll('#code-projects li[data-pid]').length === 1"), ("wait", named("С гаммой")),
            ("click", agent), ("wait", "document.querySelectorAll('#code-projects li[data-pid]').length === 2"),
            ("eval", "infoClosed", "!document.querySelector('#code-computer-dialog')?.open"),
            ("eval", "two", CODE_PROJECTS), ("wait", named("Закрытый")),
            ("click", agent), ("wait", "document.querySelectorAll('#code-projects li[data-pid]').length === 3"),
            ("eval", "status", "document.querySelector('#code-panel-status').textContent")], width=1280)
        player.join(5)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert [name for _, name in v["two"]] == ["alpha", "gamma"] and v["status"] == ""
    assert v["infoClosed"] is True
    assert len(code_requests(machine, "open")) == 2 and len(code_requests(machine, "projects")) == 5
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_tabs_work_from_the_keyboard(browser, live):
    """Ревью: в порядке Tab из вкладок одна — выбранная (у «Файлов» — первая), «×» вне порядка; стрелки (по кругу), Home и
    End ведут фокус, Enter выбирает; опрос меток фокус не теряет; Delete закрывает вкладку в фокусе, фокус — на ту, что
    встала на её место."""
    login = "code-tab-keys"
    live.add_user(login)
    aid, sb = code_online(live, login, code_three())
    stops = "[...document.querySelectorAll('#code-tabbar .code-tab')].map((t) => t.tabIndex)"
    closes = "[...document.querySelectorAll('#code-tabbar .code-tab-close')].map((b) => b.tabIndex)"
    focus_b = f"(() => {{ document.querySelector(\"#code-tabbar .code-tab[data-chat='{CODE_CHAT_B}']\").focus(); return {CODE_FOCUS}; }})()"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A), *code_from_menu(CODE_CHAT_B), *code_from_menu(CODE_CHAT_C),
            ("click", "#code-tab-files"),
            ("wait", "document.querySelector('#code-tab-files').getAttribute('aria-selected') === 'true'"
                     " && !document.querySelector('#code-tabbar .code-tab[aria-selected=true]')"),
            ("eval", "files", stops),
            ("eval", "hiddenInFiles", "!document.querySelector('#code-tabbar').getClientRects().length"),
            ("click", "#code-tab-chat"),
            ("wait", "document.querySelector('#code-tabbar').getClientRects().length > 0"),
            *code_tab_click(CODE_CHAT_B), ("eval", "stops", stops), ("eval", "closes", closes),
            ("eval", "focus", focus_b),
            ("press", "ArrowRight"), ("eval", "right", CODE_FOCUS), ("press", "ArrowRight"), ("eval", "wrap", CODE_FOCUS),
            ("press", "End"), ("eval", "end", CODE_FOCUS), ("press", "Home"), ("eval", "home", CODE_FOCUS),
            ("press", "ArrowLeft"), ("eval", "left", CODE_FOCUS),
            ("eval", "c0", "window.c0 = window.chatsCalls"), ("wait", "window.chatsCalls >= window.c0 + 2"),
            ("eval", "polled", CODE_FOCUS),
            ("press", "Enter"), code_tab_ready(CODE_CHAT_C), ("eval", "picked", CODE_FOCUS),
            ("press", "Delete"), code_tab_ready(CODE_CHAT_B), ("eval", "deleted", f"[{CODE_FOCUS}, {CODE_TABS}]")],
            width=1280, init=CODE_FAST_IDLE + CODE_CHATS_SPY)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["hiddenInFiles"] and v["files"] == [0, -1, -1]
    assert v["stops"] == [-1, 0, -1] and v["closes"] == [-1, -1, -1]
    assert [v[k] for k in ("focus", "right", "wrap", "end", "home", "left", "polled", "picked")] == [
        CODE_CHAT_B, CODE_CHAT_C, CODE_CHAT_A, CODE_CHAT_C, CODE_CHAT_A, CODE_CHAT_C, CODE_CHAT_C, CODE_CHAT_C]
    assert v["deleted"] == [CODE_CHAT_B, [[CODE_CHAT_A, "Чат A", "false"], [CODE_CHAT_B, "Чат B", "true"]]]
    assert not problems(r), problems(r)


def test_code_tab_titles_wait_for_the_session_list(browser, live):
    """Ревью: пока GET …/chats проекта не ответил, у вкладки нет названия (а не «Сессия»); ответил — «Чат A»."""
    from fake_bridge import pid
    login = "code-tab-untitled"
    live.add_user(login)
    aid, sb = code_online(live, login, code_three())
    opens = "(async () => { await %s.api('PATCH', '/api/code/workspace', { op: 'open', aid: %d, pid: '%s', chat: '%s' });" \
            " return true; })()" % (API, aid, pid("alpha"), CODE_CHAT_A)
    slow = """(() => { const real = window.fetch; window.fetch = (u, o) => /\\/chats$/.test(String(u)) && !(o && o.method
      && o.method !== 'GET') ? real(u, o).then((r) => new Promise((ok) => setTimeout(() => ok(r), 1500))) : real(u, o);
      return true; })()"""
    title = "document.querySelector('#code-tabbar .code-tab .code-tab-title')?.textContent"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "opens", opens), ("eval", "slow", slow),
            *go("code"), ("wait", "!!document.querySelector('#code-tabbar .code-tab')"), ("eval", "early", title),
            ("wait", f"{title} === 'Чат A'")], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["early"] == ""
    assert not problems(r), problems(r)


def test_code_link_to_the_open_project_keeps_the_page(browser, live):
    """Ревью: ссылка в панели на проект, что уже справа, — ни записи в истории, ни новой отрисовки чата."""
    from fake_bridge import pid
    login = "code-same-project"
    live.add_user(login)
    aid, sb = code_online(live, login, code_three())
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A),
            ("eval", "mark", "!!(window.shownChat = document.querySelector('#code-chat')) && (window.len0 = history.length)"),
            ("click", f"#code-projects li[data-pid='{pid('alpha')}'] a"),
            ("eval", "after", settled("[history.length === window.len0,"
                                      " document.querySelector('#code-chat') === window.shownChat, location.hash]", 600))],
            width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["after"] == [True, True, f"#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}"]
    assert not problems(r), problems(r)


def test_code_link_to_a_revoked_computer_draws_no_tabs(browser, live):
    """Ревью: ссылка на чат отозванного компьютера (старый push, «В работе») — «Нет такого компьютера», без ряда вкладок
    и «+»."""
    from fake_bridge import pid
    login = "code-revoked-link"
    live.add_user(login)
    aid, _ = enroll_live(live, login, "Оставшийся ПК")
    try_aid = aid + 1000
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go(f"code/{try_aid}/{pid('alpha')}/{CODE_CHAT_A}"),
        ("wait", "document.querySelector('#code-status')?.textContent === 'Нет такого компьютера'"),
        ("eval", "row", settled("document.querySelector('.code-tabs-host').hidden", 300))], width=1280)
    assert not r.get("failed"), r
    assert r["values"]["row"] is True
    assert not problems(r), problems(r)


def test_code_reentry_does_not_record_another_open(browser, live):
    """Повторный вход, перезагрузка и нажатие на компьютер читают проекты без нового события открытия."""
    login = "code-reentry-events"
    live.add_user(login)
    machine = code_free_machine()
    aid, sb = code_online(live, login, machine)
    ready = "!!document.querySelector('#code-projects li[data-pid]')"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), ("wait", ready),
            *go("settings/security"), ("wait", "!document.querySelector('#code-panel')"),
            *go("code"), ("wait", ready),
            ("eval", "reload", "location.reload(); true"), ("wait", READY), ("wait", ready),
            ("eval", "old", "window.projectReads = performance.getEntriesByType('resource').filter(e => e.name.endsWith('/projects')).length"),
            ("click", f"#code-agents li[data-id='{aid}'] .code-agent"),
            ("wait", "performance.getEntriesByType('resource').filter(e => e.name.endsWith('/projects')).length > window.projectReads"),
            ("eval", "events", "fetch('/api/agents/events').then(r => r.json()).then(j => j.items.filter(e => e.kind === 'open').length)")])
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["events"] == 1
    assert len(code_requests(machine, "open")) == 1
    assert len(code_requests(machine, "projects")) == 5
    assert not problems(r), problems(r)


def test_code_tab_menu_reads_the_sessions_afresh(browser, live):
    """«+» сразу показывает сохранённые сессии и добавляет новую с компьютера после обновления."""
    login = "code-menu-fresh"
    live.add_user(login)
    machine = code_three()
    aid, sb = code_online(live, login, machine)
    chat_d = "d4444444-4444-4444-8444-444444444444"

    def play():
        wait_for(lambda: any(q.get("chat") == CODE_CHAT_A for q in code_requests(machine, "history")), 60)
        machine.projects["alpha"]["chats"][chat_d] = code_session("Чат D")
        live_sql(live, "UPDATE agents SET name = ? WHERE id = ?", ("С новой сессией", aid))

    player = threading.Thread(target=play, daemon=True)
    player.start()
    named = "fetch('/api/agents').then((r) => r.json()).then((j) => j.items.some((a) => a.name === 'С новой сессией'))"
    slow = """(() => { const real = window.fetch; window.fetch = (u, o) => /\\/chats$/.test(String(u)) && !(o && o.method
      && o.method !== 'GET') ? real(u, o).then((r) => new Promise((ok) => {
        window.releaseSessions = () => { window.fetch = real; ok(r); };
      })) : real(u, o);
      return true; })()"""
    rows = "[...document.querySelectorAll('#code-tab-menu li[data-chat]')].map((li) => li.dataset.chat)"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            *code_from_list(CODE_CHAT_A), ("wait", named), ("eval", "slow", slow), ("click", "#code-tab-add"),
            ("wait", "!!document.querySelector('#code-tab-menu #code-new-chat')"),
            ("eval", "early", "[document.querySelector('#code-tab-menu #code-new-chat')?.textContent,"
                              " document.querySelector('#code-tab-menu .code-chats-wait')?.textContent]"),
            ("eval", "earlyRows", rows), ("wait", "typeof window.releaseSessions === 'function'"),
            ("eval", "release", "window.releaseSessions(); true"),
            ("wait", f"document.querySelector(\"#code-tab-menu li[data-chat='{chat_d}']\")"), ("eval", "rows", rows),
            ("eval", "wait", "!document.querySelector('#code-tab-menu .code-chats-wait')")], width=1280)
        player.join(5)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["early"] == ["Claude", None] and v["earlyRows"] == [CODE_CHAT_B, CODE_CHAT_C]
    assert v["rows"] == [CODE_CHAT_B, CODE_CHAT_C, chat_d] and v["wait"] is True
    assert not problems(r), problems(r)


def test_code_double_closed_in_files_returns_to_the_latest_place(browser, live):
    """Ревью: «Файлы», сессию закрыли (срок, перезапуск моста): «Сохранить» правки — 409 closed, поле PIN; не вводя PIN,
    к корню проекта — «Уйти без сохранения» — второй отказ того же адреса: то же поле, без нового открытия. Верный PIN —
    «Файлы» там, где застал последний отказ: корень, список прочитан заново; отброшенная правка не вернулась."""
    from fake_bridge import pid
    login = "code-files-closed"
    live.add_user(login)
    machine = code_files_machine()
    machine.pin = CODE_PIN
    aid, sb = code_online(live, login, machine)

    def close_sessions():
        wait_for(lambda: code_requests(machine, "read"), 60)
        time.sleep(0.3)                         # чтение файла успевает ответить
        machine.open_sessions.clear()
        live_sql(live, "UPDATE agents SET name = ? WHERE id = ?", ("Закрытый ПК", aid))

    closer = threading.Thread(target=close_sessions, daemon=True)
    closer.start()
    named = "fetch('/api/agents').then((r) => r.json()).then((j) => j.items.some((a) => a.name === 'Закрытый ПК'))"
    listed = "!document.querySelector('#code-files').hasAttribute('aria-busy')"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_open(aid)[:-1],
            ("wait", f"document.querySelector(\"#code-projects li[data-pid='{pid('alpha')}']\")"),
            ("click", f"#code-projects li[data-pid='{pid('alpha')}'] a"),
            ("wait", "!!document.querySelector('#code-tab-files')"), ("click", "#code-tab-files"),
            code_root_names(5), ("click", code_item("src")),
            ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("click", code_item("app.py")), ("wait", "document.querySelector('#code-editor')"),
            set_value("#code-editor", "print('моё')\n"), ("wait", named),
            ("click", "#code-save"), ("wait", CODE_PIN_SHOWN),
            ("click", "#code-path .code-path-link"), ("wait", CODE_UNSAVED), ("click", "#code-unsaved-leave"),
            ("wait", f"document.querySelector('#code-file').hidden && {listed}"),
            ("eval", "second", f"[{CODE_PIN_SHOWN}, document.querySelectorAll('#code-files li').length, location.hash]"),
            ("type", "#code-pin-input", CODE_PIN), ("click", "#code-pin-open"),
            ("wait", f"!{CODE_PIN_SHOWN}"), code_root_names(5), ("eval", "where", f"[location.hash, {CODE_PATH}]"),
            ("click", code_item("src")), ("wait", "document.querySelector(\"#code-files li[data-name='app.py']\")"),
            ("click", code_item("app.py")), ("wait", "document.querySelector('#code-editor')"),
            ("eval", "editor", "document.querySelector('#code-editor').value")], width=1280)
        closer.join(5)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    files = f"#/code/{aid}/{pid('alpha')}?tab=files"
    assert v["second"] == [True, 0, files] and v["where"] == [files, ["alpha"]]
    assert v["editor"] == "print(1)\nprint(2)\n"
    assert [q.get("pin") for q in code_requests(machine, "open")] == [None, CODE_PIN, CODE_PIN]
    assert [q["path"] for q in code_requests(machine, "files")] == ["", "src", "", "", "src"]
    assert machine.projects["alpha"]["files"]["src/app.py"] == CODE_APP
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_lock_then_another_project_leads_to_the_pin(browser, live):
    """Студия заперлась и PIN компьютера отдельно истёк: переход в другой проект сначала отпирает телефон,
    затем показывает поле PIN компьютера; верный PIN — его сессии. Записей в истории —
    только переход в проект."""
    from fake_bridge import pid
    login = "code-lock-project"
    live.add_user(login)
    machine = code_machine()
    chats = machine._op_chats
    expired = [False]
    def expire_on_project(req, events):
        if req['project'] == pid('beta') and not expired[0]:
            expired[0] = True
            machine.open_sessions.clear()
            raise fake_bridge.Refused('closed', 'компьютер закрыт')
        return chats(req, events)
    machine._op_chats = expire_on_project
    aid, sb = code_online(live, login, machine)
    beta = f"#/code/{aid}/{pid('beta')}"
    try:
        r = browser.drive(live.url + "/", [*phone_with_key(login), *code_open(aid), *code_project(aid, "alpha"),
            ("wait", "!!document.querySelector('#code-chats')"), ("eval", "len0", "history.length"),
            ("eval", "lock", CODE_LOCK_NOW),
            ("click", "#code-panel-toggle"), ("wait", CODE_PANEL_OPEN),
            ("click", f"#code-projects li[data-pid='{pid('beta')}'] a"),
            ("wait", LOCK_OPEN), ("wait", PASSKEY_READY), ("click", "#lock-open"), ("wait", f"!{LOCK_OPEN}"),
            ("wait", CODE_PIN_SHOWN), ("eval", "pin", f"[location.hash, {CODE_PANEL_OPEN}]"),
            ("type", "#code-pin-input", CODE_PIN), ("click", "#code-pin-open"),
            ("wait", f"location.hash === '{beta}' && !!document.querySelector('#code-chats') && !{CODE_PIN_SHOWN}"),
            ("eval", "place", "document.querySelector('#code-place .code-place-project').textContent"),
            ("eval", "len1", "history.length")], **PHONE)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["pin"] == [beta, True] and v["place"] == "beta" and v["len1"] == v["len0"] + 1
    assert [q.get("pin") for q in code_requests(machine, "open")] == [None, CODE_PIN, CODE_PIN]
    assert [q["project"] for q in code_requests(machine, "chats")][-2:] == [pid("beta")] * 2   # отказ closed, после PIN
    assert not known_refusals(problems(r), 409, 423), problems(r)


def test_partial_lock_does_not_restore_chat_drafts_on_navigation(browser, live):
    login = "pin-chat-draft"
    live.add_user(login)
    configure = f"""(async () => {{ const m = {API};
      await m.api('POST', '/api/me/screen-lock', {{enabled:true, sections:['chat'], timeout:60}});
      await m.loadMe(); document.dispatchEvent(new Event('studio-me')); return true; }})()"""
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "configure", configure),
        add_gateway(), *go("photo"), ("wait", "document.querySelector('#photo-prompt')"), *open_new_chat(),
        ("wait", "document.querySelector('#chat-input')?.offsetWidth > 0"),
        ("type", "#chat-input", "private draft"), hide(), later(61000), show(), ("wait", LOCK_OPEN),
        ("click", "#lock-elsewhere"), ("wait", "location.hash === '#/photo' && !document.querySelector('#chat-input')"),
        ("eval", "draft", "sessionStorage.getItem('studio-chat-drafts')"),
        ("eval", "queue", "sessionStorage.getItem('studio-chat-queue')")])
    assert not r.get("failed"), r
    assert not r["values"]["draft"] and not r["values"]["queue"]


def test_rejected_agent_turn_preserves_draft_after_navigation(browser, live):
    from fake_bridge import pid
    login = "code-not-sent"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("First")})
    aid, sb = code_online(live, login, machine)
    reject = """(() => { const real = window.fetch; window.fetch = (u, o) => !String(u).endsWith('/turn') ? real(u, o)
      : new Promise(ok => setTimeout(() => ok(new Response(JSON.stringify({detail:{code:'busy',message:'busy'}}),
        {status:409,headers:{'content-type':'application/json'}})), 500)); return true; })()"""
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            ("eval", "reject", reject), *code_send("Draft"), *go("chat"),
            ("wait", "location.hash === '#/chat'"), ("eval", "pause", settled("true", 900)),
            *go(f"code/{aid}/{pid('alpha')}/{CODE_CHAT_A}"), code_loaded(CODE_CHAT_A),
            ("eval", "field", "document.querySelector('#code-text').value")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["field"] == "Draft"
