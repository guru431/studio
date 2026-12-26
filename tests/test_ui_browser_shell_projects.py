from test_ui_browser import (
    ANSWERED, API, BADGE, BR, CHAT_ID, CLICKS, CODE_REPLY, EXA_KEY_SET, FEED_READY, GATEWAY_URL,
    HEAD_UNDER_AVATAR, HOSTILE, LAST_ANSWER, LONG_CODE, MARK, MARKDOWN, MENU_INSIDE, MENU_ITEMS,
    MENU_OPEN, MENU_THEME, NO_OVERFLOW, PASSPORT_STAMP, PNG_REAL, READY, REFUSE_PUT, SAVED, SEEN, SSE,
    STORAGE_TEXTS, THINK_TOGGLE, TOKEN_TRACES, WEB_TOGGLE, abandoned_answer, add_cloud, add_gateway,
    asyncio, attach, base64, browser, go, history_of, is_open, json, known_refusals, live, live_sql,
    make_history, math, open_new_chat, os, problems, pytest, pytestmark, re, release, set_value,
    settled, signin, socket, spent, theme_option, time,
)


def test_problems_skip_environment_faults():
    buffer = "network: Failed to load resource: net::ERR_NO_BUFFER_SPACE (http://127.0.0.1/static/icons/icon.svg)"
    real = "network: Failed to load resource: the server responded with a status of 404 (/static/x.js)"
    assert problems({"log": [buffer, real]}) == [real]
    assert problems({}) == []


@pytest.mark.parametrize("width", [390, 1280])
def test_login_shell_and_theme(browser, live, width):
    r = browser.drive(live.url + "/", [*signin(), ("wait", "document.querySelector('#rail')"), ("wait", READY),
        ("eval", "tabsAtBottom", "getComputedStyle(document.querySelector('#rail')).position === 'fixed'"),
        ("eval", "overflow", "document.documentElement.scrollWidth > innerWidth"),
        ("eval", "sw", "navigator.serviceWorker.getRegistration().then(r => !!r)"),
        ("eval", "hash", "location.hash"),
        ("eval", "current", "document.querySelector('#rail a[aria-current=page]').dataset.section"),
        ("eval", "theme", "document.documentElement.dataset.theme")],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    assert not r["values"]["overflow"] and r["values"]["sw"]
    assert r["values"]["tabsAtBottom"] == (width == 390)
    assert r["values"]["hash"] == "#/chat" and r["values"]["current"] == "chat"
    assert r["values"]["theme"] == "dark"
    assert not problems(r), problems(r)


@pytest.mark.parametrize("theme,bg", [("dark", "rgb(27, 27, 27)"), ("light", "rgb(251, 250, 247)")])
def test_theme_from_profile_is_applied(browser, live, theme, bg):
    login = f"theme-{theme}"
    live.add_user(login, theme=theme)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "attr", "document.documentElement.dataset.theme"),
        ("eval", "bg", "getComputedStyle(document.body).backgroundColor"),
        ("eval", "stored", "localStorage.getItem('studio-theme')")])
    assert not r.get("failed"), r
    assert r["values"] == {"attr": theme, "bg": bg, "stored": theme}
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_theme_segment_in_the_profile_menu(browser, live, width):
    """Тема — сегмент «Авто · Светлая · Тёмная» сразу под именем (в шапке кнопки нет): выбор меняет тему, пишет её
    в учётку и оставляет меню открытым; после перезагрузки тема та же; «Авто» возвращает тему устройства."""
    login = f"toggle{width}"
    live.add_user(login, theme="auto")
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "shownClosed", "document.querySelector('#menu-theme').getBoundingClientRect().width > 0"),
        ("click", "#avatar"), ("wait", MENU_OPEN),
        ("eval", "place", "(() => { const t = document.querySelector('#menu-theme');"
                          " return [t.parentElement.id, t.previousElementSibling.className, t.tagName,"
                          " [...t.querySelectorAll('label')].map(l => l.textContent.trim()),"
                          " t.querySelector('legend').textContent]; })()"),
        ("eval", "before", MENU_THEME),
        ("click", theme_option("dark")), ("wait", "document.documentElement.dataset.theme === 'dark'"),
        ("eval", "stillOpen", MENU_OPEN), ("eval", "after", MENU_THEME),
        ("idle",), ("eval", "saved", "fetch('/api/me').then(r => r.json()).then(m => m.theme)"),
        ("eval", "status", "document.querySelector('#theme-save-status').textContent"),
        ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
        ("eval", "kept", "document.documentElement.dataset.theme"),
        ("click", "#avatar"), ("wait", MENU_OPEN), ("eval", "keptChecked", MENU_THEME),
        ("click", theme_option("light")), ("wait", "document.documentElement.dataset.theme === 'light'"),
        ("eval", "inside", MENU_INSIDE),
        ("click", theme_option("auto")), ("wait", "!document.documentElement.hasAttribute('data-theme')"),
        ("idle",), ("eval", "savedAuto", "fetch('/api/me').then(r => r.json()).then(m => m.theme)"),
        ("eval", "cachedAuto", "localStorage.getItem('studio-theme')")],
        width=width, mobile=width < 760)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["shownClosed"] is False
    assert v["place"] == ["menu", "menu-sep", "FIELDSET", ["Авто", "Светлая", "Тёмная"], "Тема · вся учётка"]
    assert v["before"] == "auto" and v["after"] == "dark" and v["stillOpen"] is True
    assert v["saved"] == v["kept"] == v["keptChecked"] == "dark" and v["status"] == "Оформление сохранено для учётки."
    assert v["inside"] and v["savedAuto"] == v["cachedAuto"] == "auto"
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_avatar_menu_works_from_the_keyboard(browser, live, width):
    """Панель аватара без role="menu": aria-expanded у аватара; Tab с аватара ведёт в настройки, стрелка меняет тему,
    Escape закрывает и возвращает фокус аватару; Tab за последний пункт закрывает панель."""
    login = f"keys{width}"
    live.add_user(login, theme="light")
    active = "document.activeElement.id"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("click", "#avatar"), ("wait", MENU_OPEN),
        ("eval", "expanded", "document.querySelector('#avatar').getAttribute('aria-expanded')"),
        ("eval", "roles", "[...document.querySelectorAll('#menu [role]')].map(e => e.getAttribute('role'))"),
        ("press", "Tab"), ("eval", "first", "document.activeElement.getAttribute('href')"),
        ("eval", "theme", "document.querySelector('#menu-theme-light').focus()"),
        ("press", "ArrowRight"), ("wait", "document.documentElement.dataset.theme === 'dark'"),
        ("eval", "moved", active), ("idle",),
        ("press", "Escape"), ("wait", "document.querySelector('#menu').hidden"),
        ("eval", "back", active),
        ("eval", "collapsed", "document.querySelector('#avatar').getAttribute('aria-expanded')"),
        ("click", "#avatar"), ("wait", MENU_OPEN),
        ("eval", "last", "[...document.querySelectorAll('#menu a, #menu button:enabled, #menu summary, #menu input:checked')].filter(e => e.getClientRects().length).at(-1).focus()"), ("press", "Tab"),
        ("wait", "document.querySelector('#menu').hidden"),
        ("eval", "tabbedOut", "document.querySelector('#avatar').getAttribute('aria-expanded')")],
        width=width, mobile=width < 760)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["expanded"] == "true" and v["collapsed"] == v["tabbedOut"] == "false"
    # group — шрифт и масштаб устройства (appearance.deviceSizeControls), но не menu/menuitem
    assert v["roles"] == ["status", "group"], v["roles"]
    assert v["first"] == "#/settings" and v["moved"] == "menu-theme-dark" and v["back"] == "avatar"
    assert not problems(r), problems(r)


def test_wrong_password_shows_words(browser, live):
    r = browser.drive(live.url + "/login", [*signin(password="wrong-password"),
        ("wait", "document.querySelector('.error') && document.querySelector('.error').textContent.length > 0"),
        ("eval", "error", "document.querySelector('.error').textContent"),
        ("eval", "visible", "document.querySelector('.error').getBoundingClientRect().height > 0"),
        ("eval", "path", "location.pathname")], width=390, mobile=True)
    assert not r.get("failed"), r
    assert r["values"]["error"] == "Неверный логин или пароль" and r["values"]["visible"]
    assert r["values"]["path"] == "/login"


@pytest.mark.parametrize("width", [390, 1280])
def test_photo_without_gateway_shows_the_hint(browser, live, width):
    """Раздел без модели открывается с лентой; подсказка со ссылкой на настройки — на месте поля промпта."""
    login = f"nogw{width}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "go", "location.hash = '#/photo'"),
        ("wait", "document.querySelector('#view .hint-bar') && document.querySelector('#photo-feed')?.dataset.feed === 'end'"),
        ("eval", "text", "document.querySelector('#view .hint-bar').textContent"),
        ("eval", "link", "document.querySelector('#view .hint-bar a').getAttribute('href')"),
        ("eval", "form", "!!document.querySelector('#photo-composer')"),
        ("eval", "empty", "document.querySelector('#photo-feed .feed-empty').textContent"),
        ("eval", "current", "document.querySelector('#rail a[aria-current=page]').dataset.section"),
        ("eval", "overflow", f"!({NO_OVERFLOW})"),
        ("click", "#view .hint-bar a"),
        ("wait", "location.hash === '#/settings/photo' && document.querySelector('.section-panel[data-section=photo]')")],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    assert "Чтобы генерировать фото, выберите модель в настройках раздела «Фото»" in v["text"]
    assert v["link"] == "#/settings/photo" and v["current"] == "generation"
    assert v["form"] is False and v["empty"] == "Здесь появятся ваши картинки." and not v["overflow"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_avatar_menu_and_logout(browser, live, width):
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY),
        ("click", "#avatar"), ("wait", MENU_OPEN),
        ("eval", "items", MENU_ITEMS),
        ("eval", "inside", MENU_INSIDE),
        ("press", "Escape"), ("wait", "document.querySelector('#menu').hidden"),
        ("click", "#avatar"), ("click", "#menu-logout"),
        ("wait", "location.pathname === '/login' && document.querySelector('#login')")],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    assert r["values"]["items"] == ["Настройки", "Справка", "Администрирование", "Всё оформление", "Выйти"]
    assert r["values"]["inside"]
    assert not problems(r), problems(r)


def test_markdown_is_sanitized_highlighted_and_sse_reads_a_cloud_stream(browser, live):
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY),
        ("eval", "md", MARKDOWN),
        ("eval", "hostile", HOSTILE),
        ("eval", "br", BR),
        ("eval", "sse", f"{SSE}({live.cloud.base_url!r}, {live.cloud.TOKEN!r})")])
    assert not r.get("failed"), r
    hostile = r["values"]["hostile"]
    assert hostile["active"] == [] and hostile["classes"] == [], hostile
    assert hostile["pwned"] == 0
    assert "<style>body{display:none}</style>" in hostile["text"]          # видно словами
    assert '<form action="/login" method="post">' in hostile["text"]
    assert "☑ сделано" in hostile["text"] and "☐ нет" in hostile["text"]
    assert hostile["highlighted"] and hostile["copy"] == ["Копировать"]
    br = r["values"]["br"]
    assert br["brs"] == [1, 2, 0, 0] and br["active"] == [] and br["pwned"] == 0, br
    assert br["text"][:2] == ["раздва", "тричетырепять"], br
    assert br["text"][2] == '<br onclick="window.pwned=4">x', br
    assert br["text"][3] == "<b>жирно</b><script>window.pwned=5</script>", br
    md = r["values"]["md"]
    assert md == {"h1": "Заголовок", "target": "_blank", "rel": "noopener noreferrer", "script": 0, "onerror": False,
                  "pwned": 0, "highlighted": True, "copy": "Копировать"}
    assert r["values"]["sse"]["out"] == ["Облако ", "на связи.", "", "[DONE]"]
    assert r["values"]["sse"]["parsed"] == [{"event": "delta", "data": {"a": 1}}, {"event": "message", "data": "tail"}]
    # запрос шлёт сам тест (fetch мимо chat.js) — даты первым системным сообщением в нём нет
    assert live.cloud.chat_requests[-1]["messages"] == [{"role": "user", "content": "привет"}]


def test_non_admin_menu_has_no_panel_and_admin_route_falls_back(browser, live):
    live.add_user("plain")
    r = browser.drive(live.url + "/", [*signin("plain"), ("wait", READY),
        ("click", "#avatar"), ("wait", MENU_OPEN),
        ("eval", "items", MENU_ITEMS),
        ("eval", "go", "location.hash = '#/admin'"), ("wait", "location.hash === '#/chat'")])
    assert not r.get("failed"), r
    assert r["values"]["items"] == ["Настройки", "Справка", "Всё оформление", "Выйти"]


def test_api_passes_the_deadline_through(browser, live):
    """Срок (AbortSignal.timeout отклоняет fetch TimeoutError) и обрыв — как есть, а не «Нет связи с сервером»."""
    call = ("(async () => {{ try {{ await {api}.api('GET', '/api/me', undefined, {{ signal: AbortSignal.abort({why}) }});"
            " return 'ok'; }} catch (e) {{ return [e.name, e.code || null]; }} }})()")
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY),
        ("eval", "timeout", call.format(api=API, why="new DOMException('срок', 'TimeoutError')")),
        ("eval", "abort", call.format(api=API, why=""))])
    assert not r.get("failed"), r
    assert r["values"]["timeout"] == ["TimeoutError", 23]          # DOMException.TIMEOUT_ERR, не ApiError 'network'
    assert r["values"]["abort"] == ["AbortError", 20]


def test_settings_add_a_cloud_address_to_chat(browser, live):
    live.add_user("cloudy")
    dialog, panel = "#link-dialog", ".section-panel[data-section=chat]"
    r = browser.drive(live.url + "/", [*signin("cloudy"), ("wait", READY), *go("settings/chat"),
        ("wait", "document.querySelector('#link-add')"),
        ("click", "#link-add"), ("wait", is_open(dialog)),
        ("eval", "kinds", f"[...document.querySelectorAll('{dialog} [name=kind] option')].map(o => o.textContent)"),
        ("eval", "placeholder", f"document.querySelector('{dialog} [name=base_url]').placeholder"),
        ("type", f"{dialog} [name=name]", "Облако"),
        ("type", f"{dialog} [name=base_url]", live.cloud.base_url),
        ("type", f"{dialog} [name=token]", live.cloud.TOKEN),
        ("click", "#link-save"),
        ("wait", f"!{is_open(dialog)} && document.querySelector('{panel} .link')"),
        ("eval", "link", f"(() => {{ const c = document.querySelector('{panel} .link');"
                         " return [c.querySelector('.link-name').textContent, c.querySelector('.link-url').textContent,"
                         " c.querySelector('.link-hint .tag').textContent]; })()"),
        ("eval", "chatBefore", f"(async () => {API}.me.capabilities.chat)()"),
        # модели прямого подключения браузер берёт у сервиса сам; отмеченная — сразу по умолчанию
        ("click", f"{panel} .link-refresh"),
        ("wait", f"document.querySelector('{panel} input.model-check[value=cloud-chat]')"),
        ("click", f"{panel} input.model-check[value=cloud-chat]"),
        ("wait", f"document.querySelector('{panel} input.model-default[value=cloud-chat]')?.checked"),
        ("eval", "default", f"(async () => {{ const me = await {API}.loadMe();"
                            " return [me.default_connection_id !== null, me.default_model, me.capabilities.chat]; })()"),
        ("eval", "overflow", f"!({NO_OVERFLOW})"),
        # новый адрес без нового токена — отказ словами под токеном
        ("click", f"{panel} .link-menu"), ("click", f"{panel} .link-edit"), ("wait", is_open("#conn-dialog")),
        ("eval", "tokenEmpty", "document.querySelector('#conn-dialog [name=token]').value === ''"
                               " && document.querySelector('#conn-dialog [name=token]').type === 'password'"),
        set_value("#conn-dialog [name=base_url]", live.cloud.url + "/v2"),
        ("click", "#conn-save"),
        ("wait", "document.querySelector('#conn-dialog .error[data-for=token]').textContent.length > 0"),
        ("eval", "tokenError", "document.querySelector('#conn-dialog .error[data-for=token]').textContent"),
        ("press", "Escape"), ("wait", f"!{is_open('#conn-dialog')}")],
        width=390, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["kinds"] == ["OpenAI-совместимый", "Шлюз с API слотов", "Шлюз с API сканов и речи",
                          "Cleaner (своя учётка Cleaner)"]
    assert "/v1" in v["placeholder"]
    assert v["link"] == ["Облако", live.cloud.base_url, "из браузера"] and v["chatBefore"] is False
    assert v["default"] == [True, "cloud-chat", True] and not v["overflow"]
    assert v["tokenEmpty"] and v["tokenError"] == "Новый адрес — введите токен заново"
    assert not known_refusals(problems(r), 422), problems(r)


def test_settings_offers_only_connections_the_section_accepts(browser, live):
    """«+ Адрес для раздела» не предлагает подключение, которое раздел не примет по виду (OpenAI-совместимое в «Видео»)."""
    live.add_user("accepts")
    options = "[...document.querySelectorAll('#link-dialog [name=existing] option')].map(o => o.value)"
    r = browser.drive(live.url + "/", [*signin("accepts"), ("wait", READY), add_cloud(live.cloud),
        *go("settings/video"), ("wait", "document.querySelector('#link-add')"),
        ("click", "#link-add"), ("wait", is_open("#link-dialog")), ("eval", "video", options),
        ("press", "Escape"), ("wait", f"!{is_open('#link-dialog')}"),
        *go("settings/speech"), ("wait", "document.querySelector('.section-panel[data-section=speech] #link-add')"),
        ("click", "#link-add"), ("wait", is_open("#link-dialog")), ("eval", "speech", options)])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["video"] == ["new"] and v["speech"] == [str(v["cloud"]), "new"], v


def test_settings_adds_the_first_gateway_to_every_section(browser, live):
    live.add_user("everywhere")
    every = "document.querySelector('#link-dialog [name=everywhere]')"
    r = browser.drive(live.url + "/", [*signin("everywhere"), ("wait", READY), *go("settings/photo"),
        ("wait", "document.querySelector('#link-add')"),
        ("click", "#link-add"), ("wait", is_open("#link-dialog")),
        ("eval", "openaiHidden", f"{every}.closest('label').hidden"),
        set_value("#link-dialog [name=kind]", "srvllm"),
        ("eval", "first", f"!{every}.closest('label').hidden && {every}.checked"),
        ("type", "#link-dialog [name=name]", "Шлюз"),
        ("type", "#link-dialog [name=base_url]", GATEWAY_URL),
        ("type", "#link-dialog [name=token]", live.gw.TOKEN),
        ("click", "#link-save"), ("wait", f"!{is_open('#link-dialog')}"),
        ("eval", "sections", f"(async () => (await {API}.api('GET', '/api/connections')).items.map(c => c.sections))()"),
        # второе подключение — галочка снята: у учётки уже есть шлюз
        ("click", "#link-add"), ("wait", is_open("#link-dialog")),
        set_value("#link-dialog [name=kind]", "s06"),
        ("eval", "second", f"!{every}.closest('label').hidden && !{every}.checked"),
        ("press", "Escape"), ("wait", f"!{is_open('#link-dialog')}")],
        width=390, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["openaiHidden"] and v["first"] and v["second"]
    assert v["sections"] == [["chat", "photo", "video", "speech", "transcribe", "ocr", "translate", "dictation"]]
    assert not problems(r), problems(r)


def test_settings_lists_gateway_models_and_changes_the_password(browser, live):
    live.add_user("pwuser")
    with socket.socket() as s:                 # порт, который никто не слушает
        s.bind(("127.0.0.1", 0))
        deaf = f"http://127.0.0.1:{s.getsockname()[1]}/v1"
    panel = ".section-panel[data-section=chat]"
    r = browser.drive(live.url + "/", [*signin("pwuser"), ("wait", READY),
        ("eval", "added", f"""(async () => {{ const m = {API};
          await m.api('POST', '/api/connections', {{ name: 'Шлюз', kind: 'srvllm', base_url: {GATEWAY_URL!r},
            token: {live.gw.TOKEN!r}, sections: ['chat', 'photo'] }});
          await m.api('POST', '/api/connections', {{ name: 'Глухой', kind: 'openai',
            base_url: {deaf!r}, token: 'deaf-key-123', sections: ['chat'] }});
          await m.loadMe(); return true; }})()"""),
        *go("settings/chat"), ("wait", f"document.querySelectorAll('{panel} .link').length === 2"),
        ("eval", "tag", f"document.querySelector('{panel} .link .link-hint .tag').textContent"),
        ("click", f"{panel} .link:first-child .link-refresh"),
        ("wait", f"document.querySelector('{panel} .link:first-child input.model-check[value=gemma4-abl]')"),
        ("eval", "models", f"[...document.querySelectorAll('{panel} .link:first-child input.model-check')]"
                           ".map(c => c.value + ':' + c.checked)"),
        # прямой сервис, до которого браузер не достучался (fetch бросает TypeError, как при CORS)
        ("click", f"{panel} .link:last-child .link-refresh"),
        ("wait", "document.querySelector('.section-status').textContent.includes('CORS')"),
        ("eval", "cors", "document.querySelector('.section-status').textContent"),
        *go("settings/security"), ("wait", "document.querySelector('#pw-current')"),
        ("type", "#pw-current", "wrong-password"), ("type", "#pw-new", "new-password-1"),
        ("type", "#pw-repeat", "new-password-2"), ("click", "#password-save"),
        ("wait", "document.querySelector('#password-status').textContent.length > 0"),
        ("eval", "mismatch", "document.querySelector('#password-status').textContent"),
        set_value("#pw-repeat", "new-password-1"), ("click", "#password-save"),
        ("wait", "document.querySelector('#password-status').textContent === 'Текущий пароль неверен'"),
        set_value("#pw-current", "password-123"), ("click", "#password-save"),
        ("wait", "document.querySelector('#password-status').textContent.startsWith('Пароль сменён')"),
        ("eval", "cleared", "document.querySelector('#pw-current').value + document.querySelector('#pw-new').value")],
        width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["tag"] == "через сервер"
    assert v["models"] == ["gemma4-abl:false", "local-gemma-abl:false"]
    assert v["cors"] == "Сервис не разрешает запросы из браузера (CORS) — подключите его через сервер"
    assert v["mismatch"] == "Пароли не совпадают" and v["cleared"] == ""
    refused = [e for e in known_refusals(problems(r), 403) if "ERR_CONNECTION_REFUSED" not in e]
    assert not refused, problems(r)


def test_settings_exa_key_is_saved_and_never_shown(browser, live):
    """«Ввод и интернет» → «Интернет»: ключ Exa сохраняется, поле после этого пустое, показан только признак «Ключ
    задан» (и после перезагрузки); ключа нет ни в DOM, ни в хранилищах; «Убрать» — «Ключа нет»."""
    live.add_user("exauser")
    secret = "exa-secret-key-0123456789"
    status = "document.querySelector('#exa-status').textContent"
    r = browser.drive(live.url + "/", [*signin("exauser"), ("wait", READY),
        *go("settings/input"), ("wait", f"document.querySelector('#exa-key') && {status}"),
        ("eval", "empty", f"[{status}, document.querySelector('#exa-remove').disabled,"
                          " document.querySelector('#exa-key').type, document.querySelector('#exa-key').autocomplete,"
                          " [...document.querySelectorAll('.exa-block a')].map(a => [a.href, a.target, a.rel])]"),
        ("type", "#exa-key", secret), ("click", "#exa-save"),
        ("wait", f"{status} === 'Ключ задан'"),
        ("eval", "field", "document.querySelector('#exa-key').value"),
        ("eval", "traces", f"({TOKEN_TRACES})([{secret!r}])"),
        ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
        ("wait", f"document.querySelector('#exa-status')?.textContent === 'Ключ задан'"),
        ("eval", "me", f"(async () => (await {API}.api('GET', '/api/me')).exa_key)()"),
        ("click", "#exa-remove"), ("wait", f"{status} === 'Ключа нет'"),
        ("eval", "gone", f"(async () => (await {API}.api('GET', '/api/me')).exa_key)()")], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["empty"] == ["Ключа нет", True, "password", "off",
                          [["https://dashboard.exa.ai/api-keys", "_blank", "noopener noreferrer"]]]
    assert v["field"] == "" and v["traces"] == [] and v["me"] is True and v["gone"] is False
    assert not problems(r), problems(r)


def test_settings_check_shows_the_gateway_passport(browser, live):
    """Критерий 1 спеки проверки: «Проверить» у srvllm — паспорт под карточкой; ничего не потрачено."""
    live.add_user("checker")
    photo, chat, speech = (f".section-panel[data-section={s}]" for s in ("photo", "chat", "speech"))
    before = spent(live.gw)
    summary = "document.querySelector('{} .passport-summary')?.textContent || ''"
    r = browser.drive(live.url + "/", [*signin("checker"), ("wait", READY), add_gateway(),
        *go("settings/photo"), ("wait", f"document.querySelector('{photo} .link-check')"),
        ("eval", "unchecked", f"!document.querySelector('{photo} .passport')"),
        ("click", f"{photo} .link-check"),
        ("wait", f"document.querySelector('{photo} .passport')?.open && ({summary.format(photo)}).startsWith('Проверено')"),
        ("eval", "photo", summary.format(photo)),
        ("eval", "lines", f"[...document.querySelectorAll('{photo} .passport-lines li')].map(li => li.textContent)"),
        ("eval", "overflow", f"!({NO_OVERFLOW})"),
        *go("settings/chat"), ("wait", f"document.querySelector('{chat} .passport')"),
        ("eval", "chat", summary.format(chat)),
        ("eval", "probes", f"document.querySelectorAll('{chat} .model-probe').length"),
        *go("settings/speech"), ("wait", f"document.querySelector('{speech} .passport')"),
        ("eval", "speech", summary.format(speech))],
        width=390, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["unchecked"] and not v["overflow"]
    assert re.fullmatch(PASSPORT_STAMP + " · адрес отвечает · ключ принят", v["photo"]), v["photo"]
    lines = v["lines"]
    assert re.fullmatch(r"Адрес — отвечает, \d+ мс", lines[0]) and lines[1:4] == [
        "Ключ — принят", "Модели — 3", "Профиль — шлюз srvllm"]
    assert "SNOFS Krea 2: генерация, правка, кисть, seed, сила — встроенный перечень srvllm" in lines
    assert "FLUX: генерация, правка, кисть, seed — встроенный перечень srvllm" in lines
    assert any("«Описать»" in line and "«EN»" in line and "встроенный перечень srvllm" in line for line in lines), lines
    assert re.fullmatch(PASSPORT_STAMP + " · адрес отвечает · ключ принят", v["chat"]), v["chat"]
    assert v["probes"] == 0                                  # у srvllm пробного ответа нет
    assert re.fullmatch(PASSPORT_STAMP + " · не проверяется: проба занимала бы карту", v["speech"]), v["speech"]
    assert spent(live.gw) == before
    assert not problems(r), problems(r)


def test_settings_check_of_a_cloud_runs_in_the_browser(browser, live):
    """Прямое подключение проверяет браузер; «Пробный ответ» — с предупреждением; закрытый порт — слова про CORS."""
    live.add_user("cloudcheck")
    with socket.socket() as s:                 # порт, который никто не слушает
        s.bind(("127.0.0.1", 0))
        deaf = f"http://127.0.0.1:{s.getsockname()[1]}/v1"
    panel = ".section-panel[data-section=chat]"
    cloud, dead = f"{panel} .link:first-child", f"{panel} .link:last-child"
    summary = "document.querySelector('{} .passport-summary')?.textContent || ''"
    asked = len(live.cloud.chat_requests)
    r = browser.drive(live.url + "/", [*signin("cloudcheck"), ("wait", READY),
        ("eval", "added", f"""(async () => {{ const m = {API};
          const c = await m.api('POST', '/api/connections', {{ name: 'Облако', kind: 'openai',
            base_url: {live.cloud.base_url!r}, token: {live.cloud.TOKEN!r}, sections: ['chat'] }});
          await m.api('PUT', `/api/sections/chat/links/${{c.id}}`, {{ models: ['cloud-chat'] }});
          await m.api('POST', '/api/connections', {{ name: 'Глухой', kind: 'openai', base_url: {deaf!r},
            token: 'deaf-key-123', sections: ['chat'] }});
          await m.loadMe(); return true; }})()"""),
        *go("settings/chat"), ("wait", f"document.querySelectorAll('{panel} .link').length === 2"),
        ("click", f"{cloud} .link-check"),
        ("wait", f"({summary.format(cloud)}).startsWith('Проверено')"),
        ("eval", "cloud", summary.format(cloud)),
        ("eval", "lines", f"[...document.querySelectorAll('{cloud} .passport-lines li')].map(li => li.textContent)"),
        ("click", f"{cloud} .model-probe"), ("wait", is_open("#probe-dialog")),
        ("eval", "warning", "document.querySelector('#probe-dialog').textContent"),
        ("click", "#probe-send"),
        ("wait", f"!{is_open('#probe-dialog')} && document.querySelector('{cloud} .passport-probe')"),
        ("eval", "probe", f"document.querySelector('{cloud} .passport-probe').textContent"),
        ("eval", "probeCaps", f"[...document.querySelectorAll('{cloud} .passport-model')].map(li => li.textContent)"),
        ("click", f"{dead} .link-check"),
        ("wait", f"({summary.format(dead)}).includes('CORS')"),
        ("eval", "dead", summary.format(dead)),
        ("eval", "overflow", f"!({NO_OVERFLOW})")],
        width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert re.fullmatch(PASSPORT_STAMP + " · адрес отвечает · ключ принят · по словам браузера", v["cloud"]), v["cloud"]
    assert "Модели — 1" in v["lines"] and any(l.startswith("Профиль — OpenAI-совместимый: нет кисти") for l in v["lines"])
    assert "Отправит одно короткое сообщение; у платного сервиса это расход." in v["warning"]
    assert re.fullmatch(r"cloud-chat: пробный ответ — ответила за \d+ мс \(\d\d\.\d\d \d\d:\d\d, по словам браузера\)",
                        v["probe"]), v["probe"]
    assert v["probeCaps"] == ["cloud-chat: отвечает — пробный ответ, по словам браузера"]
    body, = live.cloud.chat_requests[asked:]
    assert body == {"model": "cloud-chat", "messages": [{"role": "user", "content": "Ответь одним словом: ok"}],
                    "max_tokens": 16, "stream": False}
    assert v["dead"].endswith("адрес: нет ответа: сервис недоступен или не разрешает запросы из браузера (CORS)"
                              " · по словам браузера"), v["dead"]
    assert not v["overflow"]
    refused = [e for e in known_refusals(problems(r), 401) if "ERR_CONNECTION_REFUSED" not in e]
    assert not refused, problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_settings_photo_unchecks_flux_and_the_chip_keeps_snofs(browser, live, width):
    """Критерий успеха 1 спеки: «Обновить модели» → снять FLUX — в чипе «модель» раздела его нет, SNOFS Krea 2 первым
    (каталог фото — `sections.CATALOG`)."""
    login = f"sect{width}"
    live.add_user(login)
    panel = ".section-panel[data-section=photo]"
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(),
        *go("settings/photo"), ("wait", f"document.querySelector('{panel} .link')"),
        ("click", f"{panel} .link-refresh"),
        ("wait", f"document.querySelectorAll('{panel} input.model-check').length === 4"
                 " && document.querySelector('.section-status').textContent.startsWith('Найдено')"),
        ("eval", "checked", f"[...document.querySelectorAll('{panel} input.model-check')].map(c => [c.value, c.checked])"),
        ("click", f"{panel} input.model-check[value=flux]"),
        ("wait", f"!document.querySelector('{panel} input.model-check[value=flux]').checked"
                 f" && document.querySelector('{panel} input.model-check[value=flux]')"), ("idle",),
        ("eval", "saved", f"(async () => (await {API}.api('GET', '/api/sections')).sections[1].links[0].models)()"),
        ("eval", "overflow", f"!({NO_OVERFLOW})"),
        # в чипе «модель» раздела «Фото» — каталог без FLUX
        *go("photo"), ("wait", FEED_READY), ("click", "#section-mcp-tool-pick"),
        ("eval", "options", "[...document.querySelectorAll('#section-mcp-tool-menu .menu-option')].map(o => o.textContent)")],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    assert sorted(r["values"]["checked"]) == [[key, True] for key in ("fineview", "flux", "jib-moss", "snofs")]
    assert sorted(r["values"]["saved"]) == ["fineview", "jib-moss", "snofs"] and not r["values"]["overflow"]
    assert r["values"]["options"] == ["FineView QW21", "Jib Mix Moss V2", "SNOFS Krea 2"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_settings_menu_and_old_profile_route(browser, live, width):
    login = f"menuer{width}"
    live.add_user(login)
    dictation = '.section-panel[data-section=dictation]'
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(),
        ("click", "#avatar"), ("eval", "item", "document.querySelector('#menu a[href=\"#/settings\"]').textContent"),
        ("press", "Escape"),
        ("eval", "go", "location.hash = '#/profile'"), ("wait", "location.hash.startsWith('#/settings')"),
        ("wait", "document.querySelector('.settings-nav a')"),
        ("eval", "studioVersion", "document.querySelector('#studio-version')?.textContent"),
        ("eval", "nav", "[...document.querySelectorAll('.settings-nav a')].map(a => [a.dataset.section, a.textContent])"),
        ("eval", "groups", "[...document.querySelectorAll('.settings-nav .settings-group')].map(h => h.textContent)"),
        *go("settings/transcribe"), ("wait", "document.querySelector('.section-panel[data-section=transcribe] h2')"),
        ("eval", "records", "document.querySelector('.section-panel h2').textContent"),
        *go("settings/ocr"), ("wait", "document.querySelector('.section-panel[data-section=ocr] h2')"),
        ("eval", "scans", "document.querySelector('.section-panel h2').textContent"),
        *go("settings/code"), ("wait", "document.querySelector('#code-defaults-save') && document.querySelector('#agents li')"),
        ("eval", "code", "!!document.querySelector('[data-section=code] #code-defaults-save') && "
                          "!!document.querySelector('.section-panel[data-section=code] #agents') && !document.querySelector('[data-section=dictation]')"),
        ("eval", "codeFits", NO_OVERFLOW),
        *go("settings/other"), ("wait", "location.hash === '#/settings/security' && document.querySelector('#pw-current')"),
        ("eval", "security", "[...document.querySelectorAll('.section-panel[data-section=security] h2')].map(h => h.textContent)"),
        ("eval", "securityCurrent", "document.querySelector('.settings-nav [aria-current=page]')?.dataset.section"),
        *go("settings/input"), ("wait", f"document.querySelector('{dictation} input.model-default[value=gigaam]')"),
        ("eval", "input", "!document.querySelector('#code-defaults-save, #agents, #pw-current') && !!document.querySelector('#exa-key')"),
        set_value("#exa-key", "unsaved-key"),
        ("eval", "mark", f"document.querySelector('{dictation}').dataset.before = '1'"),
        ("click", f"{dictation} input.model-default[value=whisperx]"),
        ("wait", f"document.querySelector('{dictation}').dataset.before !== '1' && "
                 f"document.querySelector('{dictation} input.model-default[value=whisperx]').checked"),
        ("eval", "draft", "document.querySelector('#exa-key').value"),
        ("eval", "inputFits", NO_OVERFLOW),
        *go("settings/dictation"), ("wait", "location.hash === '#/settings/input' && "
                                            "document.querySelector('.settings-nav [data-section=input][aria-current=page]')"),
        ("eval", "reload", "location.reload()"), ("wait", READY),
        ("wait", f"document.querySelector('{dictation} input.model-default[value=whisperx]')?.checked"),
        ("eval", "saved", f"document.querySelector('{dictation} input.model-default:checked').value"),
        *go("settings/appearance"), ("wait", "document.querySelector('#appearance-theme-auto')"),
        ("eval", "appearance", "[...document.querySelectorAll('.section-panel[data-section=appearance] h2')].map(h => h.textContent)"),
        ("eval", "scopes", "[...document.querySelectorAll('.section-panel[data-section=appearance] .scope-note')].map(p => p.textContent)"),
        ("eval", "appearanceFits", NO_OVERFLOW),
        *go("settings/notifications"), ("wait", "document.querySelector('.section-panel[data-section=notifications] h2')"),
        ("eval", "notifications", "[...document.querySelectorAll('.section-panel[data-section=notifications] > section > h2')].map(h => h.textContent)"),
        *go("settings/data"), ("wait", "document.querySelector('#history-wipe') && document.querySelector('#export-open')"),
        ("eval", "data", "[...document.querySelectorAll('.section-panel[data-section=data] > section > h2')].map(h => h.textContent)"),
        *go("settings/cleaner"), ("wait", "document.querySelector('.section-panel[data-section=cleaner] h2')"),
        ("eval", "cleaner", "[...document.querySelectorAll('.section-panel[data-section=cleaner] h2')].map(h => h.textContent)")],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    assert r["values"]["item"] == "Настройки"
    v = r["values"]
    assert v["groups"] == ["Разделы", "Учётка"]
    assert v["studioVersion"] == f"Studio {release.VERSION}"
    assert v["nav"] == [["chat", "Проекты"], ["generation", "Генерация"], ["recognition", "Распознавание"],
                        ["translate", "Перевод"], ["cleaner", "Очистка данных · Cleaner"], ["code", "Агенты"],
                        ["appearance", "Оформление"], ["skills", "Навыки"],
                        ["security", "Профиль и защита"],
                        ["notifications", "Уведомления"], ["data", "Данные"], ["input", "Ввод и интернет"]]
    assert v["records"] == "Звук" and v["scans"] == "Сканы"
    assert v["code"] and v["input"] and v["codeFits"] and v["inputFits"] and v["appearanceFits"]
    assert v["securityCurrent"] == "security"
    assert v["security"] == ["Имя в Студии", "Электронная почта", "Приложение-аутентификатор", "Пароль", "PIN приложения", "Сессии", "Доступы и ссылки", "Аварийный выход",
                             "Журнал безопасности"]
    assert v["appearance"] == ["Тема", "Вид на этом устройстве", "Нижняя панель", "Часовой пояс"]
    assert v["scopes"] == ["Вся учётка — на всех ваших устройствах.",
                           "Это устройство — в других браузерах и на других устройствах свой выбор.",
                           "Это устройство — этот браузер и учётка.", "Вся учётка — на всех ваших устройствах."]
    assert v["notifications"] == ["Уведомления", "Звук на устройстве", "О чём уведомлять", "ntfy"] and v["data"] == ["Хранилище", "История", "Учётка"]
    assert "Очистка данных · Cleaner" in v["cleaner"]
    assert v["draft"] == "unsaved-key" and v["saved"] == "whisperx"
    assert not problems(r), problems(r)


def test_friend_sees_no_owner_history(browser, live):
    live.add_user("friend", password="friend-pass-1")
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), make_history(), history_of("owner"),
        *go("admin"), ("wait", "document.querySelector('#user-add') && document.querySelector('#users tbody tr')"),
        ("eval", "head", "[...document.querySelectorAll('#users thead th')].map(t => t.textContent)"),
        ("wait", "document.querySelector('#users tr[data-login=friend]')"),
        ("eval", "row", "[...document.querySelectorAll('#users tr[data-login=friend] td[data-col]')].map(t => t.textContent)"),
        ("eval", "overflow", f"!({NO_OVERFLOW})"),
        ("click", "#avatar"), ("click", "#menu-logout"),
        ("wait", "location.pathname === '/login' && document.querySelector('#login')"),
        *signin("friend", "friend-pass-1"), ("wait", READY), history_of("friend"),
        ("eval", "menuAdmin", "document.querySelector('#menu-admin').hidden"),
        *go("admin"), ("wait", "location.hash === '#/chat'")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["made"] is True and v["owner"][0] >= 1 and v["owner"][1] >= 1
    assert v["head"] == ["Учётная запись", "Активность", "Группы", "Подключения", "Действия"]
    assert v["row"] == ["friendfriend@example.com", "Нет данных об активности", "—", "0"]
    assert not v["overflow"]
    assert v["friend"] == [0, 0] and v["menuAdmin"] is True
    assert not problems(r), problems(r)


def test_admin_renames_a_user_in_the_panel(browser, live):
    live.add_user("chief", is_admin=True); live.add_user("olduser")
    dialog = "#user-edit-dialog"
    r = browser.drive(live.url + "/", [*signin("chief"), ("wait", READY), *go("admin"),
        ("wait", "document.querySelector('tr[data-login=olduser] .user-edit')"),
        ("type", ".admin-user-search", "olduser@example.com"),
        ("wait", "document.querySelector('tr[data-login=chief]').hidden && !document.querySelector('tr[data-login=olduser]').hidden"),
        ("eval", "activity", "document.querySelector('tr[data-login=chief] .user-activity time')?.dateTime"),
        ("click", "tr[data-login=olduser] .user-edit"), ("wait", is_open(dialog)),
        set_value(f"{dialog} [name=login]", "newuser"), ("click", "#user-edit-save"),
        ("wait", "document.querySelector('tr[data-login=newuser]')")])
    assert not r.get("failed"), r
    assert r["values"]["activity"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_admin_sorts_users_and_refreshes_last_visit(browser, live, width):
    def user(uid, login, name, stamp, activity, *, recent=False, online=False):
        return {"id": uid, "login": login, "name": name, "connections": 0, "last_activity": stamp,
                "activity": activity, "recently_active": recent, "online": online}

    users = [user(10, "alpha", "Яна", 200, "recent", recent=True),
             user(11, "unknown", "Глеб", None, "inactive"),
             user(12, "zulu", "Альфа", 100, "working"),
             user(13, "middle", "Борис", 300, "recent", recent=True, online=True)]
    url = "/api/admin/users"
    names = "[...document.querySelectorAll('#users tbody tr')].map(row => row.dataset.login)"
    states = """[...document.querySelectorAll('#users tbody tr')].map(row => {
      const state = row.querySelector('.user-activity-state');
      return [state.dataset.activity, state.textContent];
    })"""
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY),
        ("route", url, 200, json.dumps({"items": users})), *go("admin"),
        ("wait", "document.querySelector('tr[data-login=zulu]')"), ("eval", "states", states),
        ("eval", "jobs", "document.querySelector('tr[data-login=zulu] .user-activity').textContent"),
        ("click", '#users [data-sort="account"]'), ("eval", "byName", names),
        ("click", '#users [data-sort="account"]'), ("eval", "byNameDescending", names),
        ("click", '#users [data-sort="activity"]'), ("eval", "newest", names),
        ("click", '#users [data-sort="activity"]'), ("eval", "oldest", names),
        ("eval", "direction", "document.querySelector('#users [aria-sort]').getAttribute('aria-sort')"),
        ("type", ".admin-user-search", "zulu"),
        ("route", url, 200, json.dumps({"items": [*users[:2], {**users[2], "last_activity": 400, "online": True}, users[3]]})),
        ("eval", "refresh", "document.dispatchEvent(new Event('visibilitychange'))"),
        ("wait", "document.querySelector('tr[data-login=zulu] [data-activity=online]')"),
        ("eval", "refreshed", names),
        ("eval", "visible", names.replace("tbody tr", "tbody tr:not([hidden])")),
        ("eval", "fits", NO_OVERFLOW)], width=width, mobile=width == 320)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["states"] == [["recent", "Менее часа назад"], ["unknown", "Нет данных об активности"],
                           ["inactive", "Более часа назад"], ["online", "Сейчас в Studio"]]
    assert "Активные задания" in v["jobs"]
    assert v["byName"] == ["zulu", "middle", "unknown", "alpha"]
    assert v["byNameDescending"] == ["alpha", "unknown", "middle", "zulu"]
    assert v["newest"] == ["middle", "alpha", "zulu", "unknown"]
    assert v["oldest"] == ["zulu", "alpha", "middle", "unknown"]
    assert v["direction"] == "ascending"
    assert v["refreshed"] == ["alpha", "middle", "zulu", "unknown"]
    assert v["visible"] == ["zulu"] and v["fits"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_admin_grants_and_revokes_admin_rights_in_the_edit_dialog(browser, live, width):
    chief, mate = f"boss{width}", f"aide{width}"
    live.add_user(chief, is_admin=True); live.add_user(mate)
    dialog, row = "#user-edit-dialog", f"#users tr[data-login={mate}]"
    admin_badge = f"document.querySelector('{row} .user-admin-badge')"
    r = browser.drive(live.url + "/", [*signin(chief), ("wait", READY), *go("admin"),
        ("wait", f"document.querySelector('{row} .user-edit')"),
        ("click", f"#users tr[data-login={chief}] .user-edit"), ("wait", is_open(dialog)),
        ("eval", "selfLocked", "[document.querySelector('#user-edit-admin').checked,"
                               " document.querySelector('#user-edit-admin').disabled]"),
        ("click", f"{dialog} .dialog-close"), ("wait", "!" + is_open(dialog)),
        ("click", f"{row} .user-edit"), ("wait", is_open(dialog)),
        ("eval", "before", "[document.querySelector('#user-edit-admin').checked,"
                           " document.querySelector('#user-edit-admin').disabled]"),
        ("eval", "fits", NO_OVERFLOW),
        ("click", "#user-edit-admin"), ("click", "#user-edit-save"),
        ("wait", f"!{is_open(dialog)} && {admin_badge}"),
        ("click", f"{row} .user-edit"), ("wait", is_open(dialog)),
        ("click", "#user-edit-admin"), ("click", "#user-edit-save"),
        ("wait", f"!{is_open(dialog)} && !{admin_badge}")], width=width, mobile=width == 320)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["selfLocked"] == [True, True] and v["before"] == [False, False] and v["fits"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_admin_manages_users_connections_and_the_allowlist(browser, live, width):
    login = f"mate{width}"
    live.add_user(login)
    entry = f"10.77.1.{width % 250}:4000"
    rid = f"#users tr[data-login={login}]"
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *go("admin"),
        ("wait", "document.querySelector('#user-add') && document.querySelector('#allow-list li')"),
        ("wait", f"document.querySelector('{rid}')"),
        # подключения пользователя — те же разделы, что в его настройках
        ("click", f"{rid} .user-conns"), ("wait", is_open("#user-conns-dialog")),
        ("wait", "document.querySelector('#user-conns-dialog #link-add')"),
        ("click", "#user-conns-dialog #link-add"), ("wait", is_open("#link-dialog")),
        ("type", "#link-dialog [name=name]", "Шлюз"),
        set_value("#link-dialog [name=kind]", "srvllm"),
        ("type", "#link-dialog [name=base_url]", GATEWAY_URL + "/v1"),
        ("type", "#link-dialog [name=token]", live.gw.TOKEN),
        ("eval", "tokenType", "document.querySelector('#link-dialog [name=token]').type"),
        ("click", "#link-save"),
        ("wait", "document.querySelector('#link-dialog .error[data-for=base_url]').textContent.length > 0"),
        ("eval", "pathError", "document.querySelector('#link-dialog .error[data-for=base_url]').textContent"),
        set_value("#link-dialog [name=base_url]", GATEWAY_URL), ("click", "#link-save"),
        ("wait", "document.querySelector('#user-conns-dialog .link')"),
        ("eval", "modelButton", "document.querySelector('#user-conns-dialog .link-refresh').textContent"),
        ("click", "#user-conns-dialog .link-refresh"),
        ("wait", "document.querySelector('#user-conns-dialog input.model-check[value=local-gemma-abl]')"),
        ("click", "#user-conns-dialog input.model-check[value=local-gemma-abl]"),
        ("wait", "document.querySelector('#user-conns-dialog .model-default[value=local-gemma-abl]:not([disabled])')"),
        ("eval", "conn", "[document.querySelector('#user-conns-dialog .link-hint .tag').textContent,"
                         " [...document.querySelectorAll('#user-conns-dialog input.model-check:checked')].map(c => c.value)]"),
        # паспорт и проверка чужих подключений панели не даны
        ("eval", "noCheck", "!document.querySelector('#user-conns-dialog .link-check, #user-conns-dialog .passport,"
                            " #user-conns-dialog .model-probe')"),
        ("click", "#user-conns-dialog .dialog-close"), ("wait", "!" + is_open("#user-conns-dialog")),
        ("wait", f"document.querySelector('{rid} td[data-col=connections]').textContent === '1'"),
        # сброс пароля, отключение
        ("click", f"{rid} .user-more"),
        ("click", f"{rid} .user-reset"), ("wait", is_open("#reset-dialog")),
        ("type", "#reset-dialog [name=password]", "brand-new-pass"), ("click", "#reset-save"),
        ("wait", "!" + is_open("#reset-dialog")),
        ("click", f"{rid} .user-more"),
        ("click", f"{rid} .user-toggle"), ("wait", is_open("#disable-dialog")),   # отключение — с подтверждением
        ("click", "#disable-confirm"), ("wait", "!" + is_open("#disable-dialog")),
        ("wait", f"document.querySelector('{rid} .user-disabled-badge')"),
        ("eval", "toggle", f"document.querySelector('{rid} .user-toggle').textContent"),
        ("eval", "selfDelete", "document.querySelector('#users tr[data-login=owner] .user-delete').disabled"),
        ("eval", "selfReset", "document.querySelector('#users tr[data-login=owner] .user-reset').disabled"),
        # удаление — только с логином
        ("click", f"{rid} .user-more"),
        ("click", f"{rid} .user-delete"), ("wait", is_open("#delete-dialog")),
        ("eval", "deleteLocked", "document.querySelector('#delete-confirm').disabled"),
        ("type", "#delete-dialog [name=confirm]", login),
        ("wait", "!document.querySelector('#delete-confirm').disabled"),
        ("click", "#delete-confirm"), ("wait", f"document.querySelector('#user-add') && !document.querySelector('{rid}')"),
        # список разрешённых адресов
        ("type", "#allow-entry", "gw:4000"), ("click", "#allow-add"),
        ("eval", "unsaved", "document.querySelector('#allow-status').textContent"),     # до «Сохранить»
        ("click", "#allowlist-save"),
        ("wait", "document.querySelector('#allow-status').textContent.includes('gw:4000')"),
        ("eval", "nameRefused", "document.querySelector('#allow-status').textContent"),
        ("click", "#allow-list li[data-entry='gw:4000'] button"),
        ("type", "#allow-entry", entry), ("click", "#allow-add"),
        ("click", "#allowlist-save"),
        ("wait", "document.querySelector('#allow-status').textContent === 'Сохранено'"),
        ("type", f"#allow-list li[data-entry='{entry}'] .allow-comment", "Тестовый шлюз"),
        ("eval", "commentUnsaved", "document.querySelector('#allow-status').textContent"),
        ("click", "#allowlist-save"),
        ("wait", "document.querySelector('#allow-status').textContent === 'Сохранено'"),
        ("eval", "saved", f"(async () => await {API}.api('GET', '/api/admin/allowlist'))()"),
        *go("settings"), ("wait", "!document.querySelector('#allow-list')"), *go("admin"),
        ("wait", f"""document.querySelector("#allow-list li[data-entry='{entry}'] .allow-comment")?.value === 'Тестовый шлюз'"""),
        ("click", f"#allow-list li[data-entry='{entry}'] button"), ("click", "#allowlist-save"),
        ("wait", "document.querySelector('#allow-status').textContent === 'Сохранено'"),
        ("eval", "overflow", f"!({NO_OVERFLOW})")],
        width=width, mobile=width == 390)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["tokenType"] == "password"
    assert v["modelButton"] == "Модели"
    assert v["pathError"] == "Адрес через сервер — без пути"
    assert v["conn"] == ["через сервер", ["local-gemma-abl"]] and v["noCheck"]
    assert v["toggle"] == "Включить" and v["selfDelete"] is True and v["deleteLocked"] is True
    assert v["selfReset"] is True                  # свой пароль — в «Прочем», с текущим
    assert v["unsaved"] == "Есть несохранённые изменения — нажмите «Сохранить»", v["unsaved"]
    assert "gw:4000" in v["nameRefused"] and "не IP:порт и не имя:порт" in v["nameRefused"]
    assert v["commentUnsaved"] == v["unsaved"]
    assert v["saved"] == {"entries": ["10.77.1.15:4000", entry], "comments": {entry: "Тестовый шлюз"}}
    assert not v["overflow"]
    assert not known_refusals(problems(r), 422), problems(r)


def test_phone_avatar_never_covers_scrolled_profile_and_admin(browser, live):
    """B1-M8: на телефоне аватар закреплён, а шапка раздела уезжала с прокруткой — блоки
    профиля и панели проходили под аватаром. Шапка — на месте, с непрозрачным фоном."""
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY),
        *go("settings/data"), ("wait", "document.querySelector('#history-wipe')"),
        ("eval", "profile", HEAD_UNDER_AVATAR),
        *go("admin"), ("wait", "document.querySelector('#users tbody tr') && document.querySelector('#allow-list li')"),
        ("eval", "admin", HEAD_UNDER_AVATAR)], width=390, height=400, mobile=True)
    assert not r.get("failed"), r
    for name in ("profile", "admin"):
        assert r["values"][name] == {"scrolled": True, "visible": True, "clear": True, "opaque": True}, (name, r["values"])
    assert not problems(r), problems(r)


def test_history_wipe_clears_chats_and_feed(browser, live):
    live.add_user("wiper")
    r = browser.drive(live.url + "/", [*signin("wiper"), ("wait", READY),
        add_gateway(),
        make_history(), history_of("before"),
        *go("settings/data"), ("wait", "document.querySelector('#history-wipe')"),
        ("click", "#history-wipe"), ("wait", is_open("#wipe-dialog")),
        ("eval", "confirmHidden", "document.querySelector('#wipe-confirm').hidden"),
        ("eval", "warning", "document.querySelector('#wipe-dialog p').textContent"),
        ("click", "#wipe-next"), ("wait", "!document.querySelector('#wipe-confirm').hidden"),
        ("type", "#wipe-password", "password-123"), ("click", "#wipe-confirm"),
        # начало: Windows иногда на миг держит свежий файл (антивирус) — он уходит в очередь удаления,
        # и статус добавляет «но файлов на хранилище ещё 1»; на debian открытый файл удаляется сразу
        ("wait", "document.querySelector('#wipe-status').textContent.startsWith('История удалена')"),
        ("eval", "closed", "!" + is_open("#wipe-dialog")),
        history_of("after"),
        ("eval", "conns", f"(async () => (await {API}.api('GET', '/api/connections')).items.length)()")],
        width=390, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["made"] is True and v["before"] == [1, 1]
    assert v["confirmHidden"] is True and v["closed"] is True
    # FINDINGS «Окно „Удалить всю историю“ обещает сохранить настройки, но удаляет голоса и многое другое»
    assert v["warning"].startswith("Удалятся безвозвратно: вся история разделов «Проекты», «Фото», «Видео», «Аудио»,"
                                   " «Звук», «Сканы», «Медиа», «Перевод», «Очистка» вместе с файлами, образцы голосов, все ссылки")
    assert v["warning"].endswith(" Сами чаты Claude Code, Codex, OpenCode, DeepSeek Harness, Antigravity и Pi хранятся на компьютерах и останутся.")
    assert v["after"] == [0, 0] and v["conns"] == 1
    assert not problems(r), problems(r)


def test_storage_block_shows_own_files_and_the_queue_until_the_wipe(browser, live):
    """«Данные» → «Хранилище»: свои файлы по видам и итог, очередь удаления с датой; после «Удалить всю
    историю» — пусто и «очередь пуста»."""
    uid = live.add_user("keeper")
    for media_id, mime, size in (("k-img", "image/png", 2048), ("k-vid", "video/mp4", 3 << 20)):
        live_sql(live, "INSERT INTO media(id, user_id, rel_path, mime, size, has_thumb, download_name, created)"
                       " VALUES (?, ?, ?, ?, ?, 0, 'x', ?)", (media_id, uid, f"u{uid}/{media_id}", mime, size, time.time()))
    live_sql(live, "INSERT INTO purge(media_id, user_id, rel_path, queued) VALUES ('k-gone', ?, ?, ?)",
             (uid, f"u{uid}/k-gone.png", time.time() - 3600))
    # удаление контекста Cleaner, отложенное после неудачи (адрес недоступен), — числом по адресу
    live_sql(live, "INSERT INTO cleaner_deletions(id, user_id, remote_id, base_url, token_enc, queued, retry_at)"
                   " VALUES ('k-ctx', ?, 'r1', 'http://10.77.1.16:4000', x'00', ?, ?)",
             (uid, time.time() - 600, time.time() + 3600))
    # разделы настроек отвечают позже «Хранилища» (так бывало под нагрузкой): их ответ «Данные» не перерисовывает —
    # иначе блок заменялся новым, пустым до своего ответа, и строки читались пустыми
    slow = """(() => { const real = window.fetch; window.fetch = (u, o) => String(u) === '/api/sections'
      ? new Promise((r) => setTimeout(r, 600)).then(() => real(u, o)) : real(u, o); return true; })()"""
    try:
        r = browser.drive(live.url + "/", [*signin("keeper"), ("wait", READY), ("eval", "slow", slow),
            *go("settings/data"), ("wait", "document.querySelector('#storage dd[data-kind=\"total\"]')"),
            ("eval", "mark", "document.querySelector('#storage').dataset.mark = '1'"),
            ("eval", "same", settled("document.querySelector('#storage').dataset.mark === '1'", 1000)),
            ("eval", "before", STORAGE_TEXTS), ("eval", "queue", "document.querySelector('#storage-queue').textContent"),
            ("eval", "fits", NO_OVERFLOW),
            ("click", "#history-wipe"), ("wait", is_open("#wipe-dialog")), ("click", "#wipe-next"),
            ("wait", "!document.querySelector('#wipe-confirm').hidden"), ("type", "#wipe-password", "password-123"),
            ("click", "#wipe-confirm"),
            ("wait", "document.querySelector('#storage-queue').textContent.startsWith('Очередь удаления пуста')"),
            ("eval", "after", STORAGE_TEXTS)], width=390, mobile=True)
    finally:
        # отложенное удаление переживает «Удалить всю историю», а x'00' не шифр ключа живой студии: иначе
        # проверка копии общей базы (test_admin_checks_the_backup) видит нерасшифрованный токен Cleaner
        live_sql(live, "DELETE FROM cleaner_deletions WHERE id = 'k-ctx'")
    assert not r.get("failed"), r
    v = r["values"]
    assert v["same"] is True
    assert v["before"] == [["image", "1 файл · 2 КиБ"], ["video", "1 файл · 3 МиБ"], ["total", "2 файла · 3 МиБ"]]
    assert v["queue"].startswith("Ждут удаления на хранилище: 1 файл (с ") and v["fits"] is True
    assert v["queue"].endswith(" Контекстов Cleaner в очереди удаления: 1."
                               " Отложено после неудачи (http://10.77.1.16:4000): 1.")
    assert v["after"] == [["total", "0 файлов · 0 Б"]]
    assert not problems(r), problems(r)


def test_export_dialog_prepares_a_download_link(browser, live):
    """«Хранилище» → «Выгрузить мою историю»: галочки разделов (все отмечены), без них — отказ словами;
    «Подготовить» — ссылка «Скачать: N файлов, X» на ZIP по токену."""
    uid = live.add_user("exporter")
    live_sql(live, "INSERT INTO chats(id, user_id, title, connection_id, model, created, updated)"
                   " VALUES ('exp-chat', ?, 'title', NULL, 'm', ?, ?)", (uid, time.time(), time.time()))
    boxes = "[...document.querySelectorAll('#export-dialog input[name=export-section]')]"
    r = browser.drive(live.url + "/", [*signin("exporter"), ("wait", READY),
        *go("settings/data"), ("wait", "document.querySelector('#export-open')"),
        ("click", "#export-open"), ("wait", is_open("#export-dialog")),
        ("eval", "boxes", f"{boxes}.map((b) => [b.value, b.checked])"),
        ("eval", "labels", f"{boxes}.slice(-3).map((b) => b.closest('label').textContent)"),
        ("eval", "none", f"{boxes}.forEach((b) => {{ b.checked = false; }})"),
        ("click", "#export-prepare"), ("wait", "document.querySelector('#export-error').textContent"),
        ("eval", "empty", "document.querySelector('#export-error').textContent"),
        ("eval", "all", f"{boxes}.forEach((b) => {{ b.checked = true; }})"),
        ("click", "#export-prepare"), ("wait", "document.querySelector('#export-download')"),
        ("eval", "link", "document.querySelector('#export-download').textContent"),
        ("eval", "zip", """(async () => { const r = await fetch(document.querySelector('#export-download').href);
          const head = new Uint8Array(await r.arrayBuffer()).slice(0, 2);
          return [r.status, r.headers.get('content-type'), String.fromCharCode(...head)]; })()"""),
        ("eval", "fits", NO_OVERFLOW),
        # нажатие сначала спрашивает …/check: готово — загрузка по ссылке, отказ — словами в окне
        ("eval", "spy", CLICKS), ("click", "#export-download"), ("wait", "window.clicked.length === 1"),
        ("eval", "went", "window.clicked[0]"),
        ("eval", "busy", """(() => { const real = window.fetch; window.fetch = (url, opts) => /\\/check$/.test(String(url))
          ? Promise.resolve(new Response(JSON.stringify({ detail: window.refusal }), { status: window.refusal.status,
              headers: { 'content-type': 'application/json' } })) : real(url, opts);
          window.refusal = { status: 409, code: 'busy', message: 'выгрузка уже идёт — дождитесь, пока она скачается' };
          return true; })()"""),
        ("click", "#export-download"), ("wait", "document.querySelector('#export-error').textContent"),
        ("eval", "busyText", "[document.querySelector('#export-error').textContent, window.clicked.length]"),
        ("eval", "expire", "(window.refusal = { status: 404, code: 'gone', message: 'файла нет' }, true)"),
        ("click", "#export-download"), ("wait", "document.querySelector('#export-ready').hidden"),
        ("eval", "goneText", "[document.querySelector('#export-error').textContent, window.clicked.length]")],
        width=390, mobile=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["boxes"] == [[k, True] for k in ("chat", "photo", "video", "speech", "transcribe", "voices", "ocr",
                                              "translate", "knowledge", "code", "agents", "security")]
    assert v["labels"] == ["Агенты: чаты", "Агенты: подключения", "Журнал безопасности"]
    assert v["empty"] == "Отметьте хотя бы один раздел"
    assert v["link"] == "Скачать: 0 файлов, 0 Б" and v["zip"] == [200, "application/zip", "PK"]
    assert v["fits"] is True
    assert v["went"][0].startswith("/api/me/export/") and v["went"][1] is True
    assert v["busyText"] == ["Выгрузка уже идёт — дождитесь, пока она скачается", 1]
    assert v["goneText"] == ["Ссылка устарела — нажмите «Подготовить» ещё раз", 1]
    assert not problems(r), problems(r)


def test_admin_storage_block_shows_the_share_and_the_backup_age(browser, live):
    folder = live.db_path.parent / "media" / "backup"
    folder.mkdir(exist_ok=True)
    copy = folder / "studio-20270114.db"
    copy.write_bytes(b"db")
    made = time.time() - 3 * 3600 - 60
    os.utime(copy, (made, made))
    try:
        r = browser.drive(live.url + "/", [*signin(), ("wait", READY),
            *go("admin"), ("wait", "document.querySelector('#admin-storage dd[data-key=\"queue\"]')"),
            ("eval", "lines", "[...document.querySelectorAll('#admin-storage dd')].map((d) => [d.dataset.key,"
                              " d.textContent, d.classList.contains('error')])")])
    finally:
        copy.unlink()
    assert not r.get("failed"), r
    share, backup, check, queue, orphans = r["values"]["lines"]
    assert check[0] == "check" and check[1].startswith("ещё не было") and check[2] is False   # ночная ещё не шла
    assert orphans[0] == "orphans" and orphans[2] is False
    assert orphans[1] == "проверки ещё не было" or ": удалено — " in orphans[1]
    assert share[0] == "share" and share[1].startswith("доступна, свободно ") and share[2] is False
    assert backup[0] == "backup" and backup[1].startswith("3 ч назад (") and backup[1].endswith("копий — 1")
    assert backup[2] is False
    assert queue[0] == "queue" and queue[1].startswith(("Очередь удаления пуста", "Ждут удаления"))
    assert not problems(r), problems(r)


def test_admin_sets_chat_tool_rounds(browser, live):
    """Блок «Чат» панели: кругов инструментов на ответ (chat.tool_rounds) — по умолчанию 15, сохраняется."""
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *go("admin"),
        ("wait", "document.querySelector('#chat-tool-rounds').value !== ''"),
        ("eval", "before", "document.querySelector('#chat-tool-rounds').value"),
        set_value("#chat-tool-rounds", "3"), ("click", "#chat-settings-save"),
        ("wait", "document.querySelector('#chat-settings-status').classList.contains('ok')"),
        ("eval", "saved", "fetch('/api/admin/chat').then((r) => r.json())")])
    assert not r.get("failed"), r
    assert r["values"]["before"] == "15" and r["values"]["saved"] == {"tool_rounds": 3}
    assert not problems(r), problems(r)


def test_admin_checks_the_backup(browser, live, monkeypatch):
    """«Хранилище» → «Проверить копию»: итог словами, зелёным, — копия живой базы поднимается."""
    import shutil
    import sqlite3

    monkeypatch.setattr(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(10**12, 0, 10**12))
    folder = live.db_path.parent / "media" / "backup"
    folder.mkdir(exist_ok=True)
    copy = folder / "studio-20990101.db"
    src, dst = sqlite3.connect(live.db_path), sqlite3.connect(copy)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
    finally:
        dst.close()
        src.close()
    result = "document.querySelector('#admin-backup-result')"
    try:
        r = browser.drive(live.url + "/", [*signin(), ("wait", READY),
            *go("admin"), ("wait", f"{result} && {result}.textContent.startsWith('Ещё не проверялась')"),
            ("click", "#admin-backup-check"),
            ("wait", f"{result}.textContent.startsWith('Копия ')"),
            ("eval", "text", f"{result}.textContent"), ("eval", "ok", f"{result}.classList.contains('ok')"),
            ("eval", "enabled", "!document.querySelector('#admin-backup-check').disabled")])
    finally:
        copy.unlink()
    assert not r.get("failed"), r
    v = r["values"]
    assert re.match(r"Копия \d\d\.\d\d \d\d:\d\d — поднимается: схема ", v["text"]), v["text"]
    assert "целостность в порядке" in v["text"] and "файлов нет на шаре" in v["text"]
    assert v["ok"] is True and v["enabled"] is True
    assert not problems(r), problems(r)


def test_admin_backup_check_start_failure_stays_said(browser, live):
    """Запуск проверки отклонён (не 409): ошибка остаётся словами, кнопка снова доступна, опроса нет —
    иначе он затёр бы её «Ещё не проверялась…» или прошлым итогом зелёным."""
    result = "document.querySelector('#admin-backup-result')"
    stub = """(() => { const real = window.fetch; window.checkGets = 0;
      window.fetch = (u, o = {}) => {
        if (String(u) === '/api/admin/backup-check') {
          if ((o.method || 'GET') === 'GET') window.checkGets += 1;
          else return Promise.resolve(new Response(JSON.stringify({ detail: { code: 'storage',
            message: 'хранилище недоступно' } }), { status: 503, headers: { 'content-type': 'application/json' } }));
        }
        return real(u, o); };
      return true; })()"""
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY),
        # «Ещё не проверялась…» или итог прошлой проверки (служба общая с test_admin_checks_the_backup)
        *go("admin"), ("wait", f"{result} && {result}.textContent"
                               " && !document.querySelector('#admin-backup-check').disabled"),
        ("eval", "stub", stub), ("click", "#admin-backup-check"),
        ("wait", f"{result}.classList.contains('error')"),
        ("eval", "later", f"""new Promise((done) => setTimeout(() => done([{result}.textContent,
          {result}.classList.contains('error'), !document.querySelector('#admin-backup-check').disabled,
          window.checkGets]), 600))""")])
    assert not r.get("failed"), r
    text, error, enabled, gets = r["values"]["later"]
    assert text == "Хранилище недоступно" and error is True and enabled is True and gets == 0, r["values"]


def test_chat_streams_through_the_server_and_survives_reload(browser, live):
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(),
        ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
        ("eval", "conn", "document.querySelector('.chat-conn').textContent"),
        ("type", "#chat-input", "Привет, студия"), ("press", "Enter"),
        ("wait", ANSWERED),
        ("eval", "answer", f"{LAST_ANSWER}.querySelector('.md').textContent.trim()"),
        ("eval", "id", CHAT_ID),
        ("eval", "input", "document.querySelector('#chat-input').value"),
        ("eval", "bubble", "document.querySelector('#messages .msg.user .bubble').textContent"),
        ("wait", "document.querySelector('.chat-item [aria-current=page] .chat-link-title')?.textContent === 'Привет, студия'"),
        ("eval", "stamp", "document.querySelector('.chat-item [aria-current=page] time, .chat-item [aria-current=page] .code-chat-time')?.textContent"),
        ("eval", "retry", f"!!{LAST_ANSWER}.querySelector('.msg-retry')"),
        ("idle",),
        ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
        ("wait", "document.querySelectorAll('#messages .msg').length === 2"),
        ("eval", "after", "[...document.querySelectorAll('#messages .msg')]"
                          ".map(m => m.querySelector('.bubble, .md').textContent.trim())")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["conn"] == "srvllm" and v["answer"] == "Здравствуйте!" and v["id"] is True
    assert v["input"] == "" and v["bubble"] == "Привет, студия" and v["stamp"] and v["retry"]
    assert v["after"] == ["Привет, студия", "Здравствуйте!"]
    assert live.gw.chat_requests[-1]["messages"][1:] == [{"role": "user", "content": "Привет, студия"}]
    assert not problems(r), problems(r)


def test_chat_with_a_pdf_attachment(browser, live):
    from test_documents import pdf
    data = base64.b64encode(pdf("Payment is due within five days")).decode()
    file = f"[new File([Uint8Array.from(atob({data!r}), c => c.charCodeAt(0))], 'договор.pdf', {{ type: 'application/pdf' }})]"
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(),
        attach(file),
        ("wait", "document.querySelector('#composer .att-chip')"),
        ("eval", "chip", "document.querySelector('#composer .att-chip .att-name').textContent"),
        ("type", "#chat-input", "Какой срок оплаты?"), ("click", "#send"),
        ("wait", ANSWERED),
        ("eval", "sent", "[document.querySelector('#messages .msg.user .att').textContent,"
                         " document.querySelectorAll('#composer .att-chip').length]"),
        # 02:F1: отправленный документ — ссылкой на скачивание своего файла
        ("eval", "download", """(async () => { const a = document.querySelector('#messages .msg.user a.att-file');
          const r = await fetch(a.href); return [a.hasAttribute('download'), new URL(a.href).search, r.status,
            r.headers.get('content-disposition').includes('attachment'), (await r.arrayBuffer()).byteLength > 0]; })()""")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["attached"] == 1 and v["chip"] == "договор.pdf"
    assert "договор.pdf" in v["sent"][0] and v["sent"][1] == 0
    assert v["download"] == [True, "?download=1", 200, True, True]
    content = live.gw.chat_requests[-1]["messages"][-1]["content"]
    assert content.startswith('<document name="договор.pdf">') and "Payment is due" in content
    assert content.endswith("Какой срок оплаты?")
    assert not problems(r), problems(r)


def test_chat_sent_photo_has_a_thumbnail_that_opens(browser, live):
    """02:F1: отправленное фото — миниатюра в сообщении, нажатие — окно с ним целиком и «Скачать»."""
    data = base64.b64encode(PNG_REAL).decode()
    file = f"[new File([Uint8Array.from(atob({data!r}), c => c.charCodeAt(0))], 'кот.png', {{ type: 'image/png' }})]"
    thumb = "document.querySelector('#messages .msg.user .att-thumb img')"
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(),
        attach(file), ("wait", "document.querySelector('#composer .att-chip')"),
        ("type", "#chat-input", "Что на фото?"), ("click", "#send"), ("wait", ANSWERED),
        ("wait", f"{thumb}?.complete && {thumb}.naturalWidth > 0"),
        ("eval", "thumb", f"[new URL({thumb}.src).search, document.querySelector('#messages .msg.user .att-thumb')"
                          ".getAttribute('aria-label')]"),
        ("click", "#messages .msg.user .att-thumb"),
        ("wait", "document.querySelector('#att-photo-dialog[open] img.att-photo')?.naturalWidth > 0"),
        ("eval", "full", "[document.querySelector('#att-photo-dialog h2').textContent,"
                         " new URL(document.querySelector('#att-photo-dialog img').src).search,"
                         " !!document.querySelector('#att-photo-save')]")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["thumb"] == ["?thumb=1", "Открыть фото кот.png"]
    assert v["full"] == ["кот.png", "", True]
    assert not problems(r), problems(r)


def test_chat_refuses_unfit_files_at_once_and_drops_the_empty_chat(browser, live):
    """02:F11: GIF — слова у чипа сразу при выборе, «Отправить» диалог не создаёт; 02:F19: первый ход сорвался на
    загрузке вложения — созданный под него диалог удалён, адрес — снова новый чат, поле и чип — на месте."""
    gif = "[new File(['GIF89a'], 'кадр.gif', { type: 'image/gif' })]"
    broken = "[new File(['не pdf'], 'битый.pdf', { type: 'application/pdf' })]"
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(),
        attach(gif), ("wait", "document.querySelector('#composer .att-chip.bad')"),
        ("eval", "chip", "document.querySelector('#composer .att-chip .att-state').textContent"),
        ("type", "#chat-input", "Посмотри"), ("click", "#send"),
        ("wait", "document.querySelector('#chat-error').textContent"),
        ("eval", "refused", "[document.querySelector('#chat-error').textContent, location.hash]"),
        ("click", "#composer .att-remove"), ("wait", "!document.querySelector('#composer .att-chip')"),
        ("eval", "attached2", attach(broken)[2]),
        ("click", "#send"),
        ("wait", "document.querySelector('#composer .att-chip.bad') && location.hash === '#/chat?new=1'"),
        ("idle",),
        ("eval", "after", "[document.querySelector('#composer .att-chip .att-state').textContent,"
                          " document.querySelector('#chat-input').value, document.querySelectorAll('#messages .msg').length]")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["chip"] == "Поддерживаются PDF, DOCX, XLSX, PPTX, EPUB, FB2, EML, MSG, текстовые файлы и код, фото PNG, JPEG, WebP"
    assert v["refused"] == ["Уберите неподходящие файлы", "#/chat?new=1"]
    assert v["after"] == ["Документ повреждён", "Посмотри", 0]
    created = [s for s in r["sent"] if s == "POST /api/chats"]
    dropped = [s for s in r["sent"] if re.fullmatch(r"DELETE /api/chats/[0-9a-f]{32}", s)]
    assert len(created) == 1 and len(dropped) == 1, r["sent"]
    assert not known_refusals(problems(r), 422), problems(r)


def test_chat_shows_turns_made_on_another_device(browser, live):
    """02:F13: ход с «телефона» (тот же API) — вкладка видит его, вернувшись в фокус и по нажатию на открытый диалог в
    списке; отправка, пока там идёт ответ, — 409 `busy`: лента перечитана, идущий ответ виден с «Остановить»."""
    saved = live.gw.chat_hold
    live.gw.chat_hold = lambda: "долгий" in json.dumps(live.gw.chat_requests[-1], ensure_ascii=False)
    phone = f"""(async () => {{ const m = {API}; const id = location.hash.split('/')[2];
      const r = await m.api('POST', '/api/chats/' + id + '/turns', {{ text: %s }}); await r.text(); return true; }})()"""
    count = "document.querySelectorAll('#messages .msg').length"
    try:
        r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(),
            ("type", "#chat-input", "Привет с компьютера"), ("press", "Enter"), ("wait", ANSWERED),
            ("eval", "phone1", phone % "'Привет с телефона'"),
            ("eval", "focus", "window.dispatchEvent(new Event('focus'))"),
            ("wait", f"{count} === 4"),
            ("eval", "phone2", phone % "'Ещё с телефона'"),
            ("click", "#chat-tab-add"), ("wait", "document.querySelector('.project-history:not([hidden])')"),
            ("click", ".project-history .chat-item a"),
            ("wait", f"{count} === 6"),
            ("type", "#chat-input", "А теперь?"),
            # «телефон» начал долгий ответ — вкладка о нём не знает и отправляет своё
            ("eval", "busy", f"""(async () => {{ const m = {API}; const id = location.hash.split('/')[2];
              const r = await m.api('POST', '/api/chats/' + id + '/turns', {{ text: 'долгий с телефона' }});
              window.held = r.body.getReader(); await window.held.read();
              document.querySelector('#composer').requestSubmit(); return true; }})()"""),
            ("wait", f"!document.querySelector('#stop').hidden && {count} === 8"
                     " && document.querySelector('#chat-error').textContent"),
            ("eval", "state", "[document.querySelector('#chat-error').textContent, document.querySelector('#chat-input').value,"
                              " document.querySelector('#messages .msg.user:nth-last-child(2) .bubble').textContent]"),
            ("click", "#stop"), ("wait", "!document.querySelector('#send').hidden")])
    finally:
        live.gw.chat_hold = saved
    assert not r.get("failed"), r
    v = r["values"]
    assert v["state"] == ["Ответ ещё идёт — дождитесь или остановите", "А теперь?", "долгий с телефона"]
    assert not known_refusals(problems(r), 409), problems(r)


def test_chat_internet_toggle_search_and_sources(browser, live, monkeypatch):
    """«Интернет»: кнопка выключена → включить → ход: плашка «🌐 Ищу: …», ответ, над ним зелёная плашка, под ним
    «Источники» со ссылками в новую вкладку без адреса студии; перезагрузка — кнопка включена (хранится у диалога);
    диалог на прямом подключении — кнопки нет. Сервер отбрасывает адреса javascript: и data: из новой выдачи.
    Для старой истории страница показывает их подписи текстом без ссылок."""
    from fakes import EXA_SEARCH
    live.add_user("webber")
    live.gw.chat_script = [{"tool_calls": [("web_search", json.dumps({"query": "python 3.14"}))]},
                           ["Python 3.14 вышел ", "7 октября."]]
    import web
    monkeypatch.setattr(web, "ddgs_search", lambda query: None)
    live.gw.exa_replies["/search"] = (200, {**EXA_SEARCH, "results": [
        *EXA_SEARCH["results"], {"title": "Скрипт", "url": "javascript:alert(document.cookie)"},
        {"title": "Данные", "url": "data:text/html,<script>alert(1)</script>"}]})
    live.gw.chat_delay = 1.5                 # строку хода видно, пока модель молчит после поиска
    searches = len(live.gw.exa_requests)
    try:
        r = browser.drive(live.url + "/", [*signin("webber"), ("wait", READY), add_gateway(),
            ("eval", "exa", EXA_KEY_SET), add_cloud(live.cloud),
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
            ("wait", f"{WEB_TOGGLE} && !{WEB_TOGGLE}.hidden"),
            ("eval", "before", f"[{WEB_TOGGLE}.getAttribute('aria-pressed'), {WEB_TOGGLE}.textContent.trim()]"),
            ("click", "#web-toggle"), ("wait", f"{WEB_TOGGLE}.getAttribute('aria-pressed') === 'true'"),
            ("eval", "hint", "document.querySelector('#web-note').textContent"),
            ("type", "#chat-input", "Что нового в Python?"), ("press", "Enter"),
            ("wait", f"{LAST_ANSWER}?.querySelector('.web-badge.busy')?.textContent.startsWith('🌐 Ищу:')"),
            ("eval", "progress", f"[{LAST_ANSWER}.querySelector('.web-badge').textContent,"
                                 f" {LAST_ANSWER}.querySelector('.msg-meta').textContent]"),
            ("wait", f"{ANSWERED} && {LAST_ANSWER}.querySelector('details.web-steps')"),
            ("eval", "answer", f"{LAST_ANSWER}.querySelector('.md').textContent.trim()"),
            ("eval", "badge", f"[{LAST_ANSWER}.querySelector('.web-badge').textContent,"
                              f" {LAST_ANSWER}.querySelector('.web-badge').className]"),
            ("eval", "summary", f"{LAST_ANSWER}.querySelector('details.web-steps summary').textContent"),
            ("eval", "steps", f"{LAST_ANSWER}.querySelector('details.web-steps li').textContent"),
            ("eval", "links", f"[...{LAST_ANSWER}.querySelectorAll('details.web-steps a')]"
                              ".map(a => [a.href, a.textContent, a.target, a.rel])"),
            ("eval", "found", f"[...{LAST_ANSWER}.querySelectorAll('details.web-steps li li')]"
                              ".map(li => [li.firstChild.tagName, li.firstChild.textContent])"),
            ("eval", "legacy", """(async () => {
                const { sourcesNode } = await import('/static/js/chat-messages.js');
                const results = [{title: 'Скрипт', url: 'javascript:alert(1)'}, {title: 'Данные', url: 'data:text/plain,x'}];
                const block = sourcesNode([{kind: 'search', query: 'old', results}], true);
                return [...block.querySelectorAll('li li')].map(li => [li.firstChild.tagName, li.firstChild.textContent]);
            })()"""),
            ("eval", "reload", "location.reload()"),
            ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
            ("wait", f"document.querySelectorAll('#messages .msg').length === 2 && {WEB_TOGGLE}"),
            ("eval", "kept", f"[{WEB_TOGGLE}.hidden, {WEB_TOGGLE}.getAttribute('aria-pressed'),"
                             f" !!{LAST_ANSWER}.querySelector('details.web-steps')]"),
            # тот же диалог на прямом подключении: инструменты ему не даются — кнопки нет
            ("click", "#model-chip"),
            ("wait", "document.querySelector('.model-option[data-model=\"cloud-chat\"]')"),
            ("click", ".model-option[data-model=\"cloud-chat\"]"),
            ("wait", "document.querySelector('#model-chip').textContent.includes('cloud-chat')"),
            ("wait", f"{WEB_TOGGLE}.hidden"),
            ("eval", "direct", "document.querySelector('#web-note').textContent")])
    finally:
        live.gw.chat_delay = 0
        live.gw.chat_script = []
        live.gw.exa_replies["/search"] = (200, EXA_SEARCH)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["before"] == ["false", "Интернет"] and v["hint"] == "С рассуждением модель реже ищет в интернете"
    assert v["progress"] == ["🌐 Ищу: python 3.14", ""]
    assert v["answer"] == "Python 3.14 вышел 7 октября."
    assert v["badge"] == ["🌐 Интернет (Exa): 1 поиск", "web-badge ok"]
    assert v["summary"] == "Источники (2)" and "python 3.14" in v["steps"]
    assert v["links"] == [
        ["https://www.python.org/downloads/", "Download Python", "_blank", "noopener noreferrer"],
        ["https://docs.python.org/3/whatsnew/", "What's New in Python", "_blank", "noopener noreferrer"]]
    assert v["found"] == [["A", "Download Python"], ["A", "What's New in Python"]]
    assert v["legacy"] == [["SPAN", "Скрипт"], ["SPAN", "Данные"]]
    assert v["kept"] == [False, "true", True] and v["direct"] == ""
    assert [(p, b["query"], k) for p, b, k in live.gw.exa_requests[searches:]] == [("/search", "python 3.14", "exa-test-key")]
    assert not problems(r), problems(r)


def test_chat_internet_badge_counts_and_errors(browser, live, monkeypatch):
    """Плашка над ответом с шагами: поиск, который Exa отклонил, — красная с числом ошибок; нажатие раскрывает
    «Источники» этого ответа; ответ без шагов — без плашки; после перезагрузки плашка та же (из базы)."""
    live.add_user("badger")
    live.gw.chat_script = [{"tool_calls": [("web_search", json.dumps({"query": "курс доллара"}))]},
                           ["Не получилось найти."], ["Привет!"]]
    import web
    monkeypatch.setattr(web, "ddgs_search", lambda query: None)
    live.gw.exa_html = True                                  # 403 HTML Cloudflare, как Exa отвечает debian
    badge = f"[{BADGE}.textContent, {BADGE}.className, document.querySelectorAll('#messages .web-badge:not([hidden])').length]"
    try:
        r = browser.drive(live.url + "/", [*signin("badger"), ("wait", READY), add_gateway(),
            ("eval", "exa", EXA_KEY_SET), *go("settings"), ("wait", "document.querySelector('.settings-nav')"),
            *open_new_chat(),
            ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
            ("wait", f"{WEB_TOGGLE} && !{WEB_TOGGLE}.hidden && !{WEB_TOGGLE}.disabled"),
            ("click", "#web-toggle"), ("wait", f"{WEB_TOGGLE}.getAttribute('aria-pressed') === 'true'"),
            ("type", "#chat-input", "Какой курс доллара?"), ("press", "Enter"),
            ("wait", f"{ANSWERED} && {LAST_ANSWER}.querySelector('details.web-steps') && {BADGE}?.classList.contains('bad')"),
            ("eval", "failed", badge),
            ("eval", "closed", f"{LAST_ANSWER}.querySelector('details.web-steps').open"),
            ("click", "#messages .msg.assistant .web-badge"),
            ("wait", f"{LAST_ANSWER}.querySelector('details.web-steps').open"),
            ("type", "#chat-input", "Привет"), ("press", "Enter"),
            ("wait", f"document.querySelectorAll('#messages .msg.assistant').length === 2 && {ANSWERED}"),
            ("eval", "plain", f"[{LAST_ANSWER}.querySelector('.md').textContent.trim(),"
                              f" !!{LAST_ANSWER}.querySelector('.web-badge:not([hidden])'), ...{badge}]"),
            ("eval", "reload", "location.reload()"),
            ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
            ("wait", f"document.querySelectorAll('#messages .msg').length === 4 && {BADGE}"),
            ("eval", "kept", badge)])
    finally:
        live.gw.exa_html = False
        live.gw.chat_script = []
    assert not r.get("failed"), r
    v = r["values"]
    assert v["failed"] == ["🌐 Интернет (Exa): 1 поиск — 1 ошибка", "web-badge bad", 1] and v["closed"] is False
    assert v["plain"] == ["Привет!", False, "🌐 Интернет (Exa): 1 поиск — 1 ошибка", "web-badge bad", 1]
    assert v["kept"] == v["failed"]
    assert not problems(r), problems(r)


def test_chat_reasoning_switch_and_thinking_line(browser, live):
    """Кнопка «Рассуждение» у local-gemma-abl работает до первого сообщения и сохраняется при создании диалога;
    с «Интернетом» — подсказка, что модель реже ищет; пока модель думает — «Думает… N с» и текст рассуждения,
    после — свёрнутое «💭 Рассуждала N с»; рассуждение — только текстом (HTML модели не исполняется); перезагрузка —
    то же из базы, кнопка нажата; у фиксированного режима рассуждения переключатель виден и недоступен."""
    import state
    live.add_user("thinker")
    live.gw.chat_script = [{"reasoning": ["Считаю ", "<img src=x onerror=alert(1)>"], "text": ["410"]}]
    live.gw.think_hold = lambda: state.DB.execute("SELECT 1 FROM chats WHERE title = 'увидела'").fetchone() is None
    two_models = f"""(async () => {{ const m = {API};
      const chat = (await m.api('GET', '/api/sections')).sections.find(x => x.id === 'chat');
      const link = chat.links.find(l => l.connection.kind === 'srvllm');
      await m.api('PUT', '/api/sections/chat/links/' + link.connection.id, {{ models: ['local-gemma-abl', 'gemma4-abl'] }});
      return true; }})()"""
    toggle = (f"[{THINK_TOGGLE}.hidden, {THINK_TOGGLE}.disabled, "
              f"{THINK_TOGGLE}.getAttribute('aria-pressed'), {THINK_TOGGLE}.textContent.trim()]")
    done = (f"[{LAST_ANSWER}.querySelector('.md').textContent.trim(), {LAST_ANSWER}.querySelector('details.think').open,"
            f" {LAST_ANSWER}.querySelector('details.think summary').textContent,"
            f" {LAST_ANSWER}.querySelector('details.think .think-text').textContent,"
            f" document.querySelectorAll('#messages img').length]")
    try:
        r = browser.drive(live.url + "/", [*signin("thinker"), ("wait", READY), add_gateway(),
            ("eval", "exa", EXA_KEY_SET), ("eval", "models", two_models),
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("wait", "document.querySelector('#model-chip .chip-name').textContent === 'local-gemma-abl'"),
            ("wait", f"{THINK_TOGGLE} && !{THINK_TOGGLE}.hidden"),
            ("eval", "before", toggle),
            ("click", "#think-toggle"), ("wait", f"{THINK_TOGGLE}.getAttribute('aria-pressed') === 'false'"),
            ("click", "#think-toggle"), ("wait", f"{THINK_TOGGLE}.getAttribute('aria-pressed') === 'true'"),
            ("click", "#web-toggle"), ("wait", f"{WEB_TOGGLE}.getAttribute('aria-pressed') === 'true'"),
            ("eval", "note", "document.querySelector('#web-note').textContent"),
            ("type", "#chat-input", "Сколько будет 17×23?"), ("press", "Enter"),
            ("wait", f"{LAST_ANSWER}?.querySelector('.think.busy .think-text')?.textContent === 'Считаю '"),
            ("eval", "busy", f"{LAST_ANSWER}.querySelector('.think.busy').textContent"),
            ("eval", "seen", SEEN),
            ("wait", f"{ANSWERED} && {LAST_ANSWER}.querySelector('details.think')"),
            ("eval", "done", done),
            ("eval", "saved", f"""(async () => {{ const m = {API};
              const c = await m.api('GET', '/api/chats/' + location.hash.split('/')[2]);
              return [c.chat.thinking, c.messages.at(-1).reasoning, c.messages.at(-1).reasoning_sec]; }})()"""),
            ("eval", "reload", "location.reload()"),
            ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
            ("wait", f"document.querySelectorAll('#messages .msg').length === 2 && {THINK_TOGGLE} && !{THINK_TOGGLE}.hidden"),
            ("eval", "kept", f"[{toggle}, {done}]"),
            ("click", "#model-chip"),
            ("wait", "document.querySelector('.model-option[data-model=\"gemma4-abl\"]')"),
            ("click", ".model-option[data-model=\"gemma4-abl\"]"),
            ("wait", "document.querySelector('#model-chip .chip-name').textContent === 'gemma4-abl'"),
            ("wait", f"{THINK_TOGGLE}.getClientRects().length > 0"),
            ("eval", "cloud_toggle", toggle),
            ("eval", "cloud_model", f"""(async () => {{
              const {{chat}} = await {API}.api('GET', '/api/chats/' + location.hash.split('/')[2]);
              return [chat.model, chat.thinking_ok]; }})()"""),
            ("eval", "cloud", "document.querySelector('#web-note').textContent")])
    finally:
        live.gw.think_hold = False
        live.gw.chat_script = []
    assert not r.get("failed"), r
    v = r["values"]
    assert v["before"] == [False, False, "true", "Рассуждение"]
    assert v["note"] == "С рассуждением модель реже ищет в интернете"
    assert v["busy"].startswith("Думает… ") and v["busy"].endswith(" сСчитаю "), v["busy"]
    img = "Считаю <img src=x onerror=alert(1)>"
    # секунды сразу после ответа — те, что записал сервер (событие `done`), а не часы страницы
    sec = max(1, math.floor(v["saved"][2] + 0.5))
    assert v["done"] == ["410", False, f"💭 Рассуждала {sec} с", img, 0]
    assert v["saved"][:2] == [True, img]
    assert v["kept"] == [v["before"], v["done"]]
    assert v["cloud_model"] == ["gemma4-abl", False]
    assert v["cloud_toggle"] == [False, True, "true", "Рассуждение"]
    assert v["cloud"] == v["note"]
    assert live.gw.chat_requests[-1]["chat_template_kwargs"] == {"enable_thinking": True}
    assert not problems(r), problems(r)


def test_chat_reasoning_and_internet_show_one_spinner_at_a_time(browser, live, monkeypatch):
    """Ревью партии, пункт 1: «Интернет» и «Рассуждение» вместе. Пока идут субтитры — крутится только плашка, а
    рассуждение первого круга уже «Рассуждала»; модель снова думает во втором круге — крутится только «Думает…»,
    плашка — итог вызовов без крутилки."""
    import state
    import web
    from test_web import CANON, FakeYtDlp
    fake = FakeYtDlp()

    def titled(title):
        return state.DB.execute("SELECT 1 FROM chats WHERE title = ?", (title,)).fetchone() is not None

    async def held(argv, timeout):                       # субтитры «идут», пока страница их не увидела
        while not titled("субтитры"):
            await asyncio.sleep(0.01)
        return await fake(argv, timeout)

    monkeypatch.setattr(web, "RUN", held)
    live.add_user("both")
    start = len(live.gw.chat_requests)
    live.gw.chat_script = [{"reasoning": ["Надо посмотреть ролик."],
                            "tool_calls": [("youtube_subtitles", json.dumps({"url": CANON}))]},
                           {"reasoning": ["Смотрю субтитры."], "text": ["Ролик о Python."]}]
    # второй круг думает, пока страница его не увидела
    live.gw.think_hold = lambda: len(live.gw.chat_requests) > start + 1 and not titled("думает")
    mark = f"""(async () => {{ await {API}.api('PATCH', '/api/chats/' + location.hash.split('/')[2],
      {{ title: '%s' }}); return true; }})()"""
    shown = (f"[{LAST_ANSWER}.querySelector('.web-badge').className, {LAST_ANSWER}.querySelector('.web-badge').textContent,"
             f" !!{LAST_ANSWER}.querySelector('.think.busy'),"
             f" {LAST_ANSWER}.querySelector('details.think summary')?.textContent || ''] ")
    try:
        r = browser.drive(live.url + "/", [*signin("both"), ("wait", READY), add_gateway(),
            ("eval", "exa", EXA_KEY_SET), *go("settings"), ("wait", "document.querySelector('.settings-nav')"),
            *open_new_chat(),
            ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
            ("wait", f"{THINK_TOGGLE} && !{THINK_TOGGLE}.hidden && {WEB_TOGGLE} && !{WEB_TOGGLE}.disabled"),
            ("wait", f"{THINK_TOGGLE}.getAttribute('aria-pressed') === 'true'"),
            ("click", "#web-toggle"), ("wait", f"{WEB_TOGGLE}.getAttribute('aria-pressed') === 'true'"),
            ("type", "#chat-input", f"Перескажи ролик {CANON}"), ("press", "Enter"),    # ролик — только из переписки
            ("wait", f"{LAST_ANSWER}?.querySelector('.web-badge.busy')?.textContent.startsWith('▶ Субтитры:')"),
            ("eval", "tool", shown),
            ("eval", "seen1", mark % "субтитры"),
            ("wait", f"{LAST_ANSWER}.querySelector('.think.busy .think-text')?.textContent.includes('Смотрю субтитры.')"),
            ("eval", "think", shown),
            ("eval", "seen2", mark % "думает"),
            ("wait", f"{ANSWERED} && {LAST_ANSWER}.querySelector('details.think')"),
            ("eval", "done", f"{LAST_ANSWER}.querySelector('.md').textContent.trim()")])
    finally:
        live.gw.think_hold = False
        live.gw.chat_script = []
    assert not r.get("failed"), r
    v = r["values"]
    assert v["tool"][0] == "web-badge busy" and v["tool"][1].startswith("▶ Субтитры: ") and v["tool"][2] is False
    assert v["tool"][3].startswith("💭 Рассуждала "), v["tool"]
    assert v["think"] == ["web-badge", "▶ YouTube: 1 ролик", True, ""], v["think"]
    assert v["done"] == "Ролик о Python."
    assert not problems(r), problems(r)


def test_chat_thinking_without_text_while_the_switch_is_off(browser, live):
    """Ревью партии, пункт 6: кнопка «Рассуждение» выключена — пока модель думает, «Думает… N с» с крутилкой и
    без текста; первое слово ответа строку убирает, «Рассуждала» нет (рассуждение не хранится)."""
    import state
    live.add_user("dreamer")
    live.gw.chat_script = [{"reasoning": ["thought"], "text": ["Ок."]}]
    live.gw.think_hold = lambda: state.DB.execute("SELECT 1 FROM chats WHERE title = 'думает молча'").fetchone() is None
    busy = (f"[{LAST_ANSWER}.querySelector('.think.busy .think-sec').textContent,"
            f" {LAST_ANSWER}.querySelector('.think.busy .think-text').textContent,"
            f" !!{LAST_ANSWER}.querySelector('.think.busy .spin')]")
    try:
        r = browser.drive(live.url + "/", [*signin("dreamer"), ("wait", READY), add_gateway(),
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
            ("wait", f"{THINK_TOGGLE} && !{THINK_TOGGLE}.hidden && {THINK_TOGGLE}.getAttribute('aria-pressed') === 'true'"),
            ("click", "#think-toggle"), ("wait", f"{THINK_TOGGLE}.getAttribute('aria-pressed') === 'false'"),
            ("type", "#chat-input", "Привет"), ("press", "Enter"),
            ("wait", f"{LAST_ANSWER}?.querySelector('.think.busy .think-sec')?.textContent.startsWith('Думает… ')"),
            ("eval", "busy", busy),
            ("eval", "seen", MARK % "думает молча"),
            ("wait", ANSWERED),
            ("eval", "done", f"[{LAST_ANSWER}.querySelector('.md').textContent.trim(),"
                             f" {LAST_ANSWER}.querySelector('.think-box').childElementCount]")])
    finally:
        live.gw.think_hold = False
        live.gw.chat_script = []
    assert not r.get("failed"), r
    v = r["values"]
    assert re.fullmatch(r"Думает… \d+ с", v["busy"][0]) and v["busy"][1:] == ["", True], v["busy"]
    assert v["done"] == ["Ок.", 0]
    assert live.gw.chat_requests[-1]["chat_template_kwargs"] == {"enable_thinking": False}
    assert not problems(r), problems(r)


def test_chat_thinking_text_opens_from_the_keyboard_and_stays_open(browser, live):
    """Ревью партии, пункты 4 и 5: бегущий текст рассуждения раскрывается с клавиатуры (Enter), подпись и
    aria-expanded меняются; раскрытое остаётся раскрытым, пока модель пишет текст и снова думает, и в свёрнутом
    «Рассуждала»; второй отрезок рассуждения — через пустую строку."""
    import state
    live.add_user("opener")
    live.gw.chat_script = [{"reasoning": ["Считаю."], "text": ["410"],
                            "then": {"reasoning": ["Проверяю."], "text": [" — верно."]}}]
    live.gw.think_hold = lambda: state.DB.execute("SELECT 1 FROM chats WHERE title = 'раскрыла'").fetchone() is None
    run = f"{LAST_ANSWER}.querySelector('.think.busy .think-text')"
    attrs = (f"[{run}.getAttribute('role'), {run}.tabIndex, {run}.getAttribute('aria-expanded'), {run}.title,"
             f" {run}.classList.contains('open')]")
    done = (f"[{LAST_ANSWER}.querySelector('details.think').open,"
            f" {LAST_ANSWER}.querySelector('details.think .think-text').textContent,"
            f" {LAST_ANSWER}.querySelector('.md').textContent.trim()]")
    try:
        r = browser.drive(live.url + "/", [*signin("opener"), ("wait", READY), add_gateway(),
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
            ("wait", f"{THINK_TOGGLE} && !{THINK_TOGGLE}.hidden && {THINK_TOGGLE}.getAttribute('aria-pressed') === 'true'"),
            ("type", "#chat-input", "Сколько будет 17×23?"), ("press", "Enter"),
            ("wait", f"{LAST_ANSWER}?.querySelector('.think.busy .think-text')?.textContent === 'Считаю.'"),
            ("eval", "closed", attrs),
            ("eval", "focus", f"{run}.focus(), document.activeElement === {run}"),
            ("press", "Enter"),
            ("wait", f"{run}.classList.contains('open')"),
            ("eval", "opened", attrs),
            ("eval", "seen", MARK % "раскрыла"),
            ("wait", f"{ANSWERED} && {LAST_ANSWER}.querySelector('details.think')"),
            ("eval", "done", done)])
    finally:
        live.gw.think_hold = False
        live.gw.chat_script = []
    assert not r.get("failed"), r
    v = r["values"]
    assert v["focus"] is True
    assert v["closed"] == ["button", 0, "false", "Показать целиком", False]
    assert v["opened"] == ["button", 0, "true", "Свернуть", True]
    assert v["done"] == [True, "Считаю.\n\nПроверяю.", "410 — верно."]
    assert not problems(r), problems(r)


def test_chat_internet_remains_available_after_removing_the_exa_key(browser, live):
    live.add_user("nokey")
    state = (f"[{WEB_TOGGLE}.hidden, {WEB_TOGGLE}.disabled, {WEB_TOGGLE}.getAttribute('aria-pressed'),"
             f" {WEB_TOGGLE}.title, document.querySelector('#web-note').textContent]")
    enabled = f"{WEB_TOGGLE} && !{WEB_TOGGLE}.hidden && !{WEB_TOGGLE}.disabled"
    put_key = f"(async () => {{ await {API}.api('PUT', '/api/me/exa-key', {{ key: 'exa-test-key' }}); return true; }})()"
    r = browser.drive(live.url + "/", [*signin("nokey"), ("wait", READY), add_gateway(),
        *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
        ("wait", "document.querySelector('#model-chip').textContent.includes('local-gemma-abl')"),
        ("wait", f"{WEB_TOGGLE} && !{WEB_TOGGLE}.hidden"),
        ("eval", "nokey", state),
        ("eval", "put", put_key),                                   # профиль вкладки ещё без ключа
        ("eval", "back", "document.dispatchEvent(new Event('visibilitychange')), true"),
        ("wait", enabled), ("eval", "returned", state),
        ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {READY}"),
        ("wait", "document.querySelector('#model-chip')?.textContent.includes('local-gemma-abl')"),
        ("wait", enabled), ("eval", "reloaded", state),
        ("eval", "open", f"""(async () => {{ const m = {API};
          location.hash = '#/chat/' + (await m.api('POST', '/api/chats', {{}})).id; return true; }})()"""),
        ("wait", f"/^#\\/chat\\/./.test(location.hash) && {enabled}"),
        ("eval", "drop", f"(async () => {{ await {API}.api('DELETE', '/api/me/exa-key'); return true; }})()"),
        ("click", "#web-toggle"),
        ("wait", f"{WEB_TOGGLE}.getAttribute('aria-pressed') === 'true'"),
        ("eval", "enabled", state)], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    title = "Интернет: поиск DDGS, страницы и субтитры YouTube"
    assert v["nokey"] == v["returned"] == v["reloaded"] == [False, False, "false", title, ""]
    assert v["enabled"][:4] == [False, False, "true", title]
    assert not problems(r), problems(r)


def test_chat_context_refusal_keeps_the_text_and_the_attachments(browser, live):
    """Сообщение больше контекста модели — 413 до записи хода: текст и вложение остаются в поле. Большой документ модель
    получает выдержками знаний (test_chat.py), поэтому отказ вызывает длинный текст к модели с контекстом 8 тыс."""
    login = "ctx-refusal"
    live.add_user(login)
    tiny = f"""(async () => {{ const m = {API};
      const chat = (await m.api('GET', '/api/sections')).sections.find(x => x.id === 'chat');
      const link = chat.links.find(l => l.connection.kind === 'srvllm');
      await m.api('PUT', '/api/sections/chat/links/' + link.connection.id, {{ models: ['tiny'] }});
      return true; }})()"""
    text = "Перескажи " + "а" * 30_000                                  # ≈ 10 тыс. токенов
    model = {"id": "tiny", "context_length": 8192}
    live.gw.models.append(model)
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_gateway(), ("eval", "tiny", tiny),
            # чат читает разделы заново, уже с отмеченной tiny
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("wait", "document.querySelector('#model-chip').textContent.includes('tiny')"),
            attach("[new File(['Глава первая.'], 'том.txt', { type: 'text/plain' })]"),
            ("type", "#chat-input", text), ("click", "#send"),
            ("wait", "document.querySelector('#chat-error').textContent.length > 0"),
            ("eval", "error", "document.querySelector('#chat-error').textContent"),
            ("eval", "kept", "[document.querySelector('#chat-input').value,"
                             " document.querySelectorAll('#composer .att-chip').length,"
                             " document.querySelectorAll('#messages .msg').length]"),
            ("eval", "ready", "!document.querySelector('#send').hidden && !document.querySelector('#send').disabled"),
            # загруженное, но не отправленное вложение крестик убирает и с сервера
            ("click", "#composer .att-remove"), ("wait", "!document.querySelector('#composer .att-chip')"),
            ("idle",)])
    finally:
        live.gw.models.remove(model)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["error"].startswith("Не помещается в контекст модели")
    assert v["kept"] == [text, 1, 0] and v["ready"]
    assert any(re.fullmatch(r"DELETE /api/attachments/[0-9a-f]{32}", s) for s in r["sent"]), r["sent"]
    assert not known_refusals(problems(r), 413), problems(r)


def test_direct_cloud_chat_saves_the_answer(browser, live):
    abandoned = abandoned_answer(live, live.add_user("clouder"))
    # подключение появилось после входа: раздел чата открывается заново, уже не подсказкой
    steps = [*signin("clouder"), ("wait", READY), add_cloud(live.cloud), *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
        ("click", "#model-chip"),
        ("wait", "document.querySelector('.model-option[data-model=\"cloud-chat\"]')"),
        ("click", ".model-option[data-model=\"cloud-chat\"]"),
        ("wait", "document.querySelector('#model-chip').textContent.includes('cloud-chat')"),
        ("eval", "conn", "document.querySelector('.chat-conn').textContent"),
        ("type", "#chat-input", "Ты здесь?"), ("press", "Enter"),
        ("wait", ANSWERED),
        ("eval", "answer", f"{LAST_ANSWER}.querySelector('.md').textContent.trim()"),
        ("eval", "saved", SAVED),
        ("eval", "model", f"""(async () => {{ const m = {API};
          return (await m.api('GET', '/api/chats/' + location.hash.split('/')[2])).chat.model; }})()"""),
        # ответ, который читает другая вкладка (ход — через API, признак жизни свежий), — идущий:
        # без «Ответить заново»; вкладка его сохранила — диалог перечитывается сам
        ("eval", "other", f"""(async () => {{ const m = {API};
          const c = await m.api('POST', '/api/chats', {{}});
          const t = await m.api('POST', '/api/chats/' + c.id + '/turns', {{ text: 'из другой вкладки' }});
          location.hash = '#/chat/' + c.id; return [c.id, t.assistant_message_id]; }})()"""),
        ("wait", f"{LAST_ANSWER}?.querySelector('.msg-meta').textContent === 'ответ идёт в другой вкладке…'"),
        ("eval", "otherActions", f"{LAST_ANSWER}.querySelectorAll('.msg-actions button').length"),
        ("eval", "put", f"""(async () => {{ const m = {API}; const id = location.hash.split('/')[2];
          const last = (await m.api('GET', '/api/chats/' + id)).messages.at(-1);
          await m.api('PUT', '/api/chats/' + id + '/messages/' + last.id, {{ content: 'Готово в другой вкладке', status: 'done' }});
          return true; }})()"""),
        ("wait", f"{LAST_ANSWER}?.querySelector('.md').textContent.trim() === 'Готово в другой вкладке'"
                 f" && {LAST_ANSWER}.querySelector('.msg-retry')"),
        # ответ, который никто не дочитал (вкладку закрыли, признака жизни нет), — «прервано»
        ("eval", "left", f"location.hash = '#/chat/{abandoned}'"),
        ("wait", f"{LAST_ANSWER}?.querySelector('.msg-meta').textContent === 'прервано'"),
        ("eval", "leftRetry", f"!!{LAST_ANSWER}.querySelector('.msg-retry')"),
        ("eval", "free", "!document.querySelector('#send').hidden")]
    r = browser.drive(live.url + "/", steps)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["conn"] == "Облако" and v["answer"] == "Облако на связи." and v["model"] == "cloud-chat"
    assert v["saved"] == ["assistant", "done", "Облако на связи."] and v["free"]
    assert v["otherActions"] == 0 and v["leftRetry"]
    assert live.cloud.chat_requests[-1]["model"] == "cloud-chat"
    assert live.cloud.chat_requests[-1]["messages"][1:] == [{"role": "user", "content": "Ты здесь?"}]
    assert live.cloud.chat_auth[-1] == f"Bearer {live.cloud.TOKEN}"
    assert not problems(r), problems(r)


def test_direct_error_words_survive_reopening_and_deleted_connection_is_named(browser, live):
    """Ответ из браузера с ошибкой сервиса (401) хранит её слова: в другом диалоге и обратно они те же. Удаление
    подключения называет его диалоги, а чип диалога потом — «подключение удалено — выберите модель»."""
    live.add_user("errwords")
    panel = ".section-panel[data-section=chat]"
    meta = f"{LAST_ANSWER}?.querySelector('.msg-meta.error')?.textContent || ''"
    cloud = add_cloud(live.cloud, "Облако")           # подключение — с прежним ключом
    live.cloud.TOKEN = "rotated-key"                  # а сервис его больше не принимает
    try:
        r = browser.drive(live.url + "/", [*signin("errwords"), ("wait", READY), cloud,
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("click", "#model-chip"), ("wait", "document.querySelector('.model-option[data-model=\"cloud-chat\"]')"),
            ("click", ".model-option[data-model=\"cloud-chat\"]"),
            ("type", "#chat-input", "Ты здесь?"), ("press", "Enter"),
            ("wait", f"({meta}).includes('401')"),
            ("eval", "cid", "sessionStorage.cid = location.hash.split('/')[2]"),
            *open_new_chat(), ("eval", "back", "location.hash = '#/chat/' + sessionStorage.cid"),
            ("wait", f"({meta}).includes('401')"),
            ("eval", "words", meta),
            *go("settings/chat"), ("wait", f"document.querySelector('{panel} .link-menu')"),
            ("click", f"{panel} .link-menu"), ("click", f"{panel} .link-delete"), ("wait", is_open("#conn-delete-dialog")),
            ("wait", "document.querySelector('#conn-delete-chats').textContent"),
            ("eval", "chats", "document.querySelector('#conn-delete-chats').textContent"),
            ("click", "#conn-delete-confirm"), ("wait", f"!{is_open('#conn-delete-dialog')}"),
            ("eval", "again", "location.hash = '#/chat/' + sessionStorage.cid"),
            ("wait", "document.querySelector('#model-chip .chip-name').textContent.includes('удалено')"),
            ("eval", "chip", "document.querySelector('#model-chip .chip-name').textContent"),
            ("eval", "off", "document.querySelector('#model-chip').classList.contains('off')")])
    finally:
        del live.cloud.TOKEN
    assert not r.get("failed"), r
    v = r["values"]
    assert v["words"].startswith("Сервис ответил ошибкой (401): Incorrect API key"), v
    assert v["chats"].startswith("Диалогов на этом подключении: 1."), v
    assert v["chip"] == "подключение удалено — выберите модель" and v["off"] is True
    assert not known_refusals(problems(r), 401), problems(r)


def test_chats_move_to_another_model_from_delete_dialog_and_orphan_chip(browser, live):
    """02:I9: окно удаления подключения переводит его диалоги на выбранную модель; диалоги удалённого без перевода —
    после выбора модели в одном чип предлагает перевести остальные разом."""
    live.add_user("mover")
    panel = ".section-panel[data-section=chat]"

    def conn_of(key):
        return (f"(async () => {{ const m = {API};"
                f" return (await m.api('GET', '/api/chats/' + sessionStorage.{key})).chat.connection_id; }})()")
    setup = ("eval", "setup", f"""(async () => {{ const m = {API}; const ids = [];
      for (const name of ['Облако 1', 'Облако 2', 'Облако 3']) {{
        const c = await m.api('POST', '/api/connections', {{ name, kind: 'openai', base_url: {live.cloud.base_url!r},
          token: {live.cloud.TOKEN!r}, sections: ['chat'] }});
        await m.api('PUT', '/api/sections/chat/links/' + c.id, {{ models: ['cloud-chat'] }}); ids.push(c.id); }}
      [sessionStorage.c1, sessionStorage.c2, sessionStorage.c3] = ids;
      for (const key of ['a', 'b']) sessionStorage[key] = (await m.api('POST', '/api/chats', {{ connection_id: ids[0], model: 'cloud-chat' }})).id;
      await m.loadMe(); return ids; }})()""")

    def remove(key, value):
        return [*go("settings/chat"), ("wait", f"document.querySelector('{panel} li.link[data-conn=\"' + sessionStorage.{key} + '\"] .link-menu')"),
                ("eval", "menu", f"document.querySelector('{panel} li.link[data-conn=\"' + sessionStorage.{key} + '\"] .link-menu').click()"),
                ("eval", "del", f"document.querySelector('{panel} li.link[data-conn=\"' + sessionStorage.{key} + '\"] .link-delete').click()"),
                ("wait", is_open("#conn-delete-dialog")),
                ("wait", "!document.querySelector('#conn-delete-move').closest('[hidden]')"),
                ("eval", f"options_{key}", "document.querySelector('#conn-delete-move').options.length"),
                ("eval", "pick", f"document.querySelector('#conn-delete-move').value = {value}"),
                ("click", "#conn-delete-confirm"), ("wait", f"!{is_open('#conn-delete-dialog')}")]

    r = browser.drive(live.url + "/", [*signin("mover"), ("wait", READY), setup,
        *remove("c1", "sessionStorage.c2 + ':cloud-chat'"),
        ("eval", "moved", conn_of("a")),
        *remove("c2", "''"),
        ("eval", "open", "location.hash = '#/chat/' + sessionStorage.a"),
        ("wait", "document.querySelector('#model-chip .chip-name').textContent.includes('удалено')"),
        ("click", "#model-chip"), ("wait", "document.querySelector('.model-option[data-model=\"cloud-chat\"]')"),
        ("click", ".model-option[data-model=\"cloud-chat\"]"),
        ("wait", "!document.querySelector('#chat-move').hidden"),
        ("eval", "offer", "document.querySelector('#chat-move').textContent"),
        ("click", "#chat-move-go"),
        ("wait", "document.querySelector('#chat-move').textContent.startsWith('Переведено')"),
        ("eval", "done", "document.querySelector('#chat-move').textContent"),
        ("eval", "b", conn_of("b")),
        ("eval", "c3", "Number(sessionStorage.c3)")])
    assert not r.get("failed"), r
    v = r["values"]
    c1, c2, c3 = v["setup"]
    assert v["options_c1"] == 3 and v["options_c2"] == 2           # «не переводить» и модели остальных подключений
    assert v["moved"] == c2 and v["b"] == c3 == v["c3"]
    assert v["offer"].startswith("Ещё диалогов на прежнем подключении: 1 — перевести их на «cloud-chat»?"), v
    assert v["done"] == "Переведено диалогов: 1", v
    assert not problems(r), problems(r)


def test_direct_token_goes_only_to_its_address(browser, live):
    """B1-I1/M10: токен прямого подключения — ни в хранилищах, ни в DOM; после смены адреса
    подключения (другая вкладка, администратор) прежний токен новому адресу не уходит — ни из
    чата (свежий токен на каждый ход), ни из профиля (список подключений на экране устарел)."""
    from fakes import FakeCloud
    live.add_user("tokens")
    second = FakeCloud()
    second.TOKEN = "second-key"
    second.chat_reply = ["Второе ", "облако."]
    first_chats, first_models = len(live.cloud.chat_auth), len(live.cloud.models_auth)
    names = [live.cloud.TOKEN, second.TOKEN]
    try:
        r = browser.drive(live.url + "/", [*signin("tokens"), ("wait", READY),
            ("eval", "made", f"""(async () => {{ const m = {API};
              const c = await m.api('POST', '/api/connections', {{ name: 'Облако', kind: 'openai',
                base_url: {live.cloud.base_url!r}, token: {live.cloud.TOKEN!r}, sections: ['chat'] }});
              await m.api('PUT', '/api/sections/chat/links/' + c.id, {{ models: ['cloud-chat'] }});
              await m.loadMe(); window.connId = c.id; return true; }})()"""),
            *go("settings/chat"), ("wait", "document.querySelector('.link')"), *open_new_chat(),
            ("type", "#chat-input", "первый"), ("press", "Enter"), ("wait", ANSWERED),
            ("eval", "firstAnswer", f"{LAST_ANSWER}.querySelector('.md').textContent.trim()"),
            ("eval", "traces1", f"({TOKEN_TRACES})({names!r})"),
            # настройки открыты со старым списком; подключение тем временем переехало (другая вкладка)
            *go("settings/chat"), ("wait", "document.querySelector('.link .link-refresh')"),
            ("eval", "moved", f"""(async () => {{ const m = {API};
              const c = await m.api('PATCH', '/api/connections/' + window.connId,
                {{ base_url: {second.base_url!r}, token: {second.TOKEN!r} }});
              return c.base_url; }})()"""),
            ("click", ".link .link-refresh"),
            ("wait", "/^Найдено моделей|\\(\\d{3}\\)/.test(document.querySelector('.section-status').textContent)"),
            ("eval", "models", "document.querySelector('.section-status').textContent"),
            *open_new_chat(),
            ("type", "#chat-input", "второй"), ("press", "Enter"), ("wait", ANSWERED),
            ("eval", "secondAnswer", f"[{LAST_ANSWER}.querySelector('.md').textContent.trim(),"
                                     f" {LAST_ANSWER}.querySelector('.msg-meta').textContent]"),
            ("eval", "traces2", f"({TOKEN_TRACES})({names!r})")])
    finally:
        second.stop()
    assert not r.get("failed"), r
    v = r["values"]
    assert v["firstAnswer"] == "Облако на связи." and v["moved"] == second.base_url
    assert v["traces1"] == [] and v["traces2"] == []
    assert v["models"] == "Найдено моделей: 1"
    assert v["secondAnswer"] == ["Второе облако.", ""]
    assert live.cloud.chat_auth[first_chats:] == [f"Bearer {live.cloud.TOKEN}"]
    assert live.cloud.models_auth[first_models:] == []
    assert second.chat_auth == [f"Bearer {second.TOKEN}"] and second.models_auth == [f"Bearer {second.TOKEN}"]
    assert not problems(r), problems(r)


def test_stop_keeps_partial_answer(browser, live):
    live.gw.chat_hold = True
    try:
        r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(),
            ("type", "#chat-input", "Расскажи длинно"), ("press", "Enter"),
            ("wait", f"{LAST_ANSWER}?.querySelector('.md').textContent.trim() === 'Здрав'"
                     " && !document.querySelector('#stop').hidden"),
            ("click", "#stop"),
            ("wait", ANSWERED),
            ("eval", "meta", f"{LAST_ANSWER}.querySelector('.msg-meta').textContent"),
            ("eval", "saved", SAVED)])
    finally:
        live.gw.chat_hold = False
    assert not r.get("failed"), r
    assert r["values"]["meta"] == "остановлено"
    assert r["values"]["saved"] == ["assistant", "stopped", "Здрав"]
    assert "POST /api/chats/" in " ".join(r["sent"]) and any(s.endswith("/stop") for s in r["sent"])
    assert not problems(r), problems(r)


def test_direct_stop_aborts_and_saves_the_partial_answer(browser, live):
    live.add_user("cloudstop")
    live.cloud.chunk_pause = 3                     # после первого куска сервис «думает»
    try:
        r = browser.drive(live.url + "/", [*signin("cloudstop"), ("wait", READY), add_cloud(live.cloud), *go("settings"), ("wait", "document.querySelector('.settings-nav')"),
            *open_new_chat(),
            ("type", "#chat-input", "Подумай"), ("press", "Enter"),
            ("wait", f"{LAST_ANSWER}?.querySelector('.md').textContent.trim() === 'Облако'"),
            ("click", "#stop"),
            ("wait", ANSWERED),
            ("eval", "meta", f"{LAST_ANSWER}.querySelector('.msg-meta').textContent"),
            ("eval", "saved", SAVED)])
    finally:
        live.cloud.chunk_pause = 0.05
    assert not r.get("failed"), r
    assert r["values"]["meta"] == "остановлено"
    assert r["values"]["saved"] == ["assistant", "stopped", "Облако "]
    assert not any(s.endswith("/stop") for s in r["sent"])     # прямое — обрыв в браузере, не POST /stop
    assert not problems(r), problems(r)


@pytest.mark.parametrize(("ending", "message"), [
    pytest.param(None, "Модель оборвала ответ: поток кончился без признака конца", id="eof"),
    pytest.param("abort", "Модель оборвала ответ", id="abort"),
    pytest.param("length", "Ответ обрезан пределом длины модели", id="length"),
])
def test_direct_stream_interruption_preserves_the_partial_answer(browser, live, ending, message):
    """Прямое подключение сохраняет прочитанное с ошибкой при обрыве потока, отмене моделью или пределе длины."""
    import chat
    login = f"cloudcut-{ending or 'eof'}"
    live.add_user(login)
    live.cloud.chat_ending = ending
    try:
        r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), add_cloud(live.cloud),
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("type", "#chat-input", "Скажи"), ("press", "Enter"), ("wait", ANSWERED),
            ("eval", "meta", f"{LAST_ANSWER}.querySelector('.msg-meta').textContent"), ("eval", "saved", SAVED)])
    finally:
        live.cloud.chat_ending = "stop"
    assert not r.get("failed"), r
    assert not problems(r), problems(r)
    expected = "Облако на связи." + (chat.CUT_LENGTH if ending == "length" else "")
    assert r["values"]["meta"] == message
    assert r["values"]["saved"] == ["assistant", "error", expected]


def test_direct_answer_longer_than_the_limit_is_saved_cut(browser, live):
    """Ответ прямого подключения длиннее ANSWER_MAX — как у сервера: обрезан с пометкой и сохранён
    ошибкой, а не потерян отказом PUT (422). Край среза — посреди эмодзи: половину пары (одиночный
    суррогат) PUT не принял бы, она отрезается целиком."""
    import chat
    live.add_user("cloudbig")
    saved, live.cloud.chat_reply = live.cloud.chat_reply, ["x" * 700_000] * 2 + ["x" * 599_999 + "😀" * 3, "лишнее"]
    measured = f"""(async () => {{ const m = {API}; const id = location.hash.split('/')[2];
      const last = (await m.api('GET', '/api/chats/' + id)).messages.at(-1);
      return [last.status, last.content.length, last.content.slice(-60)]; }})()"""
    try:
        r = browser.drive(live.url + "/", [*signin("cloudbig"), ("wait", READY), add_cloud(live.cloud),
            *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
            ("type", "#chat-input", "Много"), ("press", "Enter"), ("wait", ANSWERED),
            ("eval", "meta", f"{LAST_ANSWER}.querySelector('.msg-meta').textContent"),
            ("eval", "saved", measured)], timeout=40000)
    finally:
        live.cloud.chat_reply = saved
    assert not r.get("failed"), r
    assert r["values"]["meta"] == "Ответ слишком длинный — обрезан"
    assert r["values"]["saved"] == ["error", chat.ANSWER_MAX - 1 + len(chat.CUT_SIZE), ("x" * 60 + chat.CUT_SIZE)[-60:]]
    assert not problems(r), problems(r)


def test_direct_answer_that_was_not_saved_says_so(browser, live):
    """Прямое подключение: PUT готового ответа отказал — под ответом «Ответ не сохранился: …», а не пусто."""
    live.add_user("cloudput")
    r = browser.drive(live.url + "/", [*signin("cloudput"), ("wait", READY), add_cloud(live.cloud),
        *go("settings"), ("wait", "document.querySelector('.settings-nav')"), *open_new_chat(),
        ("eval", "refuse", REFUSE_PUT), ("type", "#chat-input", "Скажи"), ("press", "Enter"), ("wait", ANSWERED),
        ("eval", "meta", f"[{LAST_ANSWER}.querySelector('.md').textContent.trim(),"
                         f" {LAST_ANSWER}.querySelector('.msg-meta').textContent]")])
    assert not r.get("failed"), r
    assert r["values"]["meta"] == ["Облако на связи.", "Ответ не сохранился: Ответ не принят"]
    assert not problems(r), problems(r)


def test_chat_toolbar_renames_and_deletes(browser, live):
    item = "document.querySelector('.chat-item[data-id=\"' + window.made + '\"]')"
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY),
        ("eval", "made", f"""(async () => {{ const m = {API};
          const c = await m.api('POST', '/api/chats', {{}});
          window.made = c.id; location.hash = '#/chat/' + c.id; return true; }})()"""),
        ("wait", f"{item}?.querySelector('[aria-current=page]') && document.querySelector('#chat-title-actions:not([hidden])')"),
        ("click", "#chat-title-actions"), ("click", "#chat-title-rename"),
        ("wait", is_open("#rename-dialog")),
        set_value("#rename-dialog [name=title]", "Мой план"), ("click", "#rename-save"),
        ("wait", f"!{is_open('#rename-dialog')} && {item}?.querySelector('.chat-link-title').textContent === 'Мой план'"),
        ("click", "#chat-title-actions"), ("click", "#chat-title-delete"),
        ("wait", is_open("#chat-delete-dialog")),
        ("click", "#chat-delete-confirm"),
        ("wait", f"!{is_open('#chat-delete-dialog')} && !{item} && location.hash === '#/chat?history=1'"),
        ("eval", "gone", f"""(async () => {{ const m = {API};
          return !(await m.api('GET', '/api/chats')).items.some(c => c.id === window.made); }})()""")])
    assert not r.get("failed"), r
    assert r["values"]["gone"] is True
    assert not problems(r), problems(r)


def test_chat_link_loads_the_list_once(browser, live):
    """B1-M5: ссылка #/chat/<id> на свежий раздел — один GET /api/chats, а не два."""
    spy = """(() => { window.listGets = 0; const real = window.fetch;
      window.fetch = (url, opts = {}) => { if ((opts.method || 'GET') === 'GET' && String(url) === '/api/chats')
        window.listGets += 1; return real(url, opts); }; return true; })()"""
    r = browser.drive(live.url + "/", [*signin(), ("wait", READY),
        ("eval", "made", f"""(async () => {{ const m = {API};
          window.made = (await m.api('POST', '/api/chats', {{}})).id; return true; }})()"""),
        *go("settings"), ("wait", "document.querySelector('.settings-nav')"),
        ("eval", "spy", spy),
        ("eval", "open", "location.hash = '#/chat/' + window.made"),
        ("wait", "document.querySelector('.chat-item[data-id=\"' + window.made + '\"] [aria-current=page]')"),
        ("idle",),
        ("eval", "gets", "window.listGets")])
    assert not r.get("failed"), r
    assert r["values"]["gets"] == 1
    assert not problems(r), problems(r)


def test_markdown_code_has_copy_button(browser, live):
    saved = live.gw.chat_reply
    live.gw.chat_reply = CODE_REPLY
    try:
        r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(),
            ("type", "#chat-input", "Напиши функцию"), ("press", "Enter"),
            ("wait", ANSWERED),
            ("eval", "code", f"(() => {{ const a = {LAST_ANSWER};"
                             " return [a.querySelector('pre code').textContent, !!a.querySelector('pre code .hljs-keyword'),"
                             " a.querySelector('pre button.copy').textContent, a.querySelector('.md p').textContent]; })()")])
    finally:
        live.gw.chat_reply = saved
    assert not r.get("failed"), r
    assert r["values"]["code"] == ["def hello():\n    return 'привет'\n", True, "Копировать", "Вот код:"]
    assert not problems(r), problems(r)


def test_chat_layout_fits_390(browser, live):
    saved = live.gw.chat_reply
    live.gw.chat_reply = LONG_CODE
    panel = "document.querySelector('#chats').getBoundingClientRect()"
    try:
        r = browser.drive(live.url + "/", [*signin(), ("wait", READY), *open_new_chat(mobile=True),
            ("type", "#chat-input", "Длинная строка"), ("press", "Enter"),
            ("wait", ANSWERED),
            ("eval", "overflow", f"!({NO_OVERFLOW}) || document.querySelector('#view').scrollWidth"
                                 " > document.querySelector('#view').clientWidth"),
            # длинная строка кода прокручивается внутри блока (pre или его code), а не страница
            ("eval", "codeScrolls", "[...document.querySelectorAll('#messages pre, #messages pre code')]"
                                    ".some(e => e.scrollWidth > e.clientWidth)"),
            ("eval", "hidden", f"{panel}.right <= 0"),
            ("eval", "aboveTabs", "document.querySelector('#composer').getBoundingClientRect().bottom"
                                  " <= document.querySelector('#rail').getBoundingClientRect().top"),
            ("click", "#chats-toggle"),
            ("wait", f"{panel}.left === 0 && {panel}.right <= innerWidth"),
            ("click", "#chats .project-link"),
            ("wait", f"{panel}.right <= 0"),
            ("wait", "document.querySelector('.project-history .chat-item .chat-link')?.getClientRects().length || document.querySelector('#messages .msg.assistant')?.getClientRects().length"),
            ("eval", "history", "document.querySelector('.project-history .chat-item .chat-link')?.getClientRects().length ? document.querySelector('.project-history .chat-item .chat-link').click() : null"),
            ("wait", "document.querySelector('#messages .msg.assistant')?.getClientRects().length"),
            ("eval", "overflow2", f"!({NO_OVERFLOW})")], width=390, mobile=True)
    finally:
        live.gw.chat_reply = saved
    assert not r.get("failed"), r
    v = r["values"]
    assert not v["overflow"] and v["codeScrolls"] and v["hidden"] and v["aboveTabs"] and not v["overflow2"]
    assert not problems(r), problems(r)
