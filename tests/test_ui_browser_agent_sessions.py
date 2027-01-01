from test_ui_browser import (
    AGENTS_DOWNLOAD, AGENT_EVENTS, AGENT_ROWS, ALWAYS_VISIBLE, API, CODE_AGENTS, CODE_CHATS,
    CODE_CHAT_A, CODE_CHAT_B, CODE_FAST_IDLE, CODE_IDLE_AFTER, CODE_LOCK_NOW, CODE_MSGS,
    CODE_PANEL_OPEN, CODE_PIN, CODE_PIN_SHOWN, CODE_PLACE, CODE_PROJECTS, CODE_SPY, CODE_STEPS,
    CODE_TURN_TIMEOUT, CODE_WAITING, CONTROLLED_VISIBILITY, LOCK_OPEN, NO_OVERFLOW, PASSKEY_READY,
    PHONE, PNG_REAL, PUSH_ENDPOINT, PUSH_NO_WORKER, PUSH_READY, READY, STORED_DRAFT, base64, browser,
    code_chat, code_free_machine, code_from_menu, code_loaded, code_machine, code_online, code_open,
    code_permission, code_project, code_requests, code_send, code_session, code_start_elsewhere,
    code_tab_click, code_three, controlled_visibility, enroll_live, fake_bridge, go, hide, httpx,
    is_open, json, known_refusals, live, live_sql, phone_with_key, problems, push_init, push_keys,
    push_rows, put_file, pytest, pytestmark, re, release, set_value, settled, show, signin, threading, time,
    wait_for,
)


def test_socket_bridge_comes_online(live):
    """Подставной мост через настоящий WebSocket uvicorn: привязка, знакомство, конец связи."""
    import bridge
    from fake_bridge import FakeMachine, SocketBridge
    r = httpx.post(f"{live.url}/api/agent/enroll", json={"login": "owner", "password": "password-123",
                                                          "name": "Сетевой ПК"}, timeout=10)
    assert r.status_code == 201, r.text
    aid, key = r.json()["agent_id"], r.json()["device_key"]
    machine = FakeMachine(pin="1234")
    sb = SocketBridge(live.url, key, machine).start()
    try:
        assert sb.welcome == {"t": "welcome", "agent_id": aid, "name": "Сетевой ПК", "login": "owner",
                              "studio_version": release.VERSION, "completions": True, "pending_asks": True,
                              "completion_turn": True, "open_asks": True}
        wait_for(lambda: aid in bridge.LINKS)
        assert bridge.LINKS[aid].hello["has_pin"] is True
    finally:
        sb.stop()
    wait_for(lambda: aid not in bridge.LINKS)


@pytest.mark.parametrize("width", [320, 1280])
def test_connection_history_folds_link_losses(browser, live, width):
    """«Всё» в истории подключений: подряд идущие «на связи»/«связь потеряна» одного компьютера — одной строкой
    «обрывов связи: N», серия другого компьютера и событие между ними её разрывают; «Важное» их не показывает."""
    login = f"fold-events-{width}"
    uid = live.add_user(login)
    rows = [(1, "Ноутбук", "online"), (1, "Ноутбук", "offline"), (1, "Ноутбук", "online"), (1, "Ноутбук", "offline"),
            (1, "Ноутбук", "online"), (1, "Ноутбук", "pin_fail"), (1, "Ноутбук", "offline"), (2, "ПК", "online"),
            (2, "ПК", "offline"), (1, "Ноутбук", "online"), (1, "Ноутбук", "offline")]
    for i, (agent, name, kind) in enumerate(rows):
        live_sql(live, "INSERT INTO agent_events(user_id, agent_id, agent_name, created, kind, device, ip)"
                       " VALUES (?, ?, ?, ?, ?, NULL, NULL)", (uid, agent, name, time.time() - 100 + i, kind))
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("settings/code"),
        ("wait", "document.querySelectorAll('#agent-events li').length === 1"),
        ("eval", "important", AGENT_EVENTS),
        ("eval", "prepare", """(() => {
          document.querySelector('#agents').style.minHeight = '1500px';
          document.querySelector('#agent-events-filter').scrollIntoView({block: 'center'});
        })()"""),
        ("click", "label:has(> #agent-events-all)"),
        ("wait", "document.querySelectorAll('#agent-events li').length === 5"),
        ("eval", "filter", """(() => {
          const filter = document.querySelector('#agent-events-filter');
          const button = filter.querySelector('#agent-events-all');
          const box = filter.getBoundingClientRect();
          const input = button.getBoundingClientRect();
          return button.checked && box.bottom > 0 && box.top < innerHeight
            && input.top >= box.top && input.bottom <= box.bottom;
        })()"""),
        ("eval", "all", AGENT_EVENTS), ("eval", "fits", NO_OVERFLOW),
        ("click", "label:has(> #agent-events-important)"),
        ("wait", "document.querySelectorAll('#agent-events li').length === 1")], width=width, mobile=width == 320)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["important"] == [["Ноутбук", "неверный PIN"]]
    assert v["all"] == [["Ноутбук", "обрывов связи: 1"], ["ПК", "обрывов связи: 1"],
                        ["Ноутбук", "связь потеряна"], ["Ноутбук", "неверный PIN"], ["Ноутбук", "обрывов связи: 2"]]
    assert v["fits"] is True and v["filter"] is True and not problems(r), r


def test_settings_lists_computers_and_revokes_one(browser, live):
    """«Код» → «Компьютеры (Claude Code)»: два компьютера, один на связи с PIN; история подключений («Важное» —
    без «на связи»/«связь потеряна») по 50 и «Показать ещё»; «Отозвать» → окно → подтверждение: строка ушла, мост
    получил 4401, в истории «отозван»; «Всё» — и «связь потеряна»."""
    import bridge
    from fake_bridge import FakeMachine, SocketBridge
    login = "computers"
    uid = live.add_user(login)
    for i in range(55):                         # старые события: больше страницы EVENTS_PAGE
        live_sql(live, "INSERT INTO agent_events(user_id, agent_id, agent_name, created, kind, device, ip)"
                       " VALUES (?, 999, 'Старый ПК', ?, 'pin_fail', 'телефон', '10.0.0.9')",
                 (uid, time.time() - 86400 + i))
    home, _ = enroll_live(live, login, "Домашний ПК")
    work, key = enroll_live(live, login, "Рабочий ПК")
    sb = SocketBridge(live.url, key, FakeMachine(pin="1234")).start()
    try:
        wait_for(lambda: work in bridge.LINKS)
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("settings/code"),
            ("wait", "document.querySelectorAll('#agents li[data-id]').length === 2"),
            ("wait", "document.querySelectorAll('#agent-events li').length === 50"),
            ("eval", "title", "document.querySelector('.agents-block h2').textContent"),
            ("eval", "rows", AGENT_ROWS),
            ("eval", "first", AGENT_EVENTS),
            ("eval", "moreText", "document.querySelector('#agent-events-more').textContent"),
            ("eval", "fits", NO_OVERFLOW),
            ("click", "#agent-events-more"),
            ("wait", "document.querySelectorAll('#agent-events li').length === 57"),
            ("eval", "moreHidden", "document.querySelector('#agent-events-more').hidden"),
            ("click", f"#agents li[data-id='{work}'] .agent-revoke"), ("wait", is_open("#agent-revoke-dialog")),
            ("eval", "dialogTitle", "document.querySelector('#agent-revoke-dialog h2').textContent"),
            ("eval", "dialogText", "document.querySelector('#agent-revoke-dialog p').textContent"),
            ("eval", "confirmText", "document.querySelector('#agent-revoke-confirm').textContent"),
            ("eval", "dialogFits", NO_OVERFLOW),
            ("click", "#agent-revoke-confirm"),
            ("wait", "document.querySelectorAll('#agents li[data-id]').length === 1"),
            ("wait", "document.querySelector('#agent-events li')?.textContent.includes('Рабочий ПК · отозван')"
                     " || document.querySelectorAll('#agent-events li')[1]?.textContent.includes('Рабочий ПК · отозван')"),
            ("eval", "closed", "!" + is_open("#agent-revoke-dialog")),
            ("eval", "after", AGENT_ROWS),
            ("eval", "events", AGENT_EVENTS),
            ("click", "label:has(> #agent-events-all)"),
            ("wait", "document.querySelector('#agent-events li')?.textContent.includes('связь потеряна')"),
            ("eval", "everything", AGENT_EVENTS)], width=320, mobile=True)
        wait_for(lambda: sb.close_code is not None)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["title"] == "Компьютеры"
    assert v["rows"] == [[home, "Домашний ПК", "не на связи", None, "Отозвать"],
                         [work, "Рабочий ПК", "на связи", "PIN", "Отозвать"]]
    assert v["first"][:2] == [["Рабочий ПК", "привязан", "127.0.0.1"], ["Домашний ПК", "привязан", "127.0.0.1"]]
    assert v["first"][2] == ["Старый ПК", "неверный PIN", "телефон", "10.0.0.9"]
    assert v["moreText"] == "Показать ещё" and v["moreHidden"] is True and v["fits"] is True
    assert v["dialogTitle"] == "Отозвать компьютер?" and v["confirmText"] == "Отозвать"
    assert v["dialogText"] == ("Мост на нём отключится и не войдёт снова без нового входа. История подключений"
                               " останется.") and v["dialogFits"] is True
    assert v["closed"] is True and v["after"] == [[home, "Домашний ПК", "не на связи", None, "Отозвать"]]
    revoked = [e for e in v["events"] if e[:2] == ["Рабочий ПК", "отозван"]]
    assert len(revoked) == 1 and re.fullmatch(r"(телефон|браузер) [0-9a-f]{6}", revoked[0][2]), v["events"][:3]
    assert revoked[0][3] == "127.0.0.1"
    assert all(e[1] != "связь потеряна" for e in v["events"])
    assert v["everything"][0] == ["Рабочий ПК", "связь потеряна", "127.0.0.1"]
    assert ["Рабочий ПК", "на связи", "127.0.0.1"] in v["everything"][:4]
    assert sb.close_code == 4401 and work not in bridge.LINKS
    assert not problems(r), problems(r)


def test_settings_replaces_a_computer_with_the_new_one(browser, live):
    """IDEAS 09:I8: «Заменить» → окно с выбором нового компьютера и паролем; строка нового уходит, прежняя остаётся
    со своим id и именем; мост нового получает 1012 и тем же ключом приходит как прежний."""
    import bridge
    from fake_bridge import FakeMachine, SocketBridge
    login = "replacer"
    uid = live.add_user(login)
    old, _ = enroll_live(live, login, "Старый ПК")
    new, key = enroll_live(live, login, "Новый ПК")
    live_sql(live, "INSERT INTO mirror_groups(user_id) VALUES (?)", (uid,))   # ревью R4b-4: окно называет, что уйдёт
    live_sql(live, "INSERT INTO mirror_copies(grp, agent) VALUES ((SELECT max(id) FROM mirror_groups), ?)", (new,))
    sb = SocketBridge(live.url, key, FakeMachine()).start()
    rows = """[...document.querySelectorAll('#agents li[data-id]')].map((li) => [Number(li.dataset.id),
      li.querySelector('.agent-name').textContent, li.querySelector('.agent-replace')?.textContent ?? null])"""
    try:
        wait_for(lambda: new in bridge.LINKS)
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("settings/code"),
            ("wait", "document.querySelectorAll('#agents li[data-id]').length === 2"),
            ("eval", "before", rows),
            ("eval", "fits", NO_OVERFLOW),
            ("click", f"#agents li[data-id='{old}'] .agent-replace"), ("wait", is_open("#agent-replace-dialog")),
            ("eval", "title", "document.querySelector('#agent-replace-dialog h2').textContent"),
            ("eval", "choices", "[...document.querySelectorAll('#agent-replace-new option')].map((o) => o.textContent)"),
            ("wait", "!document.querySelector('#agent-replace-losses').hidden"),
            ("eval", "losses", "document.querySelector('#agent-replace-losses').textContent"),
            ("eval", "dialogFits", NO_OVERFLOW),
            ("type", "#agent-replace-password", "password-123"),
            ("click", "#agent-replace-confirm"),
            ("wait", "document.querySelectorAll('#agents li[data-id]').length === 1"),
            ("eval", "closed", "!" + is_open("#agent-replace-dialog")),
            ("eval", "after", rows)], width=320, mobile=True)
        wait_for(lambda: sb.close_code is not None)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["before"] == [[old, "Старый ПК", "Заменить"], [new, "Новый ПК", "Заменить"]] and v["fits"] is True
    assert v["title"] == "Заменить компьютер?" and v["choices"] == ["Новый ПК"] and v["dialogFits"] is True
    assert v["losses"] == ("С выбранным компьютером пропадут: доступов участникам — 0, копий зеркал — 1,"
                           " ссылок «Поделиться» — 0. Вкладок 0, отметок 0")
    assert v["closed"] is True and v["after"] == [[old, "Старый ПК", None]]
    assert sb.close_code == 1012
    again = SocketBridge(live.url, key, FakeMachine()).start()
    try:
        assert again.welcome["agent_id"] == old and again.welcome["name"] == "Старый ПК"
    finally:
        again.stop()
    assert not problems(r), problems(r)


def test_settings_member_leaves_a_shared_computer_instead_of_revoking_it(browser, live):
    """FINDINGS 07:F3: чужой компьютер участника — метка «Совместные» и «Покинуть» вместо «Отозвать»; подтверждение
    снимает выдачи, строка уходит."""
    live.add_user("sharer")
    member = live.add_user("sharee")
    aid, _ = enroll_live(live, "sharer", "ПК владельца")
    live_sql(live, "INSERT INTO project_members(agent_id, project, user_id, created) VALUES (?, ?, ?, 0)",
             (aid, "0123456789abcdef", member))
    rows = """[...document.querySelectorAll('#agents li[data-id]')].map((li) => [li.querySelector('.agent-name').textContent,
      li.querySelector('.agent-shared')?.textContent ?? null, li.querySelector('.agent-revoke') !== null,
      li.querySelector('.agent-leave')?.textContent ?? null])"""
    r = browser.drive(live.url + "/", [*signin("sharee"), ("wait", READY), *go("settings/code"),
        ("wait", "document.querySelectorAll('#agents li[data-id]').length === 1"),
        ("eval", "rows", rows),
        ("eval", "fits", NO_OVERFLOW),
        ("click", f"#agents li[data-id='{aid}'] .agent-leave"), ("wait", is_open("#agent-leave-dialog")),
        ("eval", "dialogTitle", "document.querySelector('#agent-leave-dialog h2').textContent"),
        ("eval", "confirmText", "document.querySelector('#agent-leave-confirm').textContent"),
        ("eval", "dialogFits", NO_OVERFLOW),
        ("click", "#agent-leave-confirm"),
        ("wait", "document.querySelectorAll('#agents li[data-id]').length === 0"),
        ("eval", "closed", "!" + is_open("#agent-leave-dialog"))], width=320, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["rows"] == [["ПК владельца", "Совместные", False, "Покинуть"]] and v["fits"] is True
    assert v["dialogTitle"] == "Покинуть совместные проекты?" and v["confirmText"] == "Покинуть"
    assert v["dialogFits"] is True and v["closed"] is True
    import db
    conn = db.connect(live.db_path)
    try:
        assert conn.execute("SELECT count(*) FROM project_members").fetchone()[0] == 0
    finally:
        conn.close()
    assert not problems(r), problems(r)


def test_settings_root_has_agent_installer(browser, live, tmp_path):
    """Установщик EXE и подсказка видны над разделами в корне, вложенные настройки сохраняют свои блоки."""
    login = "agents-download"
    live.add_user(login)
    agents_loaded = "document.querySelector('#agents li')"
    installer_visible = "document.querySelector('.settings > .agent-download:not([hidden]) #agent-download')"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("settings"),
        ("wait", installer_visible),
        ("eval", "link", AGENTS_DOWNLOAD),
        ("eval", "origin", "document.getElementById('agent-install-origin').textContent"),
        ("eval", "notice", "document.querySelector('.settings .agent-install-note').textContent"),
        ("eval", "fits", NO_OVERFLOW), ("screenshot", str(tmp_path / "installer-settings-320.png")),
        *go("settings/code"), ("wait", agents_loaded),
        ("eval", "empty", "document.querySelector('#agents li').textContent"),
        ("eval", "nested", "document.querySelector('.settings > .agent-download').hidden && !document.querySelector('.agents-block .agent-download')"),
        *go("settings/security"), ("wait", "document.querySelector('#password-save')"),
        ("eval", "other", "document.querySelector('.settings > .agent-download').hidden"),
        *go("settings"), ("wait", installer_visible), ("eval", "returned", AGENTS_DOWNLOAD)], width=320, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["link"] == v["returned"] == [True, "/api/agent/download", "studio-agent-setup.exe", "Скачать для Windows (.exe)", 1]
    assert v["origin"] == live.url
    assert v["nested"] and v["other"]
    assert v["notice"] == "Установите мост на устройство, которое хотите подключить к Студии."
    assert v["empty"] == "Компьютеров пока нет." and v["fits"] is True
    assert not problems(r), problems(r)

    enroll_live(live, login, "Рабочий ПК")
    r = browser.drive(live.url + "/#/settings", [("wait", READY),
        ("wait", installer_visible),
        ("eval", "link", AGENTS_DOWNLOAD), ("eval", "fits", NO_OVERFLOW),
        ("screenshot", str(tmp_path / "installer-settings-1280.png"))], width=1280)
    assert not r.get("failed"), r
    assert r["values"]["link"] == [True, "/api/agent/download", "studio-agent-setup.exe", "Скачать для Windows (.exe)", 1]
    assert r["values"]["fits"]
    assert not problems(r), problems(r)


def test_settings_push_toggle_subscribes_this_device(browser, live):
    """«Уведомления» → «Push от Claude Code на этом устройстве»: включение — подписка с ключом VAPID сервера и
    строка push_subs у сессии, флаг устройства studio-push:<id>; новая вкладка видит флажок отмеченным; выключение —
    unsubscribe, строки нет, флага нет."""
    login = "pusher"
    uid = live.add_user(login)
    keys = push_keys()
    init = push_init(keys)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("settings/notifications"), ("wait", PUSH_READY),
        ("eval", "label", "document.querySelector('#push-enabled').closest('label').textContent"),
        ("eval", "hint", "document.querySelector('#push-hint').textContent"),
        ("eval", "before", "document.querySelector('#push-enabled').checked"),
        ("click", "#push-enabled"),
        ("wait", f"localStorage.getItem('studio-push:{uid}') === '1'"),
        ("eval", "status", "document.querySelector('#push-status').textContent"),
        ("eval", "calls", "window.pushCalls"),
        ("eval", "server", f"(async () => (await {API}.api('GET', '/api/me/push')))()"),
        ("eval", "fits", NO_OVERFLOW)], width=320, mobile=True, init=init)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["label"] == "Push на этом устройстве"
    assert v["hint"] == ("Приходят и при закрытой студии и погасшем экране: запрос разрешения, вопрос и конец хода"
                         " Claude Code, Codex, OpenCode или DeepSeek Harness, готовность и ошибки фоновых заданий."
                         " Идут через службу браузера (Apple, Google или Mozilla) — содержимое зашифровано,"
                         " но факт и время им видны."
                         " На iPhone — только у студии, добавленной на экран «Домой».")
    assert v["before"] is False and v["status"] == "Push включён на этом устройстве" and v["fits"] is True
    assert v["calls"] == [["subscribe", True, v["server"]["key"]]] and v["server"]["subscribed"] is True
    assert push_rows(live, uid) == [(PUSH_ENDPOINT, keys["p256dh"], keys["auth"], 1)]
    assert not problems(r), problems(r)

    r = browser.drive(live.url + "/#/settings/notifications", [("wait", READY), ("wait", PUSH_READY),
        ("eval", "checked", "document.querySelector('#push-enabled').checked"),
        ("click", "#push-enabled"),
        ("wait", f"localStorage.getItem('studio-push:{uid}') === null"),
        ("wait", "document.querySelector('#push-status').textContent !== ''"),
        ("eval", "status", "document.querySelector('#push-status').textContent"),
        ("eval", "calls", "window.pushCalls"),
        ("eval", "server", f"(async () => (await {API}.api('GET', '/api/me/push')).subscribed)()")],
        width=320, mobile=True, init=init)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["checked"] is True and v["status"] == "Push выключен на этом устройстве"
    assert v["calls"] == [["unsubscribe"]] and v["server"] is False
    assert push_rows(live, uid) == []
    assert not problems(r), problems(r)


def test_push_offers_to_come_back_after_a_new_sign_in(browser, live):
    """FINDINGS 06:F11: выход уносит подписку сессии, а флаг устройства, разрешение и подписка браузера живы — после
    нового входа плашка «Push выключился после выхода»: «Включить» отправляет ту же подписку новой сессии без
    новой подписки браузера; «Не нужно» снимает флаг, и плашки больше нет."""
    login = "push-again"
    uid = live.add_user(login)
    keys = push_keys()
    init = push_init(keys)
    flag = f"localStorage.getItem('studio-push:{uid}')"
    bar = "document.querySelector('#push-restore')"
    out = ("eval", "out", "fetch('/logout', { method: 'POST' }).then((r) => r.ok)")
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("settings/notifications"), ("wait", PUSH_READY),
        ("click", "#push-enabled"), ("wait", f"{flag} === '1'"), out], width=320, mobile=True, init=init)
    assert not r.get("failed"), r
    assert push_rows(live, uid) == []                    # сессия ушла — с ней и подписка на сервере
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("wait", bar),
        ("eval", "text", f"{bar}.textContent"), ("eval", "fits", NO_OVERFLOW),
        ("click", "#push-restore-yes"), ("wait", f"!{bar}"),
        ("eval", "server", f"(async () => (await {API}.api('GET', '/api/me/push')).subscribed)()"),
        ("eval", "calls", "window.pushCalls"), out], width=320, mobile=True, init=init)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["text"] == "Push на этом устройстве выключился после выхода из учёткиВключитьНе нужно" and v["fits"] is True
    assert v["server"] is True and v["calls"] == []      # та же подписка браузера, без subscribe
    assert not problems(r), problems(r)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("wait", bar),
        ("click", "#push-restore-no"), ("wait", f"!{bar} && {flag} === null"),
        ("eval", "reload", "location.reload(); true"), ("wait", READY),
        ("eval", "after", f"new Promise((done) => setTimeout(() => done(!!{bar}), 500))")],
        width=320, mobile=True, init=init)
    assert not r.get("failed"), r
    assert r["values"]["after"] is False and push_rows(live, uid) == []
    assert not problems(r), problems(r)


def test_push_checkbox_gives_up_without_service_worker(browser, live):
    """Служебного работника нет — включение push не висит: через PUSH_READY_SEC слова, флажок снят и снова
    нажимается, подписки нет ни у сервера, ни во флаге устройства."""
    login = "push-no-worker"
    uid = live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("settings/notifications"), ("wait", PUSH_READY),
        ("click", "#push-enabled"),
        ("wait", "document.querySelector('#push-status').textContent !== ''"),
        ("eval", "status", "document.querySelector('#push-status').textContent"),
        ("eval", "box", "(b => [b.checked, b.disabled])(document.querySelector('#push-enabled'))"),
        ("eval", "flag", f"localStorage.getItem('studio-push:{uid}')")], width=320, mobile=True, init=PUSH_NO_WORKER)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["status"] == "Фоновая служба студии в этом браузере не запустилась (частный режим?) — push здесь недоступен"
    assert v["box"] == [False, False] and v["flag"] is None
    assert push_rows(live, uid) == []
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_code_section_lists_computers_and_says_when_there_are_none(browser, live, width):
    """Вкладка «Код» после «Перевода», шапки раздела нет; без компьютеров — панели нет, справа подсказка, как
    подключить; с ними — строки в панели: имя и «на связи» / «не на связи»;
    на широком экране панель и правая часть — рядом."""
    login = f"code-list-{width}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"),
        ("wait", "document.querySelector('#code-empty')"),
        ("eval", "tabs", "[...document.querySelectorAll('#rail .tab')].map((t) => t.dataset.section)"),
        ("eval", "tab", "document.querySelector('#rail .tab[data-section=code] > span:last-child').textContent"),
        ("eval", "current", "document.querySelector('#rail .tab[aria-current=page]').dataset.section"),
        ("eval", "head", "!!document.querySelector('#view .head')"),
        ("eval", "panel", "!!document.querySelector('#code-panel')"),
        ("eval", "empty", "document.querySelector('#code-empty > p').textContent"),
        ("eval", "fits", NO_OVERFLOW)], width=width, mobile=width < 760)
    assert not r.get("failed"), r
    v = r["values"]
    assert sorted(v["tabs"]) == sorted(["chat", "generation", "recognition", "media", "translate", "cleaner", "owui", "code"])
    assert v["tab"] == "Агенты" and v["current"] == "code" and v["head"] is False and v["panel"] is False
    assert v["empty"] == "Компьютеров пока нет." and v["fits"] is True
    assert not problems(r), problems(r)

    home, _ = enroll_live(live, login, "Домашний-компьютер-с-очень-длинным-именем-без-единого-пробела")
    work, sb = code_online(live, login, code_machine())
    side = """(() => { const p = document.querySelector('#code-panel').getBoundingClientRect();
      const m = document.querySelector('.code-main').getBoundingClientRect();
      return [p.width > 0 && m.width > 0 && p.right <= m.left + 1, m.width > p.width]; })()"""
    try:
        r = browser.drive(live.url + "/#/code", [("wait", READY),
            ("wait", "document.querySelectorAll('#code-agents li[data-id]').length === 2"),
            ("eval", "rows", CODE_AGENTS), ("eval", "gone", "!document.querySelector('#code-empty')"),
            ("eval", "head", "!!document.querySelector('#view .head')"),
            ("eval", "fits", NO_OVERFLOW), *([("eval", "side", side)] if width > 760 else [])],
            width=width, mobile=width < 760)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["rows"] == [[home, "Домашний-компьютер-с-очень-длинным-именем-без-единого-пробела", "не на связи"],
                         [work, "Рабочий ПК", "на связи"]]
    assert v["gone"] is True and v["head"] is False and v["fits"] is True
    if width > 760:
        assert v["side"] == [True, True]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_code_empty_offers_agent_download(browser, live, tmp_path, width):
    """Компьютеров нет: значок, «Компьютеров пока нет.», ссылка на EXE на /api/agent/download
    (download), что нужно и шаги установки (спека 2026-10-28-studio-agent-download-and-window-design, 4.2)."""
    login = f"code-download-{width}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"),
        ("wait", "document.querySelector('#code-empty #agent-download')"),
        ("eval", "link", """(() => { const a = document.querySelector('#code-empty #agent-download');
          return [a.tagName, a.getAttribute('href'), a.hasAttribute('download'), a.textContent,
            document.querySelectorAll('#agent-download').length]; })()"""),
        ("eval", "texts", "[...document.querySelectorAll('#code-empty .agent-download p:not(.agent-install-command)')].map((p) => p.textContent)"),
        ("eval", "origin", "document.querySelector('#agent-install-origin').textContent"),
        ("eval", "alignment", """(() => {
          const sizes = ['#agent-download', '#agent-download-macos', '#agent-download-linux', '#agent-install-linux-command']
            .map(id => document.querySelector(id).getBoundingClientRect());
          return sizes.every(rect => rect.x === sizes[0].x && rect.width === sizes[0].width);
        })()"""),
        ("screenshot", str(tmp_path / f"installer-code-{width}.png")),
        ("click", "#agent-install-linux-command"),
        ("wait", "document.querySelector('#code-empty p.agent-install-command code')?.textContent.includes('curl -fsS')"),
        ("eval", "command", "document.querySelector('#code-empty p.agent-install-command code').textContent"),
        ("eval", "macos", "(() => {const a=document.querySelector('#agent-download-macos'); return [a.getAttribute('href'), a.download]})()"),
        ("eval", "linux", "(() => {const a=document.querySelector('#agent-download-linux'); return [a.getAttribute('href'), a.download]})()"),
        ("eval", "badge", "!!document.querySelector('#code-empty .badge svg')"),
        ("eval", "fits", NO_OVERFLOW)], width=width, mobile=width == 320)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["link"] == ["A", "/api/agent/download", True, "Скачать для Windows (.exe)", 1]
    assert v["macos"] == ['/api/agent/download?platform=macos', 'studio-agent-setup.pkg']
    assert v["linux"] == ['/api/agent/download?platform=linux', 'studio-agent-setup.sh']
    assert v["texts"] == ["Установите мост на устройство, которое хотите подключить к Студии.",
                          "Установите нужных помощников отдельно. В Windows x64 и macOS 13+ Python входит в комплект. В Linux для запуска установщика нужен Python 3.11+.",
                          "В Windows и macOS откройте установщик и вставьте этот адрес в поле «Адрес студии». В Linux получите команду и выполните её в терминале в течение 10 минут."]
    assert v["origin"] == live.url
    assert live.url + "/api/agent/linux-installer" in v["command"]
    assert v["badge"] and v["fits"] and v["alignment"]
    assert not problems(r), problems(r)


def test_code_panel_hides_add_computer_when_already_enrolled(browser, live):
    login = "code-add-agent"
    live.add_user(login)
    enroll_live(live, login, "Первый компьютер")
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"),
        ("wait", "document.querySelector('#code-agents li[data-id]')"),
        ("wait", "document.querySelector('#code-add-agent')?.getClientRects().length === 0")])
    assert not r.get("failed"), r
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_code_project_pin_is_shared_across_browser_sessions(browser, live, width):
    from fake_bridge import pid

    login = f"code-project-pin-{width}"
    live.add_user(login)
    aid, sb = code_online(live, login, code_three())
    pin = '#code-place .code-project-pin'
    pinned = f"document.querySelector('{pin}[aria-pressed=true]:not([hidden])')"
    unpinned = f"document.querySelector('{pin}[aria-pressed=false]:not([hidden])')"
    first = "document.querySelector('#code-projects li .code-project-name')?.textContent"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"),
            ("wait", f"{first} === 'alpha'"), *code_project(aid, "beta"), ("wait", unpinned),
            ("eval", "placement", f"""(() => {{
              const star = document.querySelector('{pin}').getBoundingClientRect();
              const label = document.querySelector(innerWidth <= 420 ? '#code-place .code-place-project'
                : '#code-place .code-place-agent').getBoundingClientRect();
              return !document.querySelector('#code-projects .code-project-pin') && star.width > 0 && label.width > 0
                && star.right <= label.left && star.top < label.bottom && label.top < star.bottom;
            }})()"""),
            ("click", pin), ("wait", f"{pinned} && {first} === 'beta'"),
            ("eval", "sort", """(() => { const s = document.querySelector('#code-project-sort');
             s.value = 'modified'; s.dispatchEvent(new Event('change')); return s.value; })()"""),
            ("eval", "first", first), ("eval", "out", "fetch('/logout', { method: 'POST' }).then(r => r.ok)")],
            width=width, mobile=width == 320)
        again = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go(f"code/{aid}/{pid('beta')}"),
            ("wait", f"{first} === 'beta'"), ("wait", pinned),
            ("click", pin), ("wait", f"{unpinned} && {first} === 'alpha'")], width=width, mobile=width == 320)
    finally:
        sb.stop()
    assert not r.get("failed") and not again.get("failed"), (r, again)
    assert r["values"]["placement"] and r["values"]["first"] == "beta" and r["values"]["out"] is True
    assert not known_refusals([*problems(r), *problems(again)], 409), (problems(r), problems(again))


def test_code_panel_keeps_computers_while_projects_scroll(browser, live):
    """60 проектов: прокручивается только список проектов в панели — имена компьютеров на месте, #view не двигается."""
    from fake_bridge import FakeMachine
    login = "code-scroll"
    live.add_user(login)
    machine = FakeMachine(projects={f"project-{i:02d}": {} for i in range(60)})
    aid, sb = code_online(live, login, machine)
    enroll_live(live, login, "Второй ПК")
    measure = """(() => { const a = document.querySelector('.code-agent').getBoundingClientRect();
      return [a.top, document.querySelector('#view').scrollTop, document.querySelector('.code-panel-body').scrollTop]; })()"""
    last = """(() => { const li = [...document.querySelectorAll('#code-projects li')].pop().getBoundingClientRect();
      const box = document.querySelector('.code-panel-body').getBoundingClientRect();
      return li.bottom <= box.bottom + 1 && li.top >= box.top; })()"""
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"),
            ("wait", "document.querySelectorAll('#code-projects li[data-pid]').length === 60"),
            ("eval", "before", measure),
            ("eval", "scroll", "(() => { const b = document.querySelector('.code-panel-body'); b.scrollTop = b.scrollHeight;"
                               " return true; })()"),
            ("eval", "after", settled(measure, 100)), ("eval", "last", last),
            ("eval", "agents", "document.querySelectorAll('#code-agents li').length")], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["agents"] == 2 and v["last"] is True
    assert v["after"][0] == v["before"][0] and v["after"][1] == v["before"][1] == 0
    assert v["after"][2] > v["before"][2] == 0
    assert not problems(r), problems(r)


def test_code_computer_click_changes_only_the_panel(browser, live):
    """Открыт проект alpha компьютера 1; нажатие на компьютер 2 — в панели его проекты, а адрес и плашка пути те же:
    справа по-прежнему alpha."""
    from fake_bridge import FakeMachine, pid
    login = "code-two"
    live.add_user(login)
    one, sb1 = code_online(live, login, FakeMachine(projects={"alpha": {}, "beta": {}}))
    two, sb2 = code_online(live, login, FakeMachine(projects={"gamma": {}}), name="Второй ПК")
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(one, "alpha"),
            ("eval", "here", f"[location.hash, {CODE_PLACE}]"),
            ("click", f"#code-agents li[data-id='{two}'] .code-agent"),
            ("wait", f"document.querySelector(\"#code-projects li[data-pid='{pid('gamma')}']\")"),
            ("eval", "projects", CODE_PROJECTS),
            ("eval", "still", f"[location.hash, {CODE_PLACE}]"),
            ("eval", "picked", "document.querySelector('.code-agent[aria-current=true]').closest('li').dataset.id")],
            width=1280)
    finally:
        sb1.stop()
        sb2.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["here"] == [f"#/code/{one}/{pid('alpha')}", "Рабочий ПК / alpha"]
    assert v["still"] == v["here"] and v["projects"] == [[pid("gamma"), "gamma"]] and v["picked"] == str(two)
    assert not problems(r), problems(r)


def test_code_pin_pad_counts_down_and_opens(browser, live):
    """Компьютер с PIN: при входе в раздел — POST open без PIN, 409 pin_needed — поле PIN в панели (нажатие на имя
    его не повторяет); неверный PIN — «осталось 4 попытки», поле пусто; верный — проекты в панели, адрес — #/code.
    PIN нет ни в хранилищах, ни в адресе."""
    from fake_bridge import pid
    login = "code-pin"
    live.add_user(login)
    machine = code_machine()
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"),
            ("wait", f"document.querySelector(\"#code-agents li[data-id='{aid}']\")"),
            ("click", f"#code-agents li[data-id='{aid}'] .code-agent"), ("wait", CODE_PIN_SHOWN),
            ("eval", "pinTitle", "document.querySelector('#code-pin h2').textContent"),
            ("eval", "pinButton", "document.querySelector('#code-pin-open').textContent"),
            ("eval", "input", """(() => { const i = document.querySelector('#code-pin-input');
              return [i.getAttribute('inputmode'), i.getAttribute('autocomplete')]; })()"""),
            ("eval", "fits", NO_OVERFLOW),
            ("type", "#code-pin-input", "1111"), ("click", "#code-pin-open"),
            ("wait", "document.querySelector('#code-pin-error').textContent !== ''"),
            ("eval", "wrong", "document.querySelector('#code-pin-error').textContent"),
            ("eval", "cleared", "document.querySelector('#code-pin-input').value"),
            ("type", "#code-pin-input", CODE_PIN), ("click", "#code-pin-open"),
            ("wait", "document.querySelectorAll('#code-projects li[data-pid]').length === 2"),
            ("eval", "hash", "location.hash"),
            ("eval", "projects", CODE_PROJECTS),
            ("eval", "stored", f"JSON.stringify([{{ ...localStorage }}, {{ ...sessionStorage }}, location.href])"
                               f".includes('{CODE_PIN}')")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["pinTitle"] == "PIN компьютера" and v["pinButton"] == "Открыть"
    assert v["input"] == ["numeric", "off"] and v["fits"] is True
    assert v["wrong"] == "Неверный PIN — осталось 4 попытки" and v["cleared"] == ""
    assert v["hash"] == "#/code"
    assert v["projects"] == [[pid("alpha"), "alpha"], [pid("beta"), "beta"]]
    assert v["stored"] is False
    assert [q.get("pin") for q in machine.requests if q["op"] == "open"] == [None, "1111", CODE_PIN]
    assert machine.pin_fails == 0
    assert not known_refusals(problems(r), 403, 409), problems(r)


def test_code_offline_computer_shows_only_its_row(browser, live):
    """Компьютер не на связи: в панели — его строка и слова вместо проектов; нажатие — те же слова, ни одного запроса
    к мосту, ни поля PIN, ни проектов."""
    login = "code-off"
    live.add_user(login)
    aid, _ = enroll_live(live, login, "Спящий ПК")
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "spy", CODE_SPY), *go("code"),
        ("wait", f"document.querySelector(\"#code-agents li[data-id='{aid}']\")"),
        ("wait", "!!document.querySelector('#code-offline')"),
        ("click", f"#code-agents li[data-id='{aid}'] .code-agent"),
        ("eval", "words", settled("document.querySelector('#code-panel #code-offline')?.textContent")),
        ("eval", "calls", settled("window.codeCalls")),
        ("eval", "rest", f"[{CODE_PIN_SHOWN}, !!document.querySelector('#code-projects'), location.hash]")],
        width=320, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["words"] == "Компьютер не на связи — включите его и запустите мост"
    assert v["calls"] == [] and v["rest"] == [False, False, "#/code"]
    assert not problems(r), problems(r)


def test_code_pin_query_for_offline_computer_says_why(browser, live):
    """Ссылка к PIN (#/code?pin=<aid>), а компьютер не на связи: в панели слова, без поля PIN и запросов к мосту;
    ?pin из адреса уходит."""
    login = "code-pin-off"
    live.add_user(login)
    aid, _ = enroll_live(live, login, "Пропавший ПК")
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "spy", CODE_SPY), *go(f"code?pin={aid}"),
        ("wait", "!!document.querySelector('#code-panel #code-offline')"
                 f" && !!document.querySelector(\"#code-agents li[data-id='{aid}']\")"),
        ("eval", "words", "document.querySelector('#code-offline').textContent"),
        ("eval", "rest", f"[{CODE_PIN_SHOWN}, location.hash, window.codeCalls, {CODE_PANEL_OPEN}]")], width=320, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["words"] == "Компьютер не на связи — включите его и запустите мост"
    assert v["rest"] == [False, "#/code", [], True]
    assert not problems(r), problems(r)


def test_code_pin_field_is_not_a_password(browser, live):
    """Поле PIN — не форма входа: без <form> и type=password (менеджер паролей не предложит сохранить PIN), поле
    text с точками (-webkit-text-security), autocomplete=off, цифровая клавиатура; Enter открывает компьютер."""
    login = "code-pin-text"
    live.add_user(login)
    machine = code_machine()
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"),
            ("wait", f"document.querySelector(\"#code-agents li[data-id='{aid}']\")"),
            ("click", f"#code-agents li[data-id='{aid}'] .code-agent"), ("wait", CODE_PIN_SHOWN),
            ("eval", "field", """(() => { const box = document.querySelector('#code-pin');
              const i = document.querySelector('#code-pin-input');
              return [box.tagName, !!box.closest('form') || !!box.querySelector('form'),
                !!box.querySelector('input[type=password]'), i.type, getComputedStyle(i).webkitTextSecurity,
                i.getAttribute('autocomplete'), i.getAttribute('inputmode')]; })()"""),
            ("type", "#code-pin-input", CODE_PIN), ("press", "Enter"),
            ("wait", "document.querySelectorAll('#code-projects li[data-pid]').length === 2"),
            ("eval", "hash", "location.hash")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["field"] == ["DIV", False, False, "text", "disc", "off", "numeric"]
    assert v["hash"] == "#/code"
    assert [q.get("pin") for q in code_requests(machine, "open")] == [None, CODE_PIN]
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_pin_leaves_before_the_projects_answer(browser, live):
    """Компьютер открыт PIN-ом, а список проектов отвечает медленно: поля PIN с доступной «Открыть» в панели уже нет,
    списка ещё нет; список — по ответу."""
    login = "code-frame"
    live.add_user(login)
    aid, sb = code_online(live, login, code_machine())
    slow = """(() => { const real = window.fetch; window.fetch = (u, o) => String(u).endsWith('/projects')
      ? real(u, o).then((r) => new Promise((ok) => setTimeout(() => ok(r), 1500))) : real(u, o); return true; })()"""
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "slow", slow), *go("code"),
            ("wait", f"document.querySelector(\"#code-agents li[data-id='{aid}']\")"), ("wait", CODE_PIN_SHOWN),
            ("type", "#code-pin-input", CODE_PIN), ("click", "#code-pin-open"),
            ("wait", f"!{CODE_PIN_SHOWN}"),
            ("eval", "early", "[!!document.querySelector('#code-projects'), !!document.querySelector('#code-agents')]"),
            ("wait", "document.querySelectorAll('#code-projects li[data-pid]').length === 2"),
            ("eval", "hash", "location.hash")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["early"] == [False, True] and v["hash"] == "#/code"
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_closed_shows_the_pin_in_the_panel_and_returns(browser, live):
    """Сессия закрыта на машине (блокировка студии, перезапуск моста), а владелец переходит в другой проект: отказ
    closed — поле PIN этого компьютера в панели (телефон — панель открыта), адрес — тот же; верный PIN — тот же
    проект на экране, панель спрятана. Записей в истории — только переход в проект; open с PIN после отказа — один."""
    from fake_bridge import pid
    login = "code-closed-pin"
    live.add_user(login)
    machine = code_machine()
    aid, sb = code_online(live, login, machine)
    beta = f"#/code/{aid}/{pid('beta')}"

    def close_sessions():
        wait_for(lambda: code_requests(machine, "chats"), 60)
        machine.open_sessions.clear()
        live_sql(live, "UPDATE agents SET name = ? WHERE id = ?", ("Закрытый ПК", aid))

    closer = threading.Thread(target=close_sessions, daemon=True)
    closer.start()
    named = "fetch('/api/agents').then((r) => r.json()).then((j) => j.items.some((a) => a.name === 'Закрытый ПК'))"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_open(aid), *code_project(aid, "alpha"),
            ("wait", "!!document.querySelector('#code-chats')"), ("wait", named),
            ("eval", "len0", "history.length"),
            ("click", "#code-panel-toggle"), ("wait", CODE_PANEL_OPEN),
            ("click", f"#code-projects li[data-pid='{pid('beta')}'] a"),
            ("wait", CODE_PIN_SHOWN),
            ("eval", "pin", f"[location.hash, document.querySelector('#code-pin').dataset.id, {CODE_PANEL_OPEN}]"),
            ("type", "#code-pin-input", CODE_PIN), ("click", "#code-pin-open"),
            ("wait", f"location.hash === '{beta}' && !!document.querySelector('#code-chats')"
                     f" && !{CODE_PIN_SHOWN} && !{CODE_PANEL_OPEN}"),
            ("eval", "place", "document.querySelector('#code-place .code-place-project').textContent"),
            ("eval", "len1", "history.length")], width=320, mobile=True)
        closer.join(5)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["pin"] == [beta, str(aid), True] and v["place"] == "beta"
    assert v["len1"] == v["len0"] + 1                 # только переход в проект
    assert [q.get("pin") for q in code_requests(machine, "open")] == [None, CODE_PIN, CODE_PIN]
    chats = code_requests(machine, "chats")
    assert [q["project"] for q in chats] == [pid("alpha"), pid("beta"), pid("beta")]   # отказ closed, затем — после PIN
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_restores_the_last_project_after_reload(browser, live):
    """Открыт проект beta; страница заново на #/code — тот же проект (адрес заменой), плашка «Рабочий ПК / beta»."""
    from fake_bridge import pid
    login = "code-restore"
    live.add_user(login)
    machine = code_free_machine()
    machine.projects["beta"] = {}
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "beta"),
            ("wait", "!!document.querySelector('#code-chats')")], width=1280)
        assert not r.get("failed"), r
        r = browser.drive(live.url + "/#/code", [("wait", READY),
            ("wait", f"location.hash === '#/code/{aid}/{pid('beta')}'"
                     " && document.querySelector('#code-place .code-place-project')?.textContent === 'beta'"),
            ("eval", "place", CODE_PLACE), ("eval", "length", "history.length"),
            ("eval", "here", "document.querySelector('#code-projects a[aria-current=page]')?.closest('li').dataset.pid")],
            width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["place"] == "Рабочий ПК / beta" and v["here"] == pid("beta")
    assert not problems(r), problems(r)


def test_code_restore_with_an_offline_computer(browser, live):
    """Запомненный проект — на компьютере, который сейчас не на связи: раздел открывается, в панели и справа —
    «Компьютер не на связи — включите его и запустите мост», к мосту — ни одного запроса, ошибок нет."""
    import bridge
    from fake_bridge import pid
    login = "code-restore-off"
    live.add_user(login)
    aid, sb = code_online(live, login, code_free_machine())
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"), *code_project(aid, "alpha"),
            ("wait", "!!document.querySelector('#code-chats')")], width=1280)
        assert not r.get("failed"), r
    finally:
        sb.stop()
    wait_for(lambda: aid not in bridge.LINKS)
    r = browser.drive(live.url + "/", [("wait", READY), ("eval", "spy", CODE_SPY), *go("code"),
        ("wait", f"location.hash === '#/code/{aid}/{pid('alpha')}'"
                 " && !!document.querySelector('#code-panel #code-offline')"
                 " && document.querySelector('#code-status')?.textContent !== ''"),
        ("eval", "words", "[document.querySelector('#code-offline').textContent,"
                          " document.querySelector('#code-status').textContent]"),
        ("eval", "calls", settled("window.codeCalls")), ("eval", "fits", NO_OVERFLOW)], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["words"] == ["Компьютер не на связи — включите его и запустите мост"] * 2
    assert v["calls"] == [] and v["fits"] is True
    assert not problems(r), problems(r)


def test_code_computer_back_online_opens_the_right_part(browser, live):
    """Компьютер был не на связи при входе в раздел и вернулся: опрос панели (возвращение вкладки) зеленит точку,
    нажатие на компьютер открывает и правую часть — не прежнее «не на связи» первого списка."""
    from fake_bridge import pid
    login = "code-back"
    live.add_user(login)
    aid, sb = code_online(live, login, code_free_machine())
    # Первые ответы /api/agents — «не на связи» (компьютер спал), потом — как есть.
    asleep = """(() => { window.asleep = true; const real = window.fetch;
      window.fetch = (u, o) => !window.asleep || !/^\\/api\\/agents(\\?|$)/.test(String(u)) ? real(u, o)
        : real(u, o).then((r) => r.json()).then((j) => new Response(JSON.stringify({ ...j,
          items: j.items.map((a) => ({ ...a, online: false })) }), { headers: { 'content-type': 'application/json' } }));
      return true; })()"""
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "asleep", asleep),
            *go(f"code/{aid}/{pid('alpha')}"),
            ("wait", "!!document.querySelector('#code-panel #code-offline')"
                     " && document.querySelector('#code-status')?.textContent !== ''"),
            ("eval", "woke", "(window.asleep = false, document.dispatchEvent(new Event('visibilitychange')), true)"),
            ("wait", f"!!document.querySelector(\"#code-agents li[data-id='{aid}'] .code-agent-state.on\")"),
            ("click", f"#code-agents li[data-id='{aid}'] .code-agent"),
            ("wait", "!!document.querySelector('#code-chats')"),
            ("eval", "status", "document.querySelector('#code-status').textContent")], width=1280)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["status"] == ""
    assert not problems(r), problems(r)


def test_code_phone_panel_slides_and_hides_after_a_project(browser, live):
    """Телефон: проекта нет — панель открыта сама; выбор компьютера её не закрывает, выбор проекта — закрывает; ☰ —
    открыта; нажатие на фон и Escape — закрыта."""
    login = "code-phone"
    live.add_user(login)
    aid, sb = code_online(live, login, code_free_machine())
    visible = "(() => { const p = document.querySelector('#code-panel').getBoundingClientRect(); return p.left >= 0; })()"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"),
            ("wait", "document.querySelector('#code-projects li[data-pid]')"),
            ("eval", "first", CODE_PANEL_OPEN), ("eval", "shown", settled(visible, 400)),
            ("click", f"#code-agents li[data-id='{aid}'] .code-agent"), ("eval", "kept", settled(CODE_PANEL_OPEN)),
            ("eval", "infoClosed", "!document.querySelector('#code-computer-dialog')?.open"),
            *code_project(aid, "alpha"), ("eval", "chosen", CODE_PANEL_OPEN),
            ("eval", "toggle", "getComputedStyle(document.querySelector('#code-panel-toggle')).display !== 'none'"),
            ("click", "#code-panel-toggle"), ("wait", CODE_PANEL_OPEN),
            ("eval", "backdrop", "document.querySelector('.code-backdrop').click()"), ("wait", f"!{CODE_PANEL_OPEN}"),
            ("click", "#code-panel-toggle"), ("wait", CODE_PANEL_OPEN),
            ("press", "Escape"), ("wait", f"!{CODE_PANEL_OPEN}"),
            ("eval", "fits", NO_OVERFLOW)], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["first"] is True and v["shown"] is True and v["kept"] is True and v["chosen"] is False
    assert v["toggle"] is True and v["infoClosed"] is True
    assert v["fits"] is True
    assert not problems(r), problems(r)


def test_code_place_is_one_line(browser, live):
    """Длинные имена (проект — 80 знаков, компьютер — 64, предел привязки): плашка пути — одна строка, обрезана
    многоточием (сначала имя компьютера), не заходит под три значка справа; страница не шире экрана."""
    from fake_bridge import FakeMachine
    login = "code-place-long"
    live.add_user(login)
    long_project = "проект-" + "п" * 73
    aid, sb = code_online(live, login, FakeMachine(projects={long_project: {}}), name="Компьютер-" + "к" * 54)
    shape = """(() => { const p = document.querySelector('#code-place'); const r = p.getBoundingClientRect();
      const a = document.querySelector('.code-place-agent');
      const avatar = document.querySelector('#avatar').getBoundingClientRect();
      return [r.height < 2 * parseFloat(getComputedStyle(p).lineHeight), a.getBoundingClientRect().right <= r.right + 1,
        r.right <= innerWidth && (r.right <= avatar.left || r.top >= avatar.bottom)]; })()"""
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"),
            ("wait", "document.querySelector('#code-projects li[data-pid]')"),
            ("click", "#code-projects li[data-pid] a"),
            ("wait", f"document.querySelector('#code-place .code-place-project')?.textContent === '{long_project}'"),
            ("eval", "shape", shape), ("eval", "fits", NO_OVERFLOW)], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["shape"] == [True, True, True] and r["values"]["fits"] is True
    assert not problems(r), problems(r)


def test_codex_new_chat_uses_its_catalog_and_permission_cards(browser, live):
    """Мост с двумя помощниками: новый Codex, его модель и карточка; новая вкладка Claude сохраняет свой каталог."""
    from test_codex import CATALOG
    login = "code-codex"
    live.add_user(login)
    machine = code_machine()
    machine.codex = CATALOG
    machine.script = [{"k": "ask", "kind": "permission", "request_id": "p1", "tool": "Shell",
                       "input": {"command": "git status"}, "always": True},
                      {"k": "text", "text": "Готово Codex"}, {"k": "done", "status": "done"}]
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_open(aid), *code_project(aid, "alpha"),
            ("wait", "!!document.querySelector('#code-new-codex')"),
            ("eval", "starters", "[...document.querySelectorAll('#code-tab-menu .code-new-chat')].map((b) => b.textContent)"),
            ("click", "#code-new-codex"),
            ("wait", "document.querySelector('#code-chat')?.dataset.loaded === '1'"),
            ("eval", "engine", "document.querySelector('.code-tab[aria-selected=true] .code-tab-engine').textContent"),
            ("eval", "nullText", "[...document.querySelector('#code-chat').childNodes].some((n) => n.nodeType === Node.TEXT_NODE && n.textContent.trim() === 'null')"),
            ("eval", "models", "[...document.querySelector('#code-model').options].map((o) => o.value)"),
            ("eval", "pick", "(() => { const m = document.querySelector('#code-model'); m.value = 'codex-test';"
                              " m.dispatchEvent(new Event('change')); const e = document.querySelector('#code-effort');"
                              " e.value = 'ultra'; e.dispatchEvent(new Event('change')); return true; })()"),
            *code_send("Проверь проект"), ("wait", "document.querySelector('.code-ask-yes')"),
            ("eval", "card", "document.querySelector('.code-ask-title').textContent"),
            ("eval", "always", "document.querySelector('.code-ask-always').textContent"),
            ("click", ".code-ask-yes"),
            ("wait", "document.querySelector('#code-stop').hidden && document.querySelector('#code-feed').textContent.includes('Готово Codex')"),
            ("click", "#code-tab-add"), ("wait", "!!document.querySelector('#code-new-chat')"),
            ("click", "#code-new-chat"), ("wait", "document.querySelector('#code-chat')?.dataset.loaded === '1'"
                                              " && document.querySelector('#code-chat').dataset.engine === 'claude'"),
            ("eval", "claude", "[...document.querySelector('#code-model').options].map((o) => o.value)"),
            ("eval", "choice", "document.querySelector('#code-model').value"),
            ("eval", "engines", "[...document.querySelectorAll('#code-tabbar .code-tab-engine')].map((e) => e.textContent)"),
            ("eval", "fits", NO_OVERFLOW)], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["engine"] == "Codex" and v["models"] == ["", "codex-test"]
    assert v["nullText"] is False
    assert v["starters"] == ['Claude', 'Codex'] and v["engines"] == ['Codex', 'Claude Code']
    assert v["card"] == "Codex просит разрешения" and v["always"] == "Да, для этой сессии"
    assert v["claude"] == ["", "opus", "sonnet"] and v["choice"] == "" and v["fits"]
    [turn] = code_requests(machine, "turn")
    assert (turn["engine"], turn["model"], turn["effort"]) == ("codex", "codex-test", "ultra")
    assert code_requests(machine, "answer")[-1]["engine"] == "codex"
    assert not [p for p in problems(r) if "/open)" not in p], problems(r)


def test_code_project_lists_sessions_and_reopens_a_closed_one(browser, live):
    """Проект: «Новый чат» первой строкой, затем сессии в порядке сервера (открытые, затем закрытые) — название (без
    него «Новый чат»), под ним время и пометки.
    Нажатие на закрытую — PATCH open, затем её чат."""
    from fake_bridge import T0, pid
    login = "code-chats"
    live.add_user(login)
    mine, other, busy, asking = ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
                                 "33333333-3333-4333-8333-333333333333", "44444444-4444-4444-8444-444444444444")
    machine = code_machine({
        mine: {"title": "Починить вход", "created": T0, "modified": T0 + 40, "tag": "studio", "messages": []},
        other: {"title": None, "created": T0, "modified": T0 + 30, "tag": None, "messages": []},
        busy: {"title": "Сборка", "created": T0, "modified": T0 + 20, "tag": "studio", "messages": []},
        asking: {"title": "Тесты", "created": T0, "modified": T0 + 10, "tag": None, "messages": []}})
    machine.running = {busy: {"asks": {}}, asking: {"asks": {"r1": {}}}}
    aid, sb = code_online(live, login, machine)
    close = (f"(async () => {{ await {API}.api('PATCH', '/api/code/agents/{aid}/projects/{pid('alpha')}/chats/{mine}',"
             " { state: 'closed' }); return true; })()")
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_open(aid), ("eval", "close", close),
            *code_project(aid, "alpha"),
            ("wait", "document.querySelectorAll('#code-chats li[data-chat]').length === 4"),
            ("eval", "hash", "location.hash"),
            ("eval", "first", "!!document.querySelector('.code-session-picker .code-new-chat')"),
            ("eval", "views", "[...document.querySelectorAll('.project-mode-switch button')].map(b => b.textContent)"),
            ("eval", "rows", CODE_CHATS), ("eval", "fits", NO_OVERFLOW),
            ("eval", "retired", "document.querySelectorAll('.code-chat-state, #code-chats-tidy').length"),
            ("eval", "heading", "document.querySelector('.code-session-picker .chat-history-title').textContent"),
            ("click", f'#code-chats li[data-chat="{mine}"] .code-chat-link'),
            ("wait", f"location.hash === '#/code/{aid}/{pid('alpha')}/{mine}'"
                     f" && document.querySelector('#code-chat')?.dataset.chat === '{mine}'"),
            ("eval", "tab", "document.querySelector('#code-tabbar .code-tab[aria-selected=true]')?.dataset.chat"),
            ("eval", "reopened", f"fetch('/api/code/agents/{aid}/projects/{pid('alpha')}/chats').then((r) => r.json())"
                                 f".then((j) => j.items.find((c) => c.chat === '{mine}').state)")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["hash"] == f"#/code/{aid}/{pid('alpha')}" and v["fits"] is True
    assert v["first"] is True and v["views"] == ["Файлы", "Чат"]
    assert v["retired"] == 0 and v["heading"] == "Прошлые чаты"
    assert v["rows"] == [[other, "Новый чат", True, ["Claude Code", "вне Studio"]],
                         [busy, "Сборка", True, ["Claude Code", "студия", "идёт ход"]],
                         [asking, "Тесты", True, ["Claude Code", "вне Studio", "ждёт ответа"]],
                         [mine, "Починить вход", True, ["Claude Code", "студия", "закрыт"]]]
    assert v["tab"] == mine and v["reopened"] == "open"
    assert not known_refusals(problems(r), 409), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_code_session_menu_renames_and_deletes(browser, live, width):
    """Меню строки переименовывает и удаляет чаты с учётом их происхождения."""
    from fake_bridge import T0, pid
    login = f"code-chat-manage-{width}"
    live.add_user(login)
    old, recent, other = ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
                          "33333333-3333-4333-8333-333333333333")
    machine = code_free_machine({
        recent: {"title": "Свежая", "created": T0, "modified": T0 + 10**8, "tag": "studio", "messages": []},
        other: {"title": "Терминал", "created": T0, "modified": T0 + 10**8 - 1, "tag": None, "messages": []},
        old: {"title": "Старая", "created": T0 - 10**8, "modified": T0 - 10**8, "tag": "studio", "messages": []}})
    machine.chat_manage = True
    aid, sb = code_online(live, login, machine)
    empty = f"(async () => (await {API}.api('POST', '/api/code/agents/{aid}/projects/{pid('alpha')}/chats')).chat)()"
    row = lambda chat: f'#code-chats li[data-chat="{chat}"]'
    menu = lambda chat: (f"[...document.querySelectorAll('{row(chat)} .code-chat-menu .menu-option')]"
                         ".filter((b) => !b.hidden).map((b) => b.textContent)")
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"),
            ("wait", "document.querySelector('#code-projects li[data-pid]')"), ("eval", "empty", empty),
            *code_project(aid, "alpha"),
            ("wait", "document.querySelectorAll('#code-chats li[data-chat]').length === 4"),
            ("eval", "retired", "document.querySelectorAll('.code-chat-state, #code-chats-tidy').length"),
            ("eval", "menus", f"[{menu(recent)}, {menu(other)}, !!document.querySelector('{row(other)} .code-chat-more')]"),
            ("eval", "fits", NO_OVERFLOW),
            ("click", f"{row(recent)} .code-chat-more"), ("wait", f"document.querySelector('{row(recent)} .code-chat-menu:popover-open')"),
            ("click", f"{row(recent)} .code-chat-rename"), ("wait", "document.querySelector('#code-rename-dialog')?.open"),
            ("eval", "named", "document.querySelector('#code-rename-dialog input').value = 'Своё'"),
            ("click", "#code-rename-save"),
            ("wait", f"document.querySelector('{row(recent)} .code-chat-title')?.textContent === 'Своё'"),
            ("click", f"{row(old)} .code-chat-more"), ("wait", f"document.querySelector('{row(old)} .code-chat-menu:popover-open')"),
            ("click", f"{row(old)} .code-chat-delete"), ("wait", "document.querySelector('#code-delete-dialog')?.open"),
            ("eval", "warning", "document.querySelector('#code-delete-dialog p').textContent"),
            ("click", "#code-delete-confirm"),
            ("wait", f"!document.querySelector('{row(old)}') && !document.querySelector('#code-delete-dialog')"),
            ("wait", "document.querySelectorAll('#code-chats li[data-chat]').length === 3"),
            ("eval", "fits2", NO_OVERFLOW)], width=width, mobile=width == 320)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["retired"] == 0
    assert v["menus"] == [["Переименовать", "Удалить чат"], ["Переименовать"], True]
    assert v["fits"] is True and v["fits2"] is True
    assert "Восстановить её нельзя" in v["warning"]
    assert [q["title"] for q in code_requests(machine, "chat_rename")] == ["Своё"]
    assert [q["chat"] for q in code_requests(machine, "chat_delete")] == [old]
    assert old not in machine.projects["alpha"]["chats"] and machine.projects["alpha"]["chats"][recent]["title"] == "Своё"


@pytest.mark.parametrize("width", [320, 1280])
def test_code_chat_toolbar_renames_and_deletes_the_session(browser, live, width):
    """07:I8 в чате: «Переименовать сессию» меняет название вкладки, «Удалить чат» после подтверждения убирает
    вкладку и сессию (Claude — «восстановить нельзя»)."""
    from fake_bridge import pid
    login = f"code-chat-toolbar-manage-{width}"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат студии")})
    machine.chat_manage = True
    aid, sb = code_online(live, login, machine)
    tab = f"document.querySelector('#code-tabbar .code-tab[data-chat=\"{CODE_CHAT_A}\"]')"
    open_session_menu = [*([("click", "#code-status-more")] if width == 320 else []),
                         ("click", "#code-session-actions")]
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *open_session_menu,
            ("eval", "items", "[...document.querySelectorAll('#code-session-actions-menu:popover-open [role=menuitem]')]"
             ".map(item => item.textContent)"),
            ("click", "#code-chat-rename"), ("wait", "document.querySelector('#code-rename-dialog')?.open"),
            ("eval", "before", "document.querySelector('#code-rename-dialog input').value"),
            ("eval", "named", "document.querySelector('#code-rename-dialog input').value = 'Новое имя'"),
            ("click", "#code-rename-save"), ("wait", f"{tab}?.textContent.includes('Новое имя')"),
            *open_session_menu,
            ("click", "#code-chat-delete"), ("wait", "document.querySelector('#code-delete-dialog')?.open"),
            ("click", "#code-delete-confirm"),
            ("wait", f"location.hash === '#/code/{aid}/{pid('alpha')}' && !{tab}"),
            ("eval", "fits", NO_OVERFLOW)], width=width, mobile=width == 320)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["items"] == ["Переименовать сессию", "Удалить чат"]
    assert r["values"]["before"] == "Чат студии" and r["values"]["fits"] is True
    assert [q["title"] for q in code_requests(machine, "chat_rename")] == ["Новое имя"]
    assert CODE_CHAT_A not in machine.projects["alpha"]["chats"]


def test_code_push_click_opens_the_chat_in_an_open_studio(browser, live):
    """Нажатие на push при открытой студии: sw.js шлёт окну адрес code/<aid>/<pid>/<chat> — окно переходит в
    чат; адрес другого вида не открывается."""
    login = "code-push-click"
    live.add_user(login)
    aid, _ = enroll_live(live, login, "Спящий ПК")          # не на связи: чат — словами, без запросов к мосту
    chat = "55555555-5555-4555-8555-555555555555"
    href = f"code/{aid}/0123456789abcdef/{chat}"
    post = "navigator.serviceWorker.dispatchEvent(new MessageEvent('message', {{ data: {{ jobs: {!r} }} }}))"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "bad", post.format("code/7/../x")), ("eval", "badHash", settled("location.hash")),
        ("eval", "sent", post.format(href)),
        ("wait", f"location.hash === '#/{href}' && !!document.querySelector('#code-chat')"),
        ("eval", "page", "document.querySelector('#code-chat').dataset.chat"),
        ("wait", f"document.querySelector('#code-tabbar .code-tab[aria-selected=true]')?.dataset.chat === '{chat}'"),
        ("eval", "tabs", "[...document.querySelectorAll('#code-tabbar .code-tab')].map((t) => [t.dataset.chat,"
                         " t.querySelector('.code-tab-title').textContent])")])
    assert not r.get("failed"), r
    assert r["values"]["badHash"] == "#/chat" and r["values"]["page"] == chat
    assert r["values"]["tabs"] == [[chat, ""]]  # компьютер спит: список сессий ещё не прочитан
    assert not problems(r), problems(r)


@pytest.mark.parametrize("engine,width", [("claude", 320), ("codex", 1280)])
def test_code_screenshots_paste_pick_drop_and_retry(browser, live, engine, width):
    """Скриншоты тремя способами; черновик переживает вкладки и отказ, без текста уходит обеим системам."""
    from test_codex import CATALOG
    login = "screenshots-" + engine
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Скриншоты")})
    machine.codex = CATALOG
    machine.script = [{"k": "text", "text": "Вижу скриншоты"}, {"k": "done", "status": "done"}]
    aid, sb = code_online(live, login, machine)
    setup_file = """(() => { window.shot = new File([Uint8Array.from(atob(%s), (c) => c.charCodeAt(0))],
      'screen.png', {type: 'image/png'}); window.shots = new DataTransfer(); shots.items.add(shot); return true; })()""" % json.dumps(base64.b64encode(PNG_REAL).decode())
    pick = "(() => { const p = document.querySelector('#code-image-input'); p.files = shots.files; p.dispatchEvent(new Event('change')); return true; })()"
    paste = "document.querySelector('#code-text').dispatchEvent(new ClipboardEvent('paste', {clipboardData: shots, bubbles: true, cancelable: true}))"
    drop = "(() => { const dt = new DataTransfer(); dt.items.add(shot); return document.querySelector('#code-composer').dispatchEvent(new DragEvent('drop', {dataTransfer: dt, bubbles: true, cancelable: true})); })()"
    fail_once = """(() => { const real = window.fetch; let fail = true;
      window.fetch = (u, o) => { if (fail && String(u).includes('/turn')) { fail = false;
        return Promise.resolve(new Response(JSON.stringify({detail: {code: 'invalid', message: 'Попробуйте ещё'}}),
          {status: 422, headers: {'content-type': 'application/json'}})); } return real(u, o); }; return true; })()"""
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *([("click", "#code-tab-add"), ("wait", "!!document.querySelector('#code-new-codex')"),
                ("click", "#code-new-codex"), ("wait", "document.querySelector('#code-chat')?.dataset.engine === 'codex'"
                " && document.querySelector('#code-chat').dataset.loaded === '1'")] if engine == "codex" else []),
            ("eval", "file", setup_file), ("eval", "paste", paste),
            ("wait", "document.querySelectorAll('#code-images img').length === 1"),
            ("eval", "pick", pick), ("wait", "document.querySelectorAll('#code-images img').length === 2"),
            ("eval", "drop", drop), ("wait", "document.querySelectorAll('#code-images img').length === 3"),
            ("click", ".code-image-remove"), ("eval", "count", "document.querySelectorAll('#code-images img').length"),
            ("click", "#code-tab-files"), ("wait", "!!document.querySelector('#code-files')"),
            ("click", "#code-tab-chat"), ("wait", "document.querySelectorAll('#code-images img').length === 2"),
            ("eval", "stored", "JSON.stringify({...localStorage, ...sessionStorage}).includes('screen.png')"),
            ("eval", "fail", fail_once), ("click", "#code-send"),
            ("wait", "document.querySelector('#code-status').textContent === 'Попробуйте ещё'"),
            ("eval", "kept", "document.querySelectorAll('#code-images img').length"),
            ("click", "#code-send"),
            ("wait", "document.querySelector('#code-stop').hidden && document.querySelector('#code-feed').textContent.includes('Вижу скриншоты')"),
            ("eval", "sent", "[...document.querySelectorAll('.code-sent-image')].map((i) => i.naturalWidth > 0)"),
            ("eval", "cleared", "document.querySelectorAll('#code-images img').length"),
            ("eval", "fits", NO_OVERFLOW)], width=width, mobile=width == 320)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    values = r["values"]
    assert values["count"] == values["kept"] == 2 and values["cleared"] == 0
    assert values["sent"] == [True, True] and values["fits"] and not values["stored"]
    [turn] = code_requests(machine, "turn")
    assert turn["text"] == "" and turn.get("engine", "claude") == engine
    assert turn["images"] == [{"mime": "image/png", "data": base64.b64encode(PNG_REAL).decode()}] * 2
    assert not known_refusals(problems(r), 422), problems(r)


def test_code_turn_streams_text_and_steps(browser, live):
    """«Отправить» — ход потоком: текст по кускам в одном ответе (разметка), шаги с итогом (ошибка — классом),
    «Открыть файл» — только у шага Read/Edit/Write с путём внутри проекта; после done «Остановить» не видно.
    Модель и усилие — первый пункт «по умолчанию» (null — прежние модель и усилие чата): у чата с историей выбор
    устройства не подставляется; ссылка файла ведёт на вкладку «Файлы»."""
    from fake_bridge import T0, pid
    login = "code-turn"
    live.add_user(login)
    before = [{"id": "m-0", "role": "user", "text": "Раньше", "steps": [], "time": T0},
              {"id": "m-1", "role": "assistant", "text": "Было", "steps": [], "time": T0}]
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A", messages=before)})
    machine.script = [{"k": "text", "text": "Сейчас "}, {"k": "text", "text": "**проверю**."},
                      {"k": "step", "id": "s1", "tool": "Bash", "input": {"command": "pytest -q", "timeout": 60}},
                      {"k": "result", "id": "s1", "text": "3 passed", "error": False},
                      {"k": "step", "id": "s2", "tool": "Read", "input": {"file_path": "C:\\work\\Projects\\ALPHA\\src\\app.py"}},
                      {"k": "result", "id": "s2", "text": "нет файла", "error": True},
                      {"k": "step", "id": "s3", "tool": "Edit", "input": {"file_path": "C:\\work\\projects\\beta\\x.py"}},
                      {"k": "text", "text": " Готово."}, {"k": "done", "status": "done"}]
    machine.projects["alpha"]["files"] = {"src/app.py": b"print(1)\n"}   # ссылка шага его и откроет
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
            ("eval", "saved", f"localStorage.setItem('studio-code-choice:{aid}',"
                              " JSON.stringify({ model: 'sonnet', effort: 'high' }))"),
            *code_chat(aid, CODE_CHAT_A),
            ("eval", "labels", "[...document.querySelectorAll('.pick')]"
                               ".filter(l => !l.hidden).map((l) => l.firstChild.textContent)"),
            ("eval", "options", "['#code-model', '#code-effort'].map((s) => [...document.querySelector(s).options]"
                                ".map((o) => [o.value, o.textContent]))"),
            ("eval", "picked", "[document.querySelector('#code-model').value, document.querySelector('#code-effort').value]"),
            ("eval", "words", "['#code-send', '#code-stop'].map((s) => document.querySelector(s).textContent)"),
            ("eval", "note", "!!document.querySelector('#code-shared-note')"),
            *code_send("Запусти тесты"),
            ("wait", CODE_IDLE_AFTER.format(n=2) + " && [...document.querySelectorAll('.code-msg.assistant .md')]"
                     ".pop().textContent.includes('Готово')"),
            ("eval", "msgs", CODE_MSGS), ("eval", "steps", CODE_STEPS),
            ("eval", "stop", "document.querySelector('#code-stop').hidden"),
            ("eval", "field", "document.querySelector('#code-text').value"),
            ("eval", "stored", "JSON.stringify({ ...localStorage, ...sessionStorage }).includes('Запусти')"),
            ("eval", "fits", NO_OVERFLOW),
            ("click", ".code-step-file"),
            ("wait", "document.querySelector('#code-tab-files')?.getAttribute('aria-selected') === 'true'"),
            ("eval", "hash", "location.hash")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["labels"] == ["Модель", "Усилие", "Права"]
    assert v["options"] == [[["", "opus"], ["opus", "Opus"], ["sonnet", "Sonnet"]],
                            [["", "high"], ["low", "low"], ["high", "high"]]]
    assert v["picked"] == ["", ""]
    assert v["words"] == ["Отправить", "Остановить"] and v["note"] is False
    assert v["msgs"] == [["user", "Раньше"], ["assistant", "Было"], ["user", "Запусти тесты"],
                         ["assistant", "Сейчас проверю. Готово."]]
    assert v["steps"] == [["Bash", "pytest -q", "3 passed", False, None],
                          ["Read", "C:\\work\\Projects\\ALPHA\\src\\app.py", "нет файла", True, "Открыть файл"],
                          ["Edit", "C:\\work\\projects\\beta\\x.py", "", False, None]]
    assert v["stop"] is True and v["field"] == "" and v["stored"] is False and v["fits"] is True
    assert v["hash"] == f"#/code/{aid}/{pid('alpha')}?tab=files"
    turn, = code_requests(machine, "turn")
    assert (turn["chat"], turn["text"], turn["model"], turn["effort"]) == (CODE_CHAT_A, "Запусти тесты", None, None)
    assert not problems(r), problems(r)


def test_code_permission_card_yes_and_always(browser, live):
    """Карточка разрешения: слова, инструмент и ввод, «Да» / «Да, больше не спрашивать» / «Нет» и поле; на 320 px
    без прокрутки вбок. «Да» — allow, ход дошёл до done, карточка ушла; второй ход — «Да, больше не спрашивать»
    — always."""
    from fake_bridge import pid
    login = "code-allow"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [{"k": "text", "text": "Нужно удалить сборку."}, code_permission("r1", True),
                      {"k": "text", "text": " Удалил."}, {"k": "done", "status": "done"}]
    aid, sb = code_online(live, login, machine)
    card = ".code-ask[data-request='r1']"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *code_send("Почисти сборку"), ("wait", f"document.querySelector(\"{card}\")"),
            ("eval", "card", f"""(() => {{ const c = document.querySelector("{card}");
              return [c.querySelector('.code-ask-title').textContent, c.querySelector('.code-ask-tool').textContent,
                JSON.parse(c.querySelector('.code-ask-input').textContent),
                [...c.querySelectorAll('.code-ask-actions button')].map((b) => b.textContent),
                c.querySelector('textarea.code-ask-instead').placeholder]; }})()"""),
            ("eval", "stop", "!document.querySelector('#code-stop').hidden"),
            ("eval", "fits", NO_OVERFLOW),
            ("click", f"{card} .code-ask-yes"),
            ("wait", CODE_IDLE_AFTER.format(n=1) + " && document.querySelector('.code-msg.assistant .md').textContent.includes('Удалил')"),
            ("eval", "msgs", CODE_MSGS)], width=320, mobile=True)
        assert not r.get("failed"), r
        v = r["values"]
        assert v["card"] == ["Claude Code просит разрешения", "Bash", {"command": "rm -rf build"},
                             ["Да", "Да, больше не спрашивать", "Нет"], "Что сделать вместо этого (необязательно)"]
        assert v["stop"] is True and v["fits"] is True
        assert v["msgs"] == [["user", "Почисти сборку"], ["assistant", "Нужно удалить сборку. Удалил."]]
        answer, = code_requests(machine, "answer")
        assert (answer["request_id"], answer["decision"], answer["message"], answer["answers"]) == ("r1", "allow", None, None)
        assert not known_refusals(problems(r), 409), problems(r)

        machine.script = [code_permission("r2", True), {"k": "done", "status": "done"}]
        r = browser.drive(live.url + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}", [("wait", READY),
            code_loaded(CODE_CHAT_A), *code_send("Ещё раз"),
            ("wait", "document.querySelector(\".code-ask[data-request='r2']\")"),
            ("click", ".code-ask[data-request='r2'] .code-ask-always"),
            ("wait", CODE_IDLE_AFTER.format(n=2))], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert [(q["request_id"], q["decision"]) for q in code_requests(machine, "answer")] == [("r1", "allow"),
                                                                                         ("r2", "always")]
    assert not known_refusals(problems(r), 409), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_code_subtask_permission_card_names_the_subagent(browser, live, width):
    """Запрос субагента (`subtask` у `ask`): над карточкой «Подзадача · <имя>», длинное имя не уводит страницу
    вбок; ответ — обычный answer того же request_id. Карточка без поля — без этой строки."""
    login = f"code-subtask-{width}"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    name = "Ревизор " + "очень-длинное-имя-субагента" * 4
    machine.script = [{**code_permission("r1", False, "Shell", {"command": "git status"}), "subtask": name},
                      code_permission("r2", False), {"k": "done", "status": "done"}]
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *code_send("Запусти субагента"), ("wait", "document.querySelector(\".code-ask[data-request='r1']\")"),
            ("eval", "card", """(() => { const c = document.querySelector(".code-ask[data-request='r1']");
              return [c.firstElementChild.className, c.firstElementChild.textContent,
                c.querySelector('.code-ask-title').textContent, c.querySelector('.code-ask-tool').textContent]; })()"""),
            ("eval", "fits", NO_OVERFLOW),
            ("click", ".code-ask[data-request='r1'] .code-ask-yes"),
            ("wait", "document.querySelector(\".code-ask[data-request='r2']\")"),
            ("eval", "plain", "!document.querySelector(\".code-ask[data-request='r2'] .code-ask-subtask\")"),
            ("click", ".code-ask[data-request='r2'] .code-ask-yes"),
            ("wait", CODE_IDLE_AFTER.format(n=1))], width=width, mobile=width == 320)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["card"] == ["code-ask-subtask muted small", f"Подзадача · {name}", "Claude Code просит разрешения", "Shell"]
    assert v["fits"] is True and v["plain"] is True
    assert [(a["request_id"], a["decision"]) for a in code_requests(machine, "answer")] == [("r1", "allow"), ("r2", "allow")]
    assert not known_refusals(problems(r), 409), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_code_answer_stays_disabled_during_a_request_and_allows_retry(browser, live, width):
    login = f"answer-pending-{width}"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат")})
    machine.script = [code_permission("r1", True, "Read", {"file_path": "README.md"}), {"k": "done", "status": "done"}]
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *code_send("Проверь описание"), ("wait", "document.querySelector('.code-ask-yes:enabled')"),
            ("eval", "delay", """(() => {
              const real = window.fetch;
              window.fetch = (url, init) => {
                if (!url.endsWith('/answer')) return real(url, init);
                window.fetch = real;
                return new Promise((resolve, reject) => { window.failAnswer = () => reject(new TypeError()); });
              };
            })()"""),
            ("click", ".code-ask-yes"), ("wait", "!!window.failAnswer"),
            # Вложение к следующему сообщению обновляет все кнопки ещё до окончания POST /answer.
            put_file("#code-image-input", PNG_REAL),
            ("eval", "disabled", """!document.querySelector('.code-ask button:enabled')
              && document.querySelector('#code-ask-pin-allow').disabled
              && document.querySelector('#code-ask-pin-deny').disabled"""),
            ("eval", "fail", "window.failAnswer()"),
            ("wait", "document.querySelector('.code-ask-error').textContent && document.querySelector('#code-ask-pin-allow:enabled')"),
            ("click", "#code-ask-pin-allow"), ("wait", CODE_IDLE_AFTER.format(n=1)),
            ("eval", "fits", NO_OVERFLOW)], width=width, mobile=width == 320)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["disabled"] and r["values"]["fits"]
    assert [a["request_id"] for a in code_requests(machine, "answer")] == ["r1"]
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_permission_no_with_words(browser, live):
    """«Нет» со словами в поле — deny и message; без предложенного правила кнопки «Да, больше не спрашивать» нет."""
    login = "code-deny"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [code_permission("r1", False, "Write", {"file_path": "C:\\work\\projects\\alpha\\a.txt", "content": "x"}),
                      {"k": "done", "status": "done"}]
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *code_send("Запиши файл"), ("wait", "document.querySelector('.code-ask')"),
            ("eval", "always", "!!document.querySelector('.code-ask-always')"),
            ("type", ".code-ask-instead", "Сначала покажи план"), ("click", ".code-ask-no"),
            ("wait", CODE_IDLE_AFTER.format(n=1))], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["always"] is False
    answer, = code_requests(machine, "answer")
    assert (answer["decision"], answer["message"], answer["answers"]) == ("deny", "Сначала покажи план", None)
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_question_card_sends_answers(browser, live):
    """Вопрос агента: переключатели у вопроса с одним ответом, флажки у multi; «Ответить» — allow и answers
    «вопрос → ответ» (несколько — через запятую)."""
    login = "code-question"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [{"k": "ask", "request_id": "q1", "kind": "question", "questions": [
        {"question": "Какую базу взять?", "header": "База", "multi": False,
         "options": [{"label": "SQLite", "description": "файл"}, {"label": "Postgres", "description": "сервер"}]},
        {"question": "Что проверить?", "header": "Проверки", "multi": True,
         "options": [{"label": "Тесты", "description": ""}, {"label": "Линтер", "description": ""},
                     {"label": "Типы", "description": ""}]}]},
        {"k": "text", "text": "Беру Postgres."}, {"k": "done", "status": "done"}]
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *code_send("Настрой базу"), ("wait", "document.querySelector(\".code-ask[data-request='q1']\")"),
            ("eval", "kinds", """[...document.querySelectorAll('.code-ask-question')].map((f) =>
              [f.querySelector('legend').textContent, [...f.querySelectorAll('input:not(.code-ask-own)')].map((i) => i.type)])"""),
            ("eval", "button", "document.querySelector('.code-ask-answer').textContent"),
            ("eval", "fits", NO_OVERFLOW),
            ("click", ".code-ask input[value='Postgres']"), ("click", ".code-ask input[value='Тесты']"),
            ("click", ".code-ask input[value='Типы']"), ("click", ".code-ask-answer"),
            # конечная отрисовка Markdown очищает текст ответа и заполняет его следующим кадром
            ("wait", CODE_IDLE_AFTER.format(n=1)
             + " && document.querySelector('.code-msg.assistant .code-timeline-text')?.textContent.trim()"),
            ("eval", "msgs", CODE_MSGS)], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["kinds"] == [["База", ["radio", "radio"]], ["Проверки", ["checkbox", "checkbox", "checkbox"]]]
    assert v["button"] == "Ответить" and v["fits"] is True
    assert v["msgs"] == [["user", "Настрой базу"], ["assistant", "Беру Postgres."]]
    answer, = code_requests(machine, "answer")
    assert (answer["request_id"], answer["decision"], answer["message"]) == ("q1", "allow", None)
    assert answer["answers"] == {"Какую базу взять?": "Postgres", "Что проверить?": "Тесты, Типы"}
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_question_own_answer(browser, live):
    """«Свой ответ» у каждого вопроса (в Claude Code — «Other»): написан — уходит строкой вместо отмеченного; у
    соседнего вопроса без своего ответа — отмеченное. Ни своего, ни отмеченного — запроса нет."""
    login = "code-own"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [{"k": "ask", "request_id": "q1", "kind": "question", "questions": [
        {"question": "Какую базу взять?", "header": "База", "multi": False,
         "options": [{"label": "SQLite", "description": ""}, {"label": "Postgres", "description": ""}]},
        {"question": "Что проверить?", "header": "Проверки", "multi": True,
         "options": [{"label": "Тесты", "description": ""}, {"label": "Линтер", "description": ""}]}]},
        {"k": "text", "text": "Беру DuckDB."}, {"k": "done", "status": "done"}]
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *code_send("Настрой базу"), ("wait", "document.querySelector(\".code-ask[data-request='q1']\")"),
            ("eval", "own", "[...document.querySelectorAll('.code-ask-question')].map((f) =>"
                            " (i => [i.type, i.placeholder, i.maxLength])(f.querySelector('.code-ask-own')))"),
            ("eval", "fits", NO_OVERFLOW),
            ("click", ".code-ask-answer"), ("eval", "nothing", settled("true", 300)),
            ("type", ".code-ask-question:first-of-type .code-ask-own", "  DuckDB  "),
            ("click", ".code-ask input[value='Тесты']"), ("click", ".code-ask-answer"),
            ("wait", CODE_IDLE_AFTER.format(n=1))], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["own"] == [["text", "Свой ответ", 2000]] * 2 and v["fits"] is True
    answer, = code_requests(machine, "answer")
    assert (answer["decision"], answer["answers"]) == ("allow", {"Какую базу взять?": "DuckDB", "Что проверить?": "Тесты"})
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_ask_cards_keep_typed_answers_across_a_snapshot(browser, live):
    """Набранный «Свой ответ», отметки и «Что сделать вместо этого» переживают снимок хода (вкладка ушла с экрана и
    вернулась — live заново): карточка того же запроса остаётся той же, ответ уходит с набранным."""
    login = "code-ask-keep"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [{"k": "ask", "request_id": "q1", "kind": "question", "questions": [
        {"question": "Что проверить?", "header": "Проверки", "multi": True,
         "options": [{"label": "Тесты", "description": ""}, {"label": "Линтер", "description": ""}]},
        {"question": "Какую базу взять?", "header": "База", "multi": False,
         "options": [{"label": "SQLite", "description": ""}]}]},
        code_permission("r1", False), {"k": "done", "status": "done"}]
    aid, sb = code_online(live, login, machine)
    lives = "window.codeCalls.filter((c) => c[1].endsWith('/live')).length"
    snapshot = [("eval", "before", f"window.livesBefore = {lives}"), hide(), show(),
                ("wait", f"{lives} > window.livesBefore"), ("eval", "settled", settled("true", 800))]
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            ("eval", "spy", CODE_SPY), *code_send("Настрой базу"),
            ("wait", "document.querySelector(\".code-ask[data-request='q1']\")"),
            ("click", ".code-ask input[value='Тесты']"),
            ("type", ".code-ask-question:last-of-type .code-ask-own", "DuckDB"), *snapshot,
            ("eval", "question", """(() => { const c = document.querySelector(".code-ask[data-request='q1']");
              return [c.querySelector("input[value='Тесты']").checked,
                c.querySelector('.code-ask-question:last-of-type .code-ask-own').value]; })()"""),
            ("click", ".code-ask-answer"),
            ("wait", "document.querySelector(\".code-ask[data-request='r1']\")"),
            ("type", ".code-ask-instead", "Сначала покажи план"), *snapshot,
            ("eval", "instead", "document.querySelector(\".code-ask[data-request='r1'] .code-ask-instead\").value"),
            ("eval", "cards", "document.querySelectorAll('.code-ask').length"),
            ("click", ".code-ask-no"), ("wait", CODE_IDLE_AFTER.format(n=1))], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["question"] == [True, "DuckDB"]
    assert v["instead"] == "Сначала покажи план" and v["cards"] == 1
    first, second = code_requests(machine, "answer")
    assert first["answers"] == {"Что проверить?": "Тесты", "Какую базу взять?": "DuckDB"}
    assert (second["decision"], second["message"]) == ("deny", "Сначала покажи план")
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_turn_error_without_message_says_error(browser, live):
    """Конец хода с ошибкой без слов — «Ошибка», без висящего двоеточия; со словами — «Ошибка: <слова>»."""
    from fake_bridge import pid
    login = "code-error"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [{"k": "text", "text": "Начал"}, {"k": "done", "status": "error"}]
    aid, sb = code_online(live, login, machine)
    end = "[...document.querySelectorAll('.code-turn-end')].map((e) => [e.textContent, e.classList.contains('error')])"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *code_send("Сделай"), ("wait", "document.querySelector('.code-turn-end')"), ("eval", "end", end)],
            width=320, mobile=True)
        assert not r.get("failed"), r
        assert r["values"]["end"] == [["Ошибка", True]]
        machine.script = [{"k": "done", "status": "error", "message": "сбой модели"}]
        r = browser.drive(live.url + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}", [("wait", READY),
            code_loaded(CODE_CHAT_A), *code_send("Ещё"), ("wait", "document.querySelector('.code-turn-end')"),
            ("eval", "end", end)], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["end"] == [["Ошибка: сбой модели", True]]
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_idle_tab_polls_live(browser, live):
    """Чат на простое: live ответил idle — через IDLE_POLL_SEC снова live, пока страница видна; ход, начатый в другом
    месте, страница показывает снимком без перезагрузки."""
    login = "code-idle-poll"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.passive_requests = True
    aid, sb = code_online(live, login, machine)

    def start():
        wait_for(lambda: len(code_requests(machine, "watch")) >= 2, 60)      # страница уже опрашивает
        code_start_elsewhere(machine, CODE_CHAT_A, "С другого устройства", [{"k": "text", "text": "Из другой вкладки"}])

    mover = threading.Thread(target=start, daemon=True)
    mover.start()
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            ("wait", "document.querySelector('#code-chat').dataset.running === '1'"
                     " && document.querySelector('.code-msg.assistant .md')?.textContent.trim() === 'Из другой вкладки'")],
            width=320, mobile=True, init=CODE_FAST_IDLE)
        mover.join(10)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    watches = code_requests(machine, "watch")
    assert len(watches) >= 3 and code_requests(machine, "turn") == []
    # Открытие чата — действие владельца, опрос по таймеру — фоновый: срок PIN компьютера не продлевает.
    assert "passive" not in watches[0] and all(q.get("passive") is True for q in watches[1:]), watches
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_done_before_snapshot_reloads_history(browser, live):
    """Ход кончился между ответом на watch и снимком: поток live приносит только done — страница перечитывает
    историю, и ответ хода виден без перезагрузки."""
    from fake_bridge import FakeMachine

    class DoneFirst(FakeMachine):
        def _op_watch(self, req, events):
            self._chat(req)
            if req.get("chat") not in self.running:
                return {"running": False}
            self._finish(req["chat"], events, {"k": "done", "status": "done"})     # вместо снимка
            return {"running": True}

    login = "code-done-first"
    live.add_user(login)
    machine = DoneFirst(projects={"alpha": {"chats": {CODE_CHAT_A: code_session("Чат A")}}})
    code_start_elsewhere(machine, CODE_CHAT_A, "Задача", [{"k": "text", "text": "Итог"}])
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            # Markdown ответа из истории рисуется следующим кадром: узел уже в ленте, текста ещё нет
            ("wait", CODE_IDLE_AFTER.format(n=1)
             + " && document.querySelector('.code-msg.assistant .code-timeline-text')?.textContent.trim()"),
            ("eval", "msgs", CODE_MSGS)], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["msgs"] == [["user", "Задача"], ["assistant", "Итог"]]
    assert len(code_requests(machine, "history")) >= 2
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_turn_running_and_timeout_open_live(browser, live):
    """«Отправить» отвергнут: 409 running (ход уже начат в другом месте) — слова и live: страница показывает
    идущий ход снимком, задание остаётся в поле. 504 timeout (ход, может быть, начат) — страница сверяет историю:
    ход там есть — live без слов об ошибке, задание ушло из поля (повтор не начнёт его второй раз)."""
    from fake_bridge import pid
    login = "code-busy"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    aid, sb = code_online(live, login, machine)
    here = f"code/{aid}/{pid('alpha')}/{CODE_CHAT_A}"
    shown = ("document.querySelector('#code-chat').dataset.running === '1'"
             " && document.querySelector('.code-msg.assistant .md')?.textContent.trim() === '{text}'")
    running = (f"fetch('/api/code/agents/{aid}/projects/{pid('alpha')}/chats').then((r) => r.json())"
               ".then((j) => j.items.some((c) => c.running))")

    def start():
        wait_for(lambda: code_requests(machine, "watch"), 60)
        code_start_elsewhere(machine, CODE_CHAT_A, "Где-то ещё", [{"k": "text", "text": "Идёт"}])

    mover = threading.Thread(target=start, daemon=True)
    mover.start()
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            ("wait", running), *code_send("Моё"), ("wait", shown.format(text="Идёт")),
            ("eval", "status", "document.querySelector('#code-status').textContent"),
            ("eval", "field", "document.querySelector('#code-text').value")], width=320, mobile=True)
        mover.join(10)
        assert not r.get("failed"), r
        assert r["values"]["status"] == "В чате уже идёт ход" and r["values"]["field"] == "Моё"
        assert not known_refusals(problems(r), 409), problems(r)

        machine.running.clear()
        machine.script = [{"k": "text", "text": "Начал"}]
        r = browser.drive(live.url + f"/#/{here}", [("wait", READY), code_loaded(CODE_CHAT_A),
            ("eval", "timeout", CODE_TURN_TIMEOUT), *code_send("Долгое"), ("wait", shown.format(text="Начал")),
            ("wait", "document.querySelector('#code-text').value === ''"),
            ("eval", "status", "document.querySelector('#code-status').textContent")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert r["values"]["status"] != "Компьютер не ответил"
    assert [q["text"] for q in code_requests(machine, "turn")] == ["Моё", "Долгое"]     # «Где-то ещё» — мимо студии
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_answer_in_one_tab_removes_card_in_other(browser, live):
    """Две вкладки одного чата (Review Focus 2): ответ на карточку в одной — событие asked, и карточка уходит и во
    второй, хотя ход идёт дальше (следующая карточка видна в обеих)."""
    login = "code-two-tabs"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [code_permission("r1", False), {"k": "text", "text": "Дальше"}, code_permission("r2", False)]
    aid, sb = code_online(live, login, machine)
    card = "document.querySelector(\".code-ask[data-request='{id}']\")"
    first = {}

    def tab_one():
        first["r"] = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *code_send("Почисти"), ("wait", card.format(id="r1")),
            ("wait", f"!{card.format(id='r1')} && {card.format(id='r2')}"
                     " && document.querySelector('.code-msg.assistant .md').textContent.trim() === 'Дальше'"),
            ("eval", "msgs", CODE_MSGS)],
            width=320, mobile=True, init=ALWAYS_VISIBLE, timeout=60000)

    one = threading.Thread(target=tab_one, daemon=True)
    one.start()
    try:
        wait_for(lambda: "r1" in machine.running.get(CODE_CHAT_A, {}).get("asks", {}), 90)
        r = browser.drive(live.url + "/", [("wait", READY), *code_chat(aid, CODE_CHAT_A),
            ("wait", card.format(id="r1")), ("click", "#code-take-session"),
            ("wait", "document.querySelector('#code-session-notice').hidden"),
            ("click", ".code-ask[data-request='r1'] .code-ask-yes"),
            ("wait", f"!{card.format(id='r1')} && {card.format(id='r2')}")], width=320, mobile=True, init=ALWAYS_VISIBLE)
        one.join(90)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    assert not first["r"].get("failed"), first["r"]
    assert first["r"]["values"]["msgs"] == [["user", "Почисти"], ["assistant", "Дальше"]]
    assert [(q["request_id"], q["decision"]) for q in code_requests(machine, "answer")] == [("r1", "allow")]
    assert not known_refusals(problems(r), 409), problems(r)
    assert not known_refusals(problems(first["r"]), 409), problems(first["r"])


def test_code_live_snapshot_replaces_partial_cli_history(browser, live):
    """CLI уже записал начало ответа. При открытии и сверке вкладки оно есть и в снимке хода."""
    from test_codex import CATALOG
    login = "code-live-overlap"
    live.add_user(login)
    text = "Проверю описание проекта."
    history = [{"id": "u0", "role": "user", "text": "Первая задача", "steps": []},
               {"id": "a0", "role": "assistant", "text": text, "steps": []}]
    session = code_session("История", messages=history)
    session["engine"] = "codex"
    machine = code_free_machine({CODE_CHAT_A: session})
    machine.codex = CATALOG
    machine.passive_requests = True
    code_start_elsewhere(machine, CODE_CHAT_A, "Вторая задача", [
        {"k": "text", "text": text, "block": "comment"},
        {"k": "step", "id": "cmd", "tool": "Shell", "input": {"command": "git status"}},
        {"k": "text", "text": "Нашёл изменения.", "block": "next"}])
    machine._op_steer({"project": fake_bridge.pid("alpha"), "chat": CODE_CHAT_A,
                       "text": "Проверь также ссылки", "engine": "codex"}, [])
    history.append({"id": "saved", "role": "assistant", "text": text, "steps": []})
    original = machine._op_history

    def updated(req, events):
        if req.get("passive") and history[-1]["id"] == "saved":
            history[0]["text"] = "Прежняя задача"
            history[-1]["steps"] = machine.running[CODE_CHAT_A]["steps"]
            history.append({"id": "clarify", "role": "user", "text": "Проверь также ссылки", "forkable": False})
        return original(req, events)

    machine._op_history = updated
    aid, channel = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            ("wait", "document.querySelector('#code-feed').textContent.includes('Нашёл изменения.')"),
            ("eval", "open", CODE_MSGS),
            controlled_visibility(True), controlled_visibility(False),
            ("wait", "document.querySelector('#code-feed').textContent.includes('Прежняя задача') && "
                     "document.querySelector('#code-feed .code-timeline-text')?.textContent.includes('Проверю') && "
                     "document.querySelector('#code-feed').textContent.includes('Нашёл изменения.')"),
            ("eval", "back", CODE_MSGS),
            ("eval", "steps", "document.querySelectorAll('#code-feed .code-step').length")],
            width=1280, init=CONTROLLED_VISIBILITY)
    finally:
        channel.stop()
    assert not r.get("failed"), r
    expected = [["assistant", text], ["user", "Вторая задача"], ["assistant", text + " Нашёл изменения."],
                ["user", "Проверь также ссылки"]]
    assert r["values"]["open"] == [["user", "Первая задача"], *expected]
    assert r["values"]["back"] == [["user", "Прежняя задача"], *expected]
    assert r["values"]["steps"] == 1
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_return_to_tab_keeps_running_turn_text(browser, live):
    """Вкладка ушла в фон посреди хода и вернулась: перечитанная история не стирает текст идущего хода до снимка
    live — ни один кадр без него (MutationObserver; проверка — после кадра отрисовки). Ход кончился, пока вкладка
    была скрыта, — лента приходит к итоговой истории с одним ответом."""
    from fake_bridge import pid
    login = "code-return-running"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [{"k": "text", "text": "Пишу ответ"}, code_permission("r1", False),
                      {"k": "text", "text": " и дописал"}, {"k": "done", "status": "done"}]
    aid, sb = code_online(live, login, machine)
    endpoint = f"/api/code/agents/{aid}/projects/{pid('alpha')}/chats/{CODE_CHAT_A}"
    card = "document.querySelector(\".code-ask[data-request='r1']\")"
    watch = """(() => { const feed = document.querySelector('#code-feed'); window.feedGaps = 0;
      const missing = () => !feed.textContent.includes('Пишу ответ');
      new MutationObserver(() => { if (missing()) requestAnimationFrame(() => { if (missing()) window.feedGaps++; }); })
        .observe(feed, { childList: true, subtree: true, characterData: true });
      return true; })()"""
    frames = "new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))"
    # снимок live строит ленту хода заново (renderTimeline), а карточку того же запроса оставляет прежней (9d7ec88f)
    timeline = "document.querySelectorAll('#code-feed .code-steps > *')"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *code_send("Задача"), ("wait", f"{card} && document.querySelector('#code-feed').textContent.includes('Пишу ответ')"),
            ("eval", "marked", f"{card}.dataset.old = '1'; {timeline}.forEach((n) => {{ n.dataset.old = '1'; }});"
                               " window.livesBefore = window.liveOpened; true"),
            ("eval", "watching", watch),
            controlled_visibility(True), controlled_visibility(False),
            # снимок live пришёл: текст хода — в новых узлах
            ("wait", f"window.liveOpened > window.livesBefore && [...{timeline}]"
                     ".some((n) => !n.dataset.old && n.textContent.includes('Пишу ответ'))"),
            ("eval", "sameCard", f"{card}?.dataset.old === '1'"),
            ("eval", "frames", frames),
            ("eval", "gaps", "window.feedGaps"),
            ("eval", "running", CODE_MSGS),
            controlled_visibility(True),
            ("eval", "answered", f"import('/static/js/api.js').then((m) => m.api('POST', '{endpoint}/answer',"
                                 " { request_id: 'r1', decision: 'allow' })).then(() => true)"),
            controlled_visibility(False),
            ("wait", CODE_IDLE_AFTER.format(n=1)
                     + " && document.querySelector('#code-feed').textContent.includes('и дописал')"),
            ("eval", "frames2", frames),
            ("eval", "final", CODE_MSGS)], width=320, mobile=True, init=CONTROLLED_VISIBILITY)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["gaps"] == 0, v
    assert v["sameCard"] is True, v
    assert v["running"] == [["user", "Задача"], ["assistant", "Пишу ответ"]]
    assert v["final"] == [["user", "Задача"], ["assistant", "Пишу ответ и дописал"]]
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_stop_and_offline(browser, live):
    """«Остановить» — stop мосту, карточка ушла, «Ход прерван». Затем ход идёт и мост пропал — «Компьютер пропал
    со связи — жду его»; мост снова на связи — надпись ушла (новый канал закрыл сессии — к панели PIN, у
    компьютера без PIN — сразу open и снова этот чат: снимок идущего хода)."""
    import bridge
    from fake_bridge import SocketBridge, pid
    login = "code-stop"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [{"k": "text", "text": "Думаю"}, code_permission("r1", False)]
    aid, sb = code_online(live, login, machine)
    state = {}
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *code_send("Долгая задача"), ("wait", "document.querySelector('.code-ask')"),
            ("eval", "active_stop", "document.querySelector('.code-msg.user .code-prompt-stop') === null "
             "&& !document.querySelector('#code-stop').hidden"),
            ("click", "#code-stop"),
            ("wait", "document.querySelector('.code-turn-end') && " + CODE_IDLE_AFTER.format(n=1)),
            ("eval", "end", "document.querySelector('.code-turn-end').textContent"),
            ("eval", "stop", "document.querySelector('#code-stop').hidden && "
             "!document.querySelector('.code-prompt-stop:not([hidden])') && !document.querySelector('#code-send').disabled")],
            width=320, mobile=True)
        assert not r.get("failed"), r
        assert r["values"]["active_stop"] is True
        assert r["values"]["end"] == "Ход прерван" and r["values"]["stop"] is True
        assert len(code_requests(machine, "stop")) == 1 and not machine.running
        assert not known_refusals(problems(r), 409), problems(r)

        machine.script = [{"k": "text", "text": "Ещё думаю"}]

        def drop_and_return():
            wait_for(lambda: CODE_CHAT_A in machine.running and bridge.watching(aid, CODE_CHAT_A), 60)
            sb.stop()
            wait_for(lambda: aid not in bridge.LINKS)
            time.sleep(1.5)
            state["sb"] = SocketBridge(live.url, sb.key, machine).start()

        mover = threading.Thread(target=drop_and_return, daemon=True)
        mover.start()
        r = browser.drive(live.url + f"/#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}", [("wait", READY),
            code_loaded(CODE_CHAT_A), *code_send("Снова"),
            ("wait", f"document.querySelector('#code-status')?.textContent === '{CODE_WAITING}'"),
            ("eval", "stop", "document.querySelector('#code-stop').hidden"),
            ("wait", f"document.querySelector('#code-status')?.textContent !== '{CODE_WAITING}'"),
            ("wait", f"location.hash === '#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}'"
                     " && document.querySelector('#code-chat')?.dataset.running === '1'"
                     " && document.querySelector('.code-msg.assistant:last-child .md')?.textContent.trim() === 'Ещё думаю'")],
            width=320, mobile=True)
        mover.join(10)
    finally:
        sb.stop()
        if "sb" in state:
            state["sb"].stop()
    assert not r.get("failed"), r
    assert r["values"]["stop"] is True
    # повторный вход читает проекты без открытия; второе открытие — после нового канала
    assert [q.get("pin") for q in code_requests(machine, "open")] == [None, None]
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_reopened_chat_shows_history_and_more(browser, live):
    """250 сообщений: открыт короткий хвост; «Показать раньше» догружает всё без потерь и скрывает кнопку.
    При возврате на вкладку кнопка доступна и для истории из кэша. Поле — над вкладками телефона."""
    from fake_bridge import T0
    login = "code-history"
    live.add_user(login)
    messages = [{"id": f"m-{i}", "role": "user" if i % 2 == 0 else "assistant", "text": f"сообщение {i}",
                 "steps": [], "time": T0 + i} for i in range(250)]
    machine = code_free_machine({CODE_CHAT_A: code_session("Длинный", messages=messages),
                                 CODE_CHAT_B: code_session("Короткий")})
    machine.passive_requests = True   # счётчик источников отдельно читает те же страницы в фоне
    aid, sb = code_online(live, login, machine)
    first = "document.querySelector('#code-feed .code-msg .code-user-text').textContent.trim()"
    count = "document.querySelectorAll('#code-feed .code-msg').length"
    remaining = []
    for expected in (72, 102, 132, 162, 192, 222, 250):
        remaining.extend([("click", "#code-more"), ("wait", f"{count} === {expected}")])
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            ("eval", "n1", count), ("eval", "first1", first), ("eval", "more1", "document.querySelector('#code-more').textContent"),
            ("eval", "composer", """(() => { const c = document.querySelector('#code-composer').getBoundingClientRect();
              const rail = document.querySelector('#rail').getBoundingClientRect();
              return c.bottom <= rail.top + 1 && c.top >= 0; })()"""),
            ("eval", "fits", NO_OVERFLOW),
            *code_from_menu(CODE_CHAT_B), *code_tab_click(CODE_CHAT_A),
            ("eval", "restored", "!document.querySelector('#code-more').hidden"),
            ("click", "#code-more"), ("wait", f"{count} === 42"), ("eval", "first2", first),
            ("eval", "shown2", """new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => {
              const button = document.querySelector('#code-more');
              const {x, y, width, height} = button.getBoundingClientRect();
              resolve(!button.disabled && button.contains(document.elementFromPoint(x + width / 2, y + height / 2)));
            })))"""),
            *remaining, ("eval", "first3", first),
            # кнопка прячется после отрисовки последней страницы — кадром позже подсчёта сообщений
            ("wait", "document.querySelector('#code-more').hidden"),
            ("eval", "shown3", "!document.querySelector('#code-more').hidden")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert (v["n1"], v["first1"], v["more1"]) == (12, "сообщение 238", "Показать раньше")
    assert v["composer"] is True and v["fits"] is True
    assert v["restored"] is True
    assert (v["first2"], v["shown2"], v["first3"], v["shown3"]) == ("сообщение 208", True, "сообщение 0", False)
    assert [q["before"] for q in code_requests(machine, "history") if q["chat"] == CODE_CHAT_A and not q.get("passive")] == [
        None, None, 238, 208, 178, 148, 118, 88, 58, 28]
    assert not known_refusals(problems(r), 409), problems(r)


@pytest.mark.parametrize("engine,width", [("claude", 320), ("codex", 1280)])
def test_code_defaults_are_saved_in_settings_and_used_after_reload(browser, live, engine, width):
    from test_codex import PERSISTENT_CATALOG
    login = "settings-code-" + engine
    live.add_user(login)
    machine = code_free_machine()
    machine.codex = PERSISTENT_CATALOG
    aid, sb = code_online(live, login, machine)
    chosen_model = "long" if engine == "codex" else "sonnet"
    chosen_effort = "persistent" if engine == "codex" else "high"
    chosen_access = "read-only" if engine == "codex" else "plan"
    prefix = f"#code-defaults-{engine}"
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("settings/code"),
            ("wait", "!!document.querySelector('#code-defaults-save')"),
            set_value(prefix + "-model", chosen_model), set_value(prefix + "-effort", chosen_effort),
            set_value(prefix + "-access", chosen_access),
            ("click", "#code-defaults-save"),
            ("wait", "document.querySelector('#code-defaults-status').textContent.includes('Умолчания сохранены')"),
            ("eval", "fits", NO_OVERFLOW),
            ("eval", "reload", "location.reload()"), ("wait", READY),
            ("wait", f"document.querySelector('{prefix}-model')?.value === '{chosen_model}'"),
            ("eval", "effort", f"document.querySelector('{prefix}-effort').value"),
            *go("code"), ("wait", "!!document.querySelector('#code-projects li[data-pid]')"),
            *code_project(aid, "alpha"), ("wait", "!!document.querySelector('#code-new-chat')"),
            ("click", "#code-new-codex" if engine == "codex" else "#code-new-chat"),
            ("wait", "document.querySelector('#code-chat')?.dataset.loaded === '1'"),
            ("eval", "picked", "[document.querySelector('#code-model').value, document.querySelector('#code-effort').value]"),
            ("eval", "access", "document.querySelector('#code-access').value"),
            ("eval", "profile", f"(async () => (await {API}.api('GET', '/api/me')).code_defaults)()")],
            width=width, mobile=width == 320)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    values = r["values"]
    assert values["fits"] and values["effort"] == chosen_effort and values["picked"] == [chosen_model, chosen_effort]
    assert values["access"] == chosen_access
    assert values["profile"][engine] == {"model": chosen_model, "effort": chosen_effort, "access": chosen_access}
    other = "claude" if engine == "codex" else "codex"
    assert values["profile"][other] == {"model": None, "effort": None, "access": None}
    assert not known_refusals(problems(r), 409), problems(r)


@pytest.mark.parametrize("engine", ["claude", "codex"])
def test_code_concrete_settings_context_and_access_are_visible(browser, live, engine):
    from test_codex import CATALOG
    login = "code-state-" + engine
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Контекст")})
    machine.codex = CATALOG
    machine.context = {"used": 5000, "limit": 100000, "percent": 5}
    canonical = "gpt-6.1-sol" if engine == "codex" else "claude-opus-5-5"
    chosen = "read-only" if engine == "codex" else "plan"
    machine.script = [{"k": "settings", "model": canonical, "effort": "high", "access": chosen},
        {"k": "context", "used": 70000, "limit": 100000, "percent": 70},
        {"k": "text", "text": "Готово"}, {"k": "done", "status": "done"}]
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *([("click", "#code-tab-add"), ("wait", "!!document.querySelector('#code-new-codex')"),
                ("click", "#code-new-codex"), ("wait", "document.querySelector('#code-chat')?.dataset.engine === 'codex'"
                " && document.querySelector('#code-chat').dataset.loaded === '1'")] if engine == "codex" else []),
            ("eval", "before", "['#code-model', '#code-effort', '#code-access'].map((s) => document.querySelector(s).selectedOptions[0].textContent)"),
            ("eval", "context", "document.querySelector('#code-context-text').textContent"),
            set_value("#code-access", chosen), *code_send("Проверка"),
            ("wait", "document.querySelector('#code-context-meter').value === 70 && document.querySelector('#code-stop').hidden"),
            ("eval", "after", "['#code-model', '#code-effort', '#code-access'].map((s) => document.querySelector(s).selectedOptions[0].textContent)"),
            ("eval", "contextAfter", "document.querySelector('#code-context').title"), ("eval", "fits", NO_OVERFLOW)],
            width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    values = r["values"]
    assert all("умолчанию" not in v and "Загрузка" not in v and "получено" not in v for v in values["before"])
    assert values["context"] == "5%" and values["after"][0] == canonical
    assert "70" in values["contextAfter"] and values["fits"]
    [turn] = code_requests(machine, "turn")
    assert turn["access"] == chosen and turn.get("engine", "claude") == engine
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_account_defaults_apply_only_to_new_chats(browser, live):
    """Новые чаты берут умолчания учётки; выбор в чате их не меняет, начатые сессии продолжаются со своим."""
    from fake_bridge import pid
    login = "code-choice"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [{"k": "text", "text": "ок"}, {"k": "done", "status": "done"}]
    aid, sb = code_online(live, login, machine)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
            ("eval", "defaults", "(async () => { await " + API + ".api('PATCH', '/api/me', {code_defaults: {claude:"
              " {model: 'sonnet', effort: 'high'}}}); await " + API + ".loadMe(); return true; })()"),
            *code_chat(aid, CODE_CHAT_A),
            set_value("#code-model", "opus"), set_value("#code-effort", "low"),
            *code_send("привет"), ("wait", CODE_IDLE_AFTER.format(n=1)),
            ("eval", "stored", f"(async () => (await {API}.api('GET', '/api/me')).code_defaults.claude)()"),
            ("click", "#code-tab-add"), ("wait", "document.querySelector('#code-tab-menu #code-new-chat')"),
            ("click", "#code-tab-menu #code-new-chat"),
            ("wait", "/^#\\/code\\/\\d+\\/[0-9a-f]{16}\\/[0-9a-f-]{36}$/.test(location.hash)"
                     f" && location.hash.split('/').pop() !== '{CODE_CHAT_A}'"
                     " && document.querySelector('#code-chat')?.dataset.loaded === '1'"),
            ("eval", "picked", "[document.querySelector('#code-model').value, document.querySelector('#code-effort').value]"),
            ("eval", "newChat", "window.newChat = location.hash"),
            *code_send("и тут"),
            ("wait", "document.querySelector('#code-chat').dataset.running === '1'"),
            *go(f"code/{aid}/{pid('alpha')}/{CODE_CHAT_A}"), code_loaded(CODE_CHAT_A),
            ("eval", "again", "[document.querySelector('#code-model').value, document.querySelector('#code-effort').value]"),
            *code_send("снова"),
            ("wait", "document.querySelector('#code-chat').dataset.running === '1'"),
            ("eval", "stored2", f"(async () => (await {API}.api('GET', '/api/me')).code_defaults.claude)()"),
            # новый выбор устройства — уже начатому «новому» чату он не подставляется
            set_value("#code-model", "opus"), set_value("#code-effort", "low"),
            ("eval", "back", "location.hash = window.newChat"),
            ("wait", "location.hash === window.newChat && document.querySelector('#code-chat')?.dataset.loaded === '1'"
                     " && document.querySelector('#code-chat').dataset.chat === location.hash.split('/').pop()"),
            ("eval", "newAgain", "[document.querySelector('#code-model').value, document.querySelector('#code-effort').value]")],
            width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["stored"] == {"model": "sonnet", "effort": "high"} and v["picked"] == ["sonnet", "high"]
    assert v["again"] == ["", ""] and v["stored2"] == v["stored"] and v["newAgain"] == ["", ""]
    turns = code_requests(machine, "turn")
    assert [(q["text"], q["model"], q["effort"]) for q in turns] == [
        ("привет", "opus", "low"), ("и тут", "sonnet", "high"), ("снова", None, None)]
    assert turns[0]["chat"] == CODE_CHAT_A and turns[1]["chat"] != CODE_CHAT_A and turns[2]["chat"] == CODE_CHAT_A
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_foreign_session_warns_about_two_writers(browser, live):
    """Внешний чат — с предупреждением; чат Studio без метки первого хода — без него."""
    from contextlib import closing
    import db
    from fake_bridge import pid
    login = "code-shared"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A", tag=None), CODE_CHAT_B: code_session("Чат B", tag=None)})
    aid, sb = code_online(live, login, machine)
    try:
        with closing(db.connect(live.db_path)) as conn:
            conn.execute("INSERT INTO code_chats(user_id,agent_id,project,session_id,state,created,updated,origin)"
                         " SELECT user_id,id,?,?,'open',0,0,'studio' FROM agents WHERE id=?",
                         (pid('alpha'), CODE_CHAT_A, aid))
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_B),
            ("eval", "noteB", "document.querySelector('#code-shared-note')?.textContent ?? null"),
            ("eval", "here", CODE_PLACE),
            ("eval", "fits", NO_OVERFLOW),
            *go(f"code/{aid}/{pid('alpha')}/{CODE_CHAT_A}"), code_loaded(CODE_CHAT_A),
            ("eval", "noteA", "!!document.querySelector('#code-shared-note')")], width=320, mobile=True)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["noteB"] == ("Чат начат вне Studio. Если он ещё открыт в другом приложении, пишите только в одном месте, "
                          "чтобы ответы не перемешались.")
    assert v["here"] == "Рабочий ПК / alpha" and v["fits"] is True and v["noteA"] is False
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_hidden_page_drops_its_stream_and_returns_to_live(browser, live):
    """Страница ушла с экрана — свой поток она снимает (у службы нет наблюдателей чата: push уходит), вернулась —
    снова live, снимок догоняет ход; ход на машине идёт."""
    import bridge
    login = "code-hidden"
    initial_text = "Работаю"
    resumed_text = "Работаю дальше"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [{"k": "text", "text": initial_text}]
    aid, sb = code_online(live, login, machine)
    seen = []

    def signal(name):
        """Знак странице, что служба уже увидела нужное: имя компьютера в GET /api/agents."""
        live_sql(live, "UPDATE agents SET name = ? WHERE id = ?", (name, aid))

    def record():
        # условия — в Python, без пауз: наблюдатель есть (ход), снят (страница ушла), снова есть (вернулась)
        wait_for(lambda: CODE_CHAT_A in machine.running and bridge.watching(aid, CODE_CHAT_A), 60)
        seen.append(True)
        wait_for(lambda: not bridge.watching(aid, CODE_CHAT_A), 60)
        seen.append(False)
        machine.running[CODE_CHAT_A]["text"] = resumed_text
        signal("снят")
        wait_for(lambda: bridge.watching(aid, CODE_CHAT_A), 60)
        seen.append(True)
        signal("снова")

    named = "fetch('/api/agents').then((r) => r.json()).then((j) => j.items.some((a) => a.name === '{}'))"
    running = "document.querySelector('#code-chat').dataset.running === '1'"
    answer = "document.querySelector('.code-msg.assistant .md')?.textContent.trim()"
    spy = threading.Thread(target=record, daemon=True)
    spy.start()
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            *code_send("Работай"), ("wait", f"{running} && {answer} === {json.dumps(initial_text)}"),
            hide(), ("wait", named.format("снят")),
            ("eval", "md", answer),
            show(), ("wait", named.format("снова")),
            ("wait", f"{running} && {answer} === {json.dumps(resumed_text)}"),
            ("eval", "back", "document.querySelector('#code-chat').dataset.running"),
            ("eval", "md2", answer),
            ("eval", "assistants", "document.querySelectorAll('#code-feed .code-msg.assistant').length")])
    finally:
        spy.join(5)
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert seen == [True, False, True], seen
    assert v["md"] == initial_text and v["md2"] == resumed_text and v["back"] == "1" and v["assistants"] == 1, v
    ops = [q["op"] for q in machine.requests]
    assert "watch" in ops[ops.index("turn"):], ops                  # по возвращении — снова live
    assert CODE_CHAT_A in machine.running
    assert not known_refusals(problems(r), 409), problems(r)


def test_code_closed_event_leads_to_the_pin_and_back_to_the_chat(browser, live):
    """Ход идёт (машина не шлёт done), студия на телефоне заперлась: поток кончается событием closed — после
    отпирания студии панель PIN этого компьютера, верный PIN — снова этот чат со снимком хода. Перенаправления к
    PIN и назад записей в историю браузера не добавляют; ход на машине идёт."""
    from fake_bridge import pid
    login = "code-closed"
    live.add_user(login)
    machine = code_machine({CODE_CHAT_A: code_session("Чат A")})
    machine.script = [{"k": "text", "text": "Работаю"}]
    aid, sb = code_online(live, login, machine)
    here = f"code/{aid}/{pid('alpha')}/{CODE_CHAT_A}"
    try:
        r = browser.drive(live.url + "/", [*phone_with_key(login), *code_open(aid),
            *go(here), code_loaded(CODE_CHAT_A), *code_send("Работай"),
            ("wait", "document.querySelector('#code-chat').dataset.running === '1'"
                     " && document.querySelector('.code-msg.assistant .md')?.textContent.trim() === 'Работаю'"),
            ("eval", "len0", "history.length"),
            ("eval", "lock", CODE_LOCK_NOW),         # поток открыт: closed приходит событием, не отказом запроса
            ("wait", LOCK_OPEN), ("wait", PASSKEY_READY), ("click", "#lock-open"), ("wait", f"!{LOCK_OPEN}"),
            ("wait", CODE_PIN_SHOWN),
            ("eval", "pin", "[location.hash, document.querySelector('#code-pin').dataset.id]"),
            ("eval", "old", "!!(window.oldChat = document.querySelector('#code-chat'))"),
            ("type", "#code-pin-input", CODE_PIN), ("click", "#code-pin-open"),
            ("wait", f"location.hash === '#/{here}' && document.querySelector('#code-chat') !== window.oldChat"
                     " && document.querySelector('#code-chat')?.dataset.loaded === '1'"
                     " && document.querySelector('#code-chat').dataset.running === '1'"
                     " && document.querySelector('.code-msg.assistant .md')?.textContent.trim() === 'Работаю'"),
            ("eval", "len1", "history.length")], **PHONE)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["pin"] == [f"#/{here}", str(aid)] and v["len1"] == v["len0"]
    assert [q.get("pin") for q in code_requests(machine, "open")] == [None, CODE_PIN, CODE_PIN]
    assert len(code_requests(machine, "turn")) == 1 and CODE_CHAT_A in machine.running
    # событие, а не запасной путь (поток без конца → live → 409 closed): watch — до хода и после PIN, не третий
    assert len(code_requests(machine, "watch")) == 2
    assert not known_refusals(problems(r), 409, 423), problems(r)


def test_code_closed_at_send_keeps_the_draft(browser, live):
    """Набранное задание не теряется: «Отправить» на запертой студии — отпирание, 409 closed, панель PIN; после
    PIN — снова этот чат, задание в поле. Пока студия заперта, черновика нет ни в одном хранилище; после отпирания
    он — только в sessionStorage вкладки (`studio-agent-drafts`, agents-workspace.md), не в localStorage и не в адресе."""
    from fake_bridge import pid
    login = "code-draft"
    live.add_user(login)
    machine = code_machine({CODE_CHAT_A: code_session("Чат A")})
    history = machine._op_history
    reads = []
    def expire_on_send(req, events):
        reads.append(1)
        if len(reads) == 2:
            machine.open_sessions.clear()  # Блокировка телефона сама по себе PIN компьютера сохраняет.
            raise fake_bridge.Refused('closed', 'компьютер закрыт')
        return history(req, events)
    machine._op_history = expire_on_send
    aid, sb = code_online(live, login, machine)
    here = f"code/{aid}/{pid('alpha')}/{CODE_CHAT_A}"
    try:
        r = browser.drive(live.url + "/", [*phone_with_key(login), *code_open(aid),
            *go(here), code_loaded(CODE_CHAT_A),
            ("wait", "document.querySelector('#code-chat').dataset.running === '0'"),
            ("type", "#code-text", "Черновик задания"),
            ("eval", "lock", CODE_LOCK_NOW),         # потока нет (простой): закрытость увидит «Отправить»
            ("click", "#code-send"),
            ("wait", LOCK_OPEN),
            ("eval", "inputUnderLock", "document.querySelector('#code-text').dispatchEvent(new Event('input', {bubbles: true}))"),
            ("eval", "locked", STORED_DRAFT),
            ("wait", PASSKEY_READY), ("click", "#lock-open"), ("wait", f"!{LOCK_OPEN}"),
            ("wait", CODE_PIN_SHOWN), ("eval", "old", "!!(window.oldChat = document.querySelector('#code-chat'))"),
            ("type", "#code-pin-input", CODE_PIN), ("click", "#code-pin-open"),
            ("wait", f"location.hash === '#/{here}' && document.querySelector('#code-chat') !== window.oldChat"
                     " && document.querySelector('#code-chat')?.dataset.loaded === '1'"),
            ("eval", "field", "document.querySelector('#code-text').value"),
            ("eval", "stored", STORED_DRAFT)], **PHONE)
    finally:
        sb.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["field"] == "", v
    assert v["locked"] == [] and v["stored"] == [], (v["locked"], v["stored"])
    assert not code_requests(machine, "turn") and not machine.running  # Предварительная сверка отказала до отправки хода.
    assert not known_refusals(problems(r), 409, 423), problems(r)


def test_code_offline_at_send_waits_for_the_computer(browser, live):
    """Компьютер пропал до «Отправить»: 409 offline — «Компьютер пропал со связи — жду его» и задание в поле;
    мост вернулся (новый канал закрыл сессии) — компьютер без PIN открывается сам, и снова этот чат с заданием."""
    import bridge
    from fake_bridge import SocketBridge, pid
    login = "code-send-off"
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session("Чат A")})
    aid, sb = code_online(live, login, machine)
    state = {}

    def drop_and_return():
        wait_for(lambda: code_requests(machine, "watch"), 60)
        sb.stop()
        wait_for(lambda: aid not in bridge.LINKS)
        time.sleep(3)
        state["sb"] = SocketBridge(live.url, sb.key, machine).start()

    mover = threading.Thread(target=drop_and_return, daemon=True)
    mover.start()
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *code_chat(aid, CODE_CHAT_A),
            ("wait", "fetch('/api/agents').then((r) => r.json()).then((j) => j.items.every((a) => !a.online))"),
            *code_send("Задание без связи"),
            ("wait", f"document.querySelector('#code-status')?.textContent === '{CODE_WAITING}'"),
            ("eval", "field", "document.querySelector('#code-text').value"),
            ("eval", "mine", "document.querySelectorAll('#code-feed .code-msg.user').length"),
            ("wait", f"location.hash === '#/code/{aid}/{pid('alpha')}/{CODE_CHAT_A}'"
                     " && document.querySelector('#code-chat')?.dataset.loaded === '1'"
                     f" && document.querySelector('#code-status')?.textContent !== '{CODE_WAITING}'"),
            ("eval", "back", "document.querySelector('#code-text').value")], width=320, mobile=True)
        mover.join(10)
    finally:
        sb.stop()
        if "sb" in state:
            state["sb"].stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["field"] == "Задание без связи" and v["mine"] == 0 and v["back"] == "Задание без связи"
    assert code_requests(machine, "turn") == []
    assert [q.get("pin") for q in code_requests(machine, "open")] == [None, None]
    assert not known_refusals(problems(r), 409), problems(r)
