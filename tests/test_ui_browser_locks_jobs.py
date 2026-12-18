from test_ui_browser import (
    API, COUNTED_MIC, COUNT_CHALLENGES, COUNT_PINS, CURTAIN_OPEN, DOTS, EXHAUSTED, FAIL_GETS,
    FAIL_LOCK_STATE, FEED_READY, JOBS_PLACED, JOBS_POLLED, JOBS_ROWS, JOBS_SHEET_INSIDE, JOBS_STUB,
    KEY_NAMES, KICK, LOCK_NOTE, LOCK_OPEN, LOCK_PARTS, ME_STATUS, NEWEST_DONE, NOTIFY_INIT, NO_OVERFLOW,
    OPEN_BUTTON, PASSKEY_READY, PHONE, PIN_BLOCK, PIN_FIELDS, PIN_OK_OFF, PIN_SHOWN, READY,
    USE_PIN_SHOWN, VISIBILITY, add_gateway, base64, browser, cold_start_offline, go, hide, is_open,
    json, known_refusals, later, live, live_sql, lock_settings, locked_phone, make_images,
    notify_settings, other_tab, phone_with_key, phone_with_pin, photo_screen, picture_job, pin_locked,
    problems, put_audio, pytest, pytestmark, re, reload_page, remove_pin_after_a_wrong_one,
    server_lock_is, server_pin_is, set_value, settled, show, signin, tap, time, visibility_js, wav_of,
    wrong,
)


def test_opted_in_passkey_confirms_browser_login_after_password(browser, live, monkeypatch):
    from contextlib import closing
    import clock
    import db
    import security
    import totp

    uid = live.add_user("passkey-login")
    now = 1_800_000_000
    monkeypatch.setattr(clock, "NOW", lambda: now)
    secret = b"synthetic-totp-secret"
    with closing(db.connect(live.db_path)) as conn:
        conn.execute("UPDATE users SET totp_secret = ? WHERE id = ?", (security.encrypt(base64.b32encode(secret).decode()), uid))
    otp = totp.code_at(secret, now // totp.STEP)
    result = browser.drive(live.url + "/", [*signin("passkey-login"), ("wait", "location.pathname === '/account/totp'"),
        ("type", "#code", otp), ("click", "#account-form button[type=submit]"), ("wait", READY),
        *go("settings/security"), ("wait", "document.querySelector('#passkey-password')"),
        ("type", "#passkey-password", "password-123"), ("click", "#passkey-next"),
        ("wait", "!document.querySelector('#passkey-sign-in').closest('label').hidden"),
        ("click", "#passkey-sign-in"), ("click", "#passkey-add"),
        ("wait", "document.querySelector('#passkeys .passkey')?.textContent.includes('Подтверждает вход')"),
        ("click", "#avatar"), ("click", "#menu-logout"), ("wait", "location.pathname === '/login'"),
        *signin("passkey-login"), ("wait", "document.querySelector('#account-passkey')"),
        ("eval", "spy", """(() => { const get = navigator.credentials.get.bind(navigator.credentials);
          navigator.credentials.get = (options) => { sessionStorage.passkeyGesture = navigator.userActivation.isActive; return get(options); };
        })()"""),
        ("click", "#account-passkey"), ("wait", READY),
        ("eval", "gesture", "sessionStorage.passkeyGesture")], **PHONE)
    assert not result.get("failed"), result
    assert result["values"]["gesture"] == "true"
    assert not problems(result), problems(result)


def test_touch_emulation_gives_a_coarse_pointer(browser, live):
    coarse = [("idle",), ("eval", "coarse", "matchMedia('(pointer: coarse)').matches")]
    phone = browser.drive(live.url + "/login", coarse, width=390, mobile=True, touch=True)
    computer = browser.drive(live.url + "/login", coarse)
    assert not phone.get("failed") and not computer.get("failed"), (phone, computer)
    assert phone["values"]["coarse"] is True and computer["values"]["coarse"] is False


def test_lock_settings_add_list_and_remove_a_key(browser, live):
    login = "lockset"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*lock_settings(login),
        ("eval", "before", "document.querySelector('#lock-enabled').checked"),
        ("click", "#lock-enabled"), server_lock_is(True),
        ("type", "#passkey-password", "password-123"), ("click", "#passkey-next"),
        ("wait", "document.querySelector('#passkey-add') && !document.querySelector('#passkey-add').hidden"),
        ("click", "#passkey-add"), ("wait", "document.querySelectorAll('#passkeys .passkey').length === 1"),
        ("eval", "row", "document.querySelector('#passkeys .passkey').textContent"),
        ("click", "#passkeys .passkey-delete"), ("wait", "document.querySelectorAll('#passkeys .passkey').length === 0"),
        ("click", "#lock-enabled"), ("wait", "document.querySelector('#lock-off').getClientRects().length > 0"),
        ("type", "#lock-off-password", "password-123"), ("click", "#lock-off"), server_lock_is(False),
        ("eval", "after", "document.querySelector('#lock-enabled').checked")], **PHONE,
        init="Object.defineProperty(navigator, 'userAgent', { get: () => 'Mozilla/5.0 (iPhone)' })")
    assert not r.get("failed"), r
    v = r["values"]
    assert v["before"] is False and v["after"] is False
    assert any(name in v["row"] for name in KEY_NAMES) and "ещё не открывал" in v["row"], v["row"]
    assert not problems(r), problems(r)


def test_desktop_platform_key_enrollment(browser, live):
    login = "lock-desktop-key"
    live.add_user(login)
    init = """PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable = async () => true;
      Object.defineProperty(navigator, 'userAgent', { get: () => 'Mozilla/5.0 (Windows NT 10.0)' });"""
    result = browser.drive(live.url + "/", [*lock_settings(login),
        ("wait", "!document.querySelector('#passkey-controls').hidden"),
        ("click", "#lock-enabled"), server_lock_is(True),
        ("type", "#passkey-password", "password-123"), ("click", "#passkey-next"),
        ("wait", "!document.querySelector('#passkey-add').hidden"), ("click", "#passkey-add"),
        ("wait", "document.querySelector('#passkeys .passkey b')?.textContent === 'Windows'")],
        init=init, authenticator=True)
    assert not result.get("failed"), result
    assert not problems(result), problems(result)


def test_lock_settings_add_a_key_in_english(browser, live):
    """Название ключа — код screenlock.NAMES: по-английски сенсорный не-телефон шлёт «Устройство», показ — «Device»."""
    login = "lockeng"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*lock_settings(login),
        ("click", "#lock-enabled"), server_lock_is(True),
        ("type", "#passkey-password", "password-123"), ("click", "#passkey-next"),
        ("wait", "document.querySelector('#passkey-add') && !document.querySelector('#passkey-add').hidden"),
        ("click", "#passkey-add"), ("wait", "document.querySelectorAll('#passkeys .passkey').length === 1"),
        ("eval", "name", "document.querySelector('#passkeys .passkey b').textContent")],
        init="localStorage.setItem('studio-language', 'en')", **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["name"] in ("iPhone", "iPad", "Android", "Windows", "Mac", "Device"), r["values"]
    assert not problems(r), problems(r)


def test_lock_settings_do_not_send_an_empty_password(browser, live):
    """Пустое поле пароля — подсказка без запроса: попытки пароля сессии не тратятся."""
    login = "lockempty"
    live.add_user(login)
    note = "document.querySelector('#screen-lock-status').textContent"
    r = browser.drive(live.url + "/", [*lock_settings(login),
        ("click", "#lock-enabled"), server_lock_is(True),
        ("eval", "spy", "window.sent = []; const real = window.fetch; window.fetch = (u, o) => {"
                        " window.sent.push(String(u)); return real(u, o); }; true"),
        ("click", "#lock-save"), ("eval", "save", note),
        ("click", "#pin-set"), ("click", "#pin-save"), ("eval", "pin", note),
        ("eval", "sent", "window.sent.filter(u => !u.includes('/api/lock/alive'))")], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["save"] == "Введите пароль учётки" and v["pin"] == "Введите пароль учётки", v
    assert v["sent"] == [], v["sent"]
    assert not problems(r), problems(r)


def test_add_key_is_hidden_without_a_platform_authenticator(browser, live):
    login = "lockpc"
    live.add_user(login)
    init = """PublicKeyCredential.isUserVerifyingPlatformAuthenticatorAvailable = async () => {
      window.platformChecked = true;
      return false;
    };"""
    r = browser.drive(live.url + "/", [*lock_settings(login), ("wait", "window.platformChecked"),
        ("eval", "visible", "['#lock-enabled', '#passkeys', '#passkey-add', '#passkey-password']"
                            ".map(s => !!document.querySelector(s)?.getClientRects().length)")], width=1280, init=init)
    assert not r.get("failed"), r
    assert r["values"]["visible"] == [True, True, False, False]
    assert not problems(r), problems(r)


def test_lock_settings_set_change_and_remove_the_pin(browser, live):
    """PIN задаётся с компьютера: пароль учётки, PIN и повтор; не совпал — запроса нет; убрать — без пароля."""
    login = "pinset"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*lock_settings(login), ("eval", "before", PIN_BLOCK),
        ("click", "#pin-set"), ("type", "#pin-password", "password-123"), ("type", "#pin-new", "1234"),
        ("type", "#pin-repeat", "1243"), ("click", "#pin-save"),
        ("eval", "mismatch", "document.querySelector('#screen-lock-status').textContent"),
        ("eval", "unset", "fetch('/api/me').then(r => r.json()).then(m => m.pin)"),
        set_value("#pin-repeat", "1234"), ("click", "#pin-save"), server_pin_is(True),
        ("wait", "document.querySelector('#pin-state').textContent === 'PIN задан'"),
        ("eval", "set", PIN_BLOCK), ("eval", "fields", PIN_FIELDS),
        ("click", "#pin-set"), ("eval", "again", PIN_BLOCK),
        ("click", "#pin-remove"), server_pin_is(False),
        ("wait", "document.querySelector('#pin-state').textContent === 'PIN: не задан'"),
        ("eval", "removed", PIN_BLOCK), ("eval", "overflow", f"!({NO_OVERFLOW})")], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["before"] == ["PIN: не задан", "Задать PIN", True, True]
    assert v["mismatch"] == "PIN и повтор не совпадают" and v["unset"] is False
    assert v["set"] == ["PIN задан", "Сменить PIN", False, True] and v["fields"] == ["", "", ""]
    assert v["again"] == ["PIN задан", "Сменить PIN", False, False]
    assert v["removed"] == ["PIN: не задан", "Задать PIN", True, True] and not v["overflow"]
    assert r["sent"].count("PUT /api/me/pin") == 1, r["sent"]
    assert not problems(r), problems(r)

    phone = browser.drive(live.url + "/", [("wait", READY), *go("settings/security"),     # вход — из первой вкладки
        ("wait", "document.querySelector('#pin-set')"), ("click", "#pin-set"),
        ("eval", "hint", "document.querySelector('#pin-form').textContent"),
        ("eval", "overflow", f"!({NO_OVERFLOW})")], width=320, mobile=True, touch=True)
    assert not phone.get("failed"), phone
    assert "От 4 до 8 цифр. Не совпадающий с кодом телефона" in phone["values"]["hint"]
    assert not phone["values"]["overflow"]
    assert not problems(phone), problems(phone)


def test_settings_pin_fields_are_not_passwords(browser, live):
    """«Блокировка» → PIN: пароль учётки — прежний password с current-password, а поля PIN — не password (два поля
    password рядом с паролем менеджер паролей принял бы за его смену и предложил сохранить PIN): text с точками
    (-webkit-text-security), one-time-code, цифровая клавиатура, до 8 знаков; вне <form>. PIN задаётся."""
    login = "pin-text"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*lock_settings(login), ("click", "#pin-set"),
        ("eval", "password", "(e => [e.type, e.autocomplete])(document.querySelector('#pin-password'))"),
        ("eval", "keys", "['#pin-new', '#pin-repeat'].map(s => (e => [e.type, getComputedStyle(e).webkitTextSecurity,"
                         " e.getAttribute('autocomplete'), e.inputMode, e.maxLength, !!e.closest('form')])"
                         "(document.querySelector(s)))"),
        ("type", "#pin-password", "password-123"), ("type", "#pin-new", "2468"), ("type", "#pin-repeat", "2468"),
        ("click", "#pin-save"), server_pin_is(True)], width=320, mobile=True, touch=True)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["password"] == ["password", "current-password"]
    assert v["keys"] == [["text", "disc", "one-time-code", "numeric", 8, False]] * 2
    assert not problems(r), problems(r)


@pytest.mark.parametrize("shortcut", [False, True])
def test_manual_lock_from_menu_and_shortcut(browser, live, shortcut):
    login = f"manual-lock-{int(shortcut)}"
    live.add_user(login)
    lock = [("eval", "shortcut", """document.body.dispatchEvent(new KeyboardEvent('keydown',
        {code: 'KeyL', bubbles: true, cancelable: true, altKey: true, ctrlKey: /Mac|iPhone|iPad/.test(navigator.platform)}))""")]
    if not shortcut:
        lock = [("click", "#avatar"), ("wait", "!document.querySelector('#menu-lock').hidden"),
                ("click", "#menu-lock")]
    result = browser.drive(live.url + "/", [*lock_settings(login),
        ("eval", "disabled", "document.querySelector('#menu-lock').hidden"),
        ("click", "#lock-enabled"), server_lock_is(True), *lock, ("wait", LOCK_OPEN),
        ("wait", "fetch('/api/lock').then(r => r.json()).then(s => s.locked)")])
    assert not result.get("failed"), result
    assert result["values"]["disabled"] is True
    assert not known_refusals(problems(result), 423), problems(result)


def test_phone_locks_a_minute_after_leaving_and_opens_with_the_passkey(browser, live):
    login = "lk-pass"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*phone_with_key(login), add_gateway(), *go("photo"),
        ("wait", "document.querySelector('#photo-prompt')"), ("type", "#photo-prompt", "кот на крыше"),
        hide(), ("wait", CURTAIN_OPEN), later(61000), show(), ("wait", LOCK_OPEN),
        ("wait", f"{ME_STATUS}.then(s => s === 423)"),
        ("eval", "title", "document.querySelector('#lock-title').textContent"),
        ("press", "Escape"), ("eval", "afterEscape", settled(LOCK_OPEN)),
        ("wait", PASSKEY_READY), ("click", "#lock-open"), ("wait", f"!{LOCK_OPEN} && !{CURTAIN_OPEN}"),
        ("eval", "prompt", "document.querySelector('#photo-prompt').value"),
        ("eval", "after", ME_STATUS)], **PHONE)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["title"] == "Студия заперта" and v["afterEscape"] is True
    assert v["prompt"] == "кот на крыше" and v["after"] == 200
    assert not known_refusals(problems(r), 423), problems(r)


def test_phone_back_within_a_minute_is_not_locked(browser, live):
    login = "lk-soon"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*phone_with_key(login), hide(), ("wait", CURTAIN_OPEN), later(30000), show(),
        ("wait", f"!{CURTAIN_OPEN}"), ("eval", "lock", settled(LOCK_OPEN)), ("eval", "me", ME_STATUS)], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["lock"] is False and r["values"]["me"] == 200
    assert not problems(r), problems(r)


def test_computer_locks_after_the_configured_idle_time(browser, live):
    login = "lk-pc"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "on", f"(async () => {{ const api = {API}; const answer = await api.api('POST', '/api/me/screen-lock', {{ enabled: true }});"
                        " await api.loadMe(); document.dispatchEvent(new Event('studio-me')); return answer.screen_lock; })()"),
        hide(), ("eval", "covered", settled(CURTAIN_OPEN)), later(3_600_000), show(),
        ("wait", LOCK_OPEN), ("eval", "me", ME_STATUS),
        ("type", "#lock-password", "password-123"), ("click", "#lock-password-go"), ("wait", f"!{LOCK_OPEN}"),
        ("eval", "opened", ME_STATUS)], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["on"] is True and v["covered"] is True and v["me"] == 423 and v["opened"] == 200
    assert not known_refusals(problems(r), 423), problems(r)


def test_tabs_of_one_session_share_activity_and_unlocking(browser, live):
    """Срок бездействия общий для сессии: действие в другой вкладке не даёт этой запереть сессию при возвращении,
    а её отпирание снимает экран блокировки здесь — только если сервер подтверждает «не заперто»."""
    login = "lk-tabs"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("eval", "on", f"(async () => {{ const api = {API}; await api.api('POST', '/api/me/screen-lock', {{ enabled: true, timeout: 60 }});"
                        " await api.loadMe(); document.dispatchEvent(new Event('studio-me')); return true; })()"),
        hide(), later(50000), other_tab("activity"), later(20000), show(),
        ("eval", "afterOtherTab", settled(LOCK_OPEN, 1000)), ("eval", "me", ME_STATUS),
        ("eval", "lockNow", f"(async () => {{ await {API}.api('POST', '/api/lock/now'); return true; }})()"),
        hide(), show(), ("wait", LOCK_OPEN),
        other_tab("opened"), ("eval", "stillLocked", settled(LOCK_OPEN, 1000)),     # сервер ещё заперт
        # отпирание «в другой вкладке»: запрос мимо экрана этой (lock.js о нём не знает)
        ("eval", "unlock", f"(async () => {{ await {API}.api('POST', '/api/lock/password', {{ password: 'password-123' }});"
                           " return 200; })()"),
        other_tab("opened"), ("wait", f"!{LOCK_OPEN}"), ("eval", "opened", ME_STATUS)], width=1280)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["afterOtherTab"] is False and v["me"] == 200
    assert v["stillLocked"] is True and v["unlock"] == 200 and v["opened"] == 200
    assert not known_refusals(problems(r), 423), problems(r)


@pytest.mark.parametrize("width", [320, 1280])
def test_pin_settings_save_sections_and_both_timers(browser, live, width, tmp_path):
    login = f"pin-policy-{width}"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*lock_settings(login),
        ("click", "#lock-scope-sections"), ("click", "#lock-section-photo"), ("click", "#lock-section-code"),
        set_value("#lock-timeout", "10"), ("click", "#lock-enabled"), server_lock_is(True),
        ("click", "#lock-section-chat"), ("type", "#lock-policy-password", "password-123"),
        ("eval", "refresh", f"(async () => {{ await {API}.loadMe(); document.dispatchEvent(new Event('studio-me')); return true; }})()"),
        ("eval", "passwordKept", "document.querySelector('#lock-policy-password').value === 'password-123'"),
        ("click", "#lock-save"),
        ("wait", "document.querySelector('#screen-lock-status').textContent.includes('сохранены')"),
        ("eval", "reload", "location.reload()"), ("wait", READY), ("wait", "document.querySelector('#lock-section-chat')"),
        ("eval", "policy", "fetch('/api/me').then(r => r.json()).then(m => [m.screen_lock_sections, m.screen_lock_timeout])"),
        ("eval", "checked", "['chat','photo','code'].map(s => document.querySelector('#lock-section-' + s).checked)"),
        ("eval", "timer", "document.querySelector('#lock-timeout').value"),
        ("eval", "fit", "document.documentElement.scrollWidth <= innerWidth"),
        ("eval", "scroll", "document.querySelector('.lock-block').scrollIntoView({block:'start'})"),
        ("screenshot", str(tmp_path / f"pin-settings-{width}.png")), *go("settings/code"),
        ("wait", "document.querySelector('#computer-pin-timeout')"), set_value("#computer-pin-timeout", "2"),
        ("click", "#computer-pin-save"), ("wait", "document.querySelector('#computer-pin-status').textContent.includes('сохранён')"),
        ("eval", "computer", "fetch('/api/me').then(r => r.json()).then(m => m.computer_pin_timeout)"),
        ("eval", "scroll", "document.querySelector('#computer-pin-timeout').closest('section').scrollIntoView({block:'start'})"),
        ("screenshot", str(tmp_path / f"computer-pin-{width}.png"))],
        width=width, mobile=width < 760)
    assert not r.get("failed"), r
    v = r["values"]
    # порядок — как на рельсе (реестр разделов `sections-meta.js`)
    assert v["policy"] == [["chat", "photo", "code"], 600] and v["checked"] == [True, True, True]
    assert v["timer"] == "10" and v["computer"] == 7200 and v["fit"] is True and v["passwordKept"] is True
    assert not problems(r), problems(r)


def test_partial_pin_keeps_other_sections_available_and_guards_direct_return(browser, live):
    login = "pin-scope-route"
    live.add_user(login)
    configure = f"""(async () => {{ const m = {API};
      await m.api('PUT', '/api/me/pin', {{password:'password-123', pin:'2580'}});
      await m.api('POST', '/api/me/screen-lock', {{enabled:true, sections:['photo','code'], timeout:60}});
      await m.loadMe(); document.dispatchEvent(new Event('studio-me')); return true; }})()"""
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "configure", configure),
        *go("photo"), ("wait", "document.querySelector('#rail [data-section=generation][aria-current=page]')"),
        hide(), later(61000), show(), ("wait", LOCK_OPEN),
        ("eval", "hidden", "getComputedStyle(document.querySelector('#view')).visibility"),
        ("click", "#lock-elsewhere"), ("wait", "location.hash === '#/chat' && !document.documentElement.classList.contains('shrouded')"),
        ("wait", "document.querySelector('#chat-input')"),
        ("eval", "available", "fetch('/api/me').then(r => r.status)"),
        ("eval", "direct", "location.hash = '#/photo'"), ("wait", LOCK_OPEN), ("wait", PIN_SHOWN),
        ("eval", "reload", "location.reload()"), ("wait", LOCK_OPEN), ("wait", PIN_SHOWN),
        *tap("2580"), ("click", "#lock-pin-ok"), ("wait", f"!{LOCK_OPEN} && {READY}"),
        ("wait", "document.querySelector('#rail [data-section=generation][aria-current=page]')"),
        ("eval", "scope", "fetch('/api/lock?section=photo').then(r => r.json()).then(s => s.locked)")])
    assert not r.get("failed"), r
    assert r["values"]["hidden"] == "hidden" and r["values"]["available"] == 200 and r["values"]["scope"] is False
    assert not known_refusals(problems(r), 423), problems(r)


def test_partial_pin_first_navigation_after_idle_does_not_renew_access(browser, live):
    login = "pin-first-nav"
    live.add_user(login)
    configure = f"""(async () => {{ const m = {API};
      await m.api('POST', '/api/me/screen-lock', {{enabled:true, sections:['photo'], timeout:60}});
      await m.loadMe(); document.dispatchEvent(new Event('studio-me')); return true; }})()"""
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "configure", configure),
        later(61000), ("click", "#rail [data-section=generation]"), ("wait", LOCK_OPEN),
        ("eval", "locked", "fetch('/api/lock?section=photo').then(r => r.json()).then(s => s.locked)"),
        ("click", "#lock-elsewhere"), ("wait", "location.hash === '#/chat' && !document.documentElement.classList.contains('shrouded')"),
        ("click", "#rail [data-section=generation]"), ("wait", LOCK_OPEN),
        ("eval", "hidden", "getComputedStyle(document.querySelector('#view')).visibility"),
        ("type", "#lock-password", "password-123"), ("click", "#lock-password-go"), ("wait", f"!{LOCK_OPEN}")])
    assert not r.get("failed"), r
    assert r["values"]["locked"] is True and r["values"]["hidden"] == "hidden"
    assert not known_refusals(problems(r), 423), problems(r)


@pytest.mark.parametrize("timeout", [0, 1])
def test_pin_timer_locks_on_return_or_while_visible(browser, live, timeout):
    login = f"pin-timer-{timeout}"
    live.add_user(login)
    configure = f"""(async () => {{ const m = {API};
      await m.api('POST', '/api/me/screen-lock', {{enabled:true, timeout:{timeout}}});
      await m.loadMe(); document.dispatchEvent(new Event('studio-me')); return true; }})()"""
    steps = [hide(), ("wait", LOCK_OPEN), show()] if timeout == 0 else []
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("eval", "configure", configure), *steps,
        ("wait", LOCK_OPEN), ("type", "#lock-password", "password-123"), ("click", "#lock-password-go"),
        ("wait", f"!{LOCK_OPEN}"), ("eval", "opened", ME_STATUS)])
    assert not r.get("failed"), r
    assert r["values"]["opened"] == 200
    assert not known_refusals(problems(r), 423), problems(r)


def test_password_opens_and_a_reload_stays_locked(browser, live):
    login = "lk-reload"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*locked_phone(login), ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {LOCK_OPEN}"),
        # раздел под замком не рисуется: в #view — только заглушка «Загрузка…» из разметки
        ("eval", "section", settled("document.querySelectorAll('#view > :not(.view-loading)').length")),
        ("click", "#lock-use-password"), ("type", "#lock-password", "password-123"), ("click", "#lock-password-go"),
        ("wait", f"!{LOCK_OPEN} && {READY}"),
        ("eval", "after", "document.querySelectorAll('#view > :not(.view-loading)').length > 0"),
        ("eval", "me", ME_STATUS)], **PHONE)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["section"] == 0 and v["after"] is True and v["me"] == 200
    assert not known_refusals(problems(r), 423), problems(r)


def test_curtain_covers_an_open_viewer(browser, live):
    login = "lk-viewer"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*phone_with_key(login), add_gateway(), make_images(1), *go("photo"),
        ("wait", FEED_READY), ("click", NEWEST_DONE), ("wait", is_open("#viewer")), hide(), ("wait", CURTAIN_OPEN),
        ("eval", "covered", "document.querySelector('#curtain').contains(document.elementFromPoint(innerWidth / 2,"
                            " innerHeight / 2))")], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["covered"] is True
    assert not problems(r), problems(r)


def test_requests_during_the_lock_wait_and_are_retried(browser, live):
    login = "lk-wait"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*locked_phone(login),
        ("eval", "asked", """(() => { window.done = false;
          import('/static/js/api.js').then(m => Promise.all([m.api('GET', '/api/sections'), m.api('GET', '/api/me')]))
            .then(([sections, me]) => { window.done = !!sections.sections && !!me.login; }); return true; })()"""),
        ("eval", "waiting", settled("window.done", 500)),
        ("eval", "screens", "document.querySelectorAll('dialog.lock[open]').length"),
        ("wait", PASSKEY_READY), ("click", "#lock-open"), ("wait", "window.done === true")], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["waiting"] is False and r["values"]["screens"] == 1
    assert not known_refusals(problems(r), 423), problems(r)


def test_open_calls_the_passkey_without_waiting_for_the_network(browser, live):
    login = "lk-gesture"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*locked_phone(login), ("wait", PASSKEY_READY),
        ("eval", "spy", """(() => { window.fetches = 0; const real = window.fetch;
          window.fetch = (...args) => { window.fetches += 1; return real(...args); };
          const get = navigator.credentials.get.bind(navigator.credentials);
          navigator.credentials.get = (options) => { window.atGet = window.fetches; return get(options); };
          return true; })()"""),
        ("click", "#lock-open"), ("wait", "window.atGet !== undefined"), ("eval", "atGet", "window.atGet"),
        ("wait", f"!{LOCK_OPEN}")], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["atGet"] == 0
    assert not known_refusals(problems(r), 423), problems(r)


def test_marks_come_from_every_visible_tab(browser, live):
    """Сессия, защёлкнутая телефоном, на устройстве, где палец перестал быть основным указателем
    (сенсорный ноутбук вне режима планшета), без отметок запиралась бы каждые 75 с посреди работы."""
    login = "lk-marks"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), hide(), show(), ("idle",)], width=1280)
    assert not r.get("failed"), r
    assert "POST /api/lock/alive" in r["sent"], r["sent"]
    assert not problems(r), problems(r)


def test_leaving_while_it_opens_keeps_the_curtain(browser, live):
    """Ушла с экрана, пока шло отпирание: шторка остаётся, уход считается — через минуту снова заперто."""
    login = "lk-leave"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*locked_phone(login), ("click", "#lock-use-password"),
        ("type", "#lock-password", "password-123"),
        ("eval", "leave", f"(() => {{ document.querySelector('#lock-password-go').click(); return {visibility_js('hidden')}; }})()"),
        ("wait", f"!{LOCK_OPEN}"), ("eval", "covered", settled(CURTAIN_OPEN)),
        later(61000), show(), ("wait", LOCK_OPEN), ("wait", f"{ME_STATUS}.then(s => s === 423)")], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["covered"] is True
    assert not known_refusals(problems(r), 423), problems(r)


def test_leaving_again_during_the_mark_keeps_the_curtain(browser, live):
    """Вернулась раньше минуты и сразу ушла: ответ отметки не снимает шторку со скрытой студии."""
    login = "lk-flip"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*phone_with_key(login), hide(), ("wait", CURTAIN_OPEN), later(30000),
        ("eval", "flip", f"(() => {{ {visibility_js('visible')}; return {visibility_js('hidden')}; }})()"),
        ("eval", "covered", settled(CURTAIN_OPEN, 800))], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["covered"] is True
    assert not problems(r), problems(r)


def test_upload_chosen_while_locked_goes_after_opening(browser, live):
    """Окно выбора файла дольше минуты — уход с экрана (спека, раздел 7): выбранная запись уходит после
    отпирания, а не падает «Студия заперта»."""
    login = "lk-upload"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*phone_with_key(login), add_gateway(),
        *go("transcribe"), ("wait", "document.querySelector('#transcribe-add input')"),
        hide(), ("wait", CURTAIN_OPEN), later(61000), show(), ("wait", LOCK_OPEN),
        ("wait", f"{ME_STATUS}.then(s => s === 423)"),
        put_audio("#transcribe-add input", wav_of(1.0)), ("eval", "early", settled("document.querySelector('.tr-view .tr-turn') === null", 800)),
        ("wait", PASSKEY_READY), ("click", "#lock-open"),
        ("wait", "document.querySelectorAll('.tr-view .tr-turn').length === 2")], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["early"] is True
    assert not known_refusals(problems(r), 423), problems(r)


def test_double_tap_open_makes_one_passkey_call(browser, live):
    """Второе «Открыть», пока устройство ещё не показало Face ID, не выдаёт новый вызов вместо того, что
    подписывает устройство: иначе сервер отказал бы (403) и понадобился бы второй Face ID."""
    login = "lk-double"
    live.add_user(login)
    taps = """(() => { const get = navigator.credentials.get.bind(navigator.credentials);
      navigator.credentials.get = (o) => new Promise(r => setTimeout(r, 500)).then(() => get(o));
      const b = document.querySelector('#lock-open'); b.click(); b.click(); setTimeout(() => b.click(), 100);
      return true; })()"""
    r = browser.drive(live.url + "/", [*locked_phone(login), ("wait", PASSKEY_READY), ("eval", "taps", taps),
        ("wait", f"!{LOCK_OPEN}"), ("eval", "me", ME_STATUS)], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["me"] == 200
    assert r["sent"].count("POST /api/lock/challenge") == 1 and r["sent"].count("POST /api/lock/open") == 1, r["sent"]
    assert not known_refusals(problems(r), 423), problems(r)


def test_open_prepares_once_and_only_when_the_options_are_old(browser, live):
    """Возвращение на экран готовит вход заново, только если варианты старше FRESH_SEC; пока готовит —
    «Готовлю…», кнопка выключена, и нажатия подготовку не перезапускают."""
    login = "lk-prep"
    live.add_user(login)
    double = "(() => { const b = document.querySelector('#lock-open'); b.click(); b.click(); return true; })()"
    r = browser.drive(live.url + "/", [*locked_phone(login), ("wait", PASSKEY_READY),
        ("eval", "spy", f"{COUNT_CHALLENGES}(true)"),
        hide(), show(), ("eval", "kept", settled("window.challenges")),
        later(101_000), hide(), show(), ("eval", "button", OPEN_BUTTON), ("eval", "double", double),
        ("wait", PASSKEY_READY), ("eval", "count", "window.challenges"),
        ("click", "#lock-open"), ("wait", f"!{LOCK_OPEN}")], **PHONE)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["kept"] == 0 and v["button"] == [True, "Готовлю…", True] and v["count"] == 1
    assert not known_refusals(problems(r), 423), problems(r)


def test_open_options_are_renewed_before_the_server_forgets_them(browser, live):
    """Экран блокировки открыт дольше FRESH_SEC: вход готовится заново по таймеру отметок (не по нажатию —
    Safari), и «Открыть» проходит с одного Face ID. Ждёт таймер отметок — до 15 с."""
    login = "lk-renew"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*locked_phone(login), ("wait", PASSKEY_READY),
        ("eval", "spy", f"{COUNT_CHALLENGES}(false)"), later(101_000),
        ("wait", f"window.challenges === 1 && {PASSKEY_READY}"),
        ("click", "#lock-open"), ("wait", f"!{LOCK_OPEN}")], timeout=25000, **PHONE)
    assert not r.get("failed"), r
    assert not known_refusals(problems(r), 423), problems(r)


def test_settings_old_key_options_go_back_to_the_password(browser, live):
    """Варианты создания ключа старше FRESH_SEC: «Добавить» не зовёт устройство (сервер не принял бы ключ,
    а в «Паролях» iPhone остался бы сирота), а возвращает к паролю и «Далее»."""
    login = "lk-stale"
    live.add_user(login)
    spy = """(() => { window.created = 0; const create = navigator.credentials.create.bind(navigator.credentials);
      navigator.credentials.create = (o) => { window.created += 1; return create(o); }; return true; })()"""
    shown = "document.querySelector('#passkey-add') && !document.querySelector('#passkey-add').hidden"
    r = browser.drive(live.url + "/", [*lock_settings(login), ("eval", "spy", spy),
        ("type", "#passkey-password", "password-123"), ("click", "#passkey-next"), ("wait", shown),
        later(101_000), ("click", "#passkey-add"),
        ("wait", "document.querySelector('#passkey-add').hidden && document.querySelector('#passkey-password').getClientRects().length > 0"),
        ("eval", "note", "document.querySelector('#screen-lock-status').textContent"),
        ("eval", "created", "window.created"),
        ("type", "#passkey-password", "password-123"), ("click", "#passkey-next"), ("wait", shown),
        ("click", "#passkey-add"), ("wait", "document.querySelectorAll('#passkeys .passkey').length === 1")], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["created"] == 0 and "пароль ещё раз" in r["values"]["note"]
    assert r["sent"].count("POST /api/passkeys") == 1, r["sent"]
    assert not problems(r), problems(r)


def test_lock_hides_the_studio_even_while_its_window_is_forced_shut(browser, live):
    """Окно блокировки, закрытое силой (Escape без жеста, «назад» на Android), открывается снова лишь из
    события close: до него содержимое студии не показывается (класс на <html>, closedby="none")."""
    login = "lk-forced"
    live.add_user(login)
    forced = f"(() => {{ document.querySelector('#lock').close(); return {VISIBILITY}; }})()"
    r = browser.drive(live.url + "/", [*phone_with_key(login), hide(), ("wait", CURTAIN_OPEN),
        ("eval", "covered", VISIBILITY), later(61000), show(), ("wait", LOCK_OPEN),
        ("eval", "closedby", "['#lock', '#curtain'].map(s => document.querySelector(s).getAttribute('closedby'))"),
        ("eval", "forced", forced), ("eval", "reopened", settled(LOCK_OPEN)),
        ("wait", PASSKEY_READY), ("click", "#lock-open"), ("wait", f"!{LOCK_OPEN} && !{CURTAIN_OPEN}"),
        ("eval", "after", VISIBILITY)], **PHONE)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["covered"] == ["hidden", "hidden"] and v["forced"] == ["hidden", "hidden"]
    assert v["closedby"] == ["none", "none"] and v["reopened"] is True and v["after"] == ["visible", "visible"]
    assert not known_refusals(problems(r), 423), problems(r)


def test_media_broken_by_the_lock_load_again_after_opening(browser, live):
    """Картинки и плееры /api/media/… идут мимо api.js: запрос во время блокировки получает 423. После
    отпирания битые грузятся заново; при запирании плееры встают на паузу."""
    login = "lk-media"
    live.add_user(login)
    player = f"""(async () => {{ const m = {API}; window.mid = (await m.api('GET', '/api/images')).items[0].media_id;
      window.paused = 0; window.reloaded = 0;
      const a = document.createElement('audio'); a.pause = () => {{ window.paused += 1; }};
      document.body.append(a); return true; }})()"""
    broken = """(() => { const i = new Image(); i.id = 'probe'; i.src = '/api/media/' + window.mid; document.body.append(i);
      const v = document.createElement('video'); v.setAttribute('src', '/api/media/' + window.mid);
      Object.defineProperty(v, 'error', { get: () => ({ code: 4 }) }); v.load = () => { window.reloaded += 1; };
      document.body.append(v); return true; })()"""
    probe = "document.querySelector('#probe')"
    r = browser.drive(live.url + "/", [*phone_with_key(login), add_gateway(), make_images(1), ("eval", "player", player),
        hide(), ("wait", CURTAIN_OPEN), later(61000), show(), ("wait", LOCK_OPEN),
        ("wait", f"{ME_STATUS}.then(s => s === 423)"), ("eval", "paused", "window.paused"),
        ("eval", "broken", broken), ("wait", f"{probe}.complete && {probe}.naturalWidth === 0"),
        ("wait", PASSKEY_READY), ("click", "#lock-open"), ("wait", f"!{LOCK_OPEN}"),
        ("wait", f"{probe}.naturalWidth > 0"), ("eval", "reloaded", "window.reloaded")], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["paused"] >= 1 and r["values"]["reloaded"] == 1
    assert not known_refusals(problems(r), 423), problems(r)


def test_mic_stops_under_the_curtain(browser, live):
    """Ушла с экрана — запись голоса отменяется: микрофон не слушает под шторкой, звук не уходит."""
    login = "lk-mic"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*phone_with_key(login), add_gateway(), *go("photo"),
        ("wait", "document.querySelector('#photo-composer .mic')"), ("eval", "mic", COUNTED_MIC),
        ("click", "#photo-composer .mic"), ("wait", "document.querySelector('#photo-composer .mic.on')"),
        hide(), ("wait", f"{CURTAIN_OPEN} && window.stopped === 1"), show(), ("wait", f"!{CURTAIN_OPEN}"),
        ("eval", "on", settled("document.querySelectorAll('.mic.on').length", 500)), ("idle",)], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["on"] == 0 and "POST /api/dictation" not in r["sent"], r["sent"]
    assert not problems(r), problems(r)


@pytest.mark.parametrize("way", ["passkey", "password"])
def test_cold_start_without_the_lock_state_still_opens(browser, live, way):
    """Холодный старт получает состояние и CSRF с HTML: отказ GET /api/lock не мешает
    passkey и паролю открыть сессию без перезагрузки и 403 «обновите страницу»."""
    login = f"lk-cold-{way}"
    live.add_user(login)
    opening = ([("wait", PASSKEY_READY), ("click", "#lock-open")] if way == "passkey" else
               [("click", "#lock-use-password"), ("type", "#lock-password", "password-123"), ("click", "#lock-password-go")])
    r = browser.drive(live.url + "/", [*locked_phone(login), ("eval", "cut", "sessionStorage.setItem('failLock', '2')"),
        ("eval", "reload", "location.reload()"),
        ("wait", f"performance.getEntriesByType('navigation')[0].type === 'reload' && {LOCK_OPEN}"),
        ("eval", "left", "sessionStorage.getItem('failLock')"),
        *opening, ("wait", f"!{LOCK_OPEN} && {READY}"), ("eval", "me", ME_STATUS)], init=FAIL_LOCK_STATE, **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["left"] == "2" and r["values"]["me"] == 200
    assert not known_refusals(problems(r), 423), problems(r)


@pytest.mark.parametrize("way", ["button", "online"])
def test_start_without_the_profile_opens_without_a_reload(browser, live, way):
    """Профиль при запуске не пришёл (нет связи): в PWA обновить страницу нечем — «Повторить» или
    появление сети открывают студию в той же странице."""
    login = f"start-{way}"
    live.add_user(login)
    retry = ("click", "#start-retry") if way == "button" else ("eval", "online", "window.dispatchEvent(new Event('online'))")
    r = browser.drive(live.url + "/", [*cold_start_offline(login), retry, ("wait", READY),
        ("wait", "document.querySelector('#chat-input')"),
        ("eval", "navigation", "performance.getEntriesByType('navigation')[0].type")], init=FAIL_GETS)
    assert not r.get("failed"), r
    v = r["values"]
    assert "Студия не открылась: Нет связи с сервером" in v["note"] and "Повторить" in v["note"]
    assert v["navigation"] == "navigate"
    assert not problems(r), problems(r)


def test_cold_start_mark_takes_the_csrf_first(browser, live):
    """Холодный старт без профиля и возвращение: отметки получают CSRF из HTML или GET /api/lock
    и доходят до сервера без 403; студия открывается тем же возвращением."""
    login = "mark-cold"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*cold_start_offline(login), show(), ("wait", f"window.marks.length > 0 && {READY}"),
        ("eval", "marks", "window.marks")], init=FAIL_GETS)
    assert not r.get("failed"), r
    # Старт со снимком HTML и возвращение вкладки могут отправить по отметке;
    # каждая должна получить CSRF до отправки, независимо от их числа.
    marks = r["values"]["marks"]
    assert marks and all(status == 200 for status in marks), marks
    assert not problems(r), problems(r)


def test_curtain_leaves_when_the_mark_hangs(browser, live):
    """Вернулась раньше минуты, а отметка висит без ответа (у fetch нет срока, iOS ждёт минуту): через
    MARK_SEC — как без связи, шторка убирается, а не висит без кнопок."""
    login = "lk-hang"
    live.add_user(login)
    # срок записывается у самой отметки: скрытие страницы шлёт и опрос заданий со своим сроком (jobs.js)
    hang = """(() => { window.asked = []; const terms = new WeakMap(); const timeout = AbortSignal.timeout.bind(AbortSignal);
      AbortSignal.timeout = (ms) => { const signal = timeout(100); terms.set(signal, ms); return signal; };
      const real = window.fetch;
      window.fetch = (u, o) => u !== '/api/lock/alive' ? real(u, o) : new Promise((_, no) => {
        window.asked.push(o && o.signal ? terms.get(o.signal) : null);
        if (o && o.signal) o.signal.addEventListener('abort', () => no(o.signal.reason)); });
      return true; })()"""
    r = browser.drive(live.url + "/", [*phone_with_key(login), ("eval", "hang", hang), hide(), ("wait", CURTAIN_OPEN),
        later(30000), show(), ("wait", f"!{CURTAIN_OPEN}"), ("eval", "asked", "window.asked"),
        ("eval", "lock", settled(LOCK_OPEN))], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["asked"][:1] == [8000] and r["values"]["lock"] is False
    assert not problems(r), problems(r)


def test_phone_opens_with_the_pin_keeping_the_text(browser, live):
    login = "pin-open"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*phone_with_pin(login), add_gateway(), *go("photo"),
        ("wait", "document.querySelector('#photo-prompt')"), ("type", "#photo-prompt", "кот на крыше"),
        *pin_locked(), ("eval", "parts", LOCK_PARTS),
        *tap("1111"), ("eval", "typed", f"[{DOTS}, {PIN_OK_OFF}]"), ("click", "#lock-pin-ok"),
        ("wait", f"{LOCK_NOTE} === 'Неверный PIN'"), ("eval", "wrong", f"[{DOTS}, {LOCK_OPEN}]"),
        ("eval", "still", ME_STATUS),
        *tap("2580"), ("click", "#lock-pin-ok"), ("wait", f"!{LOCK_OPEN} && !{CURTAIN_OPEN}"),
        ("eval", "prompt", "document.querySelector('#photo-prompt').value"), ("eval", "after", ME_STATUS),
        ("eval", "stored", "JSON.stringify({...localStorage}) + JSON.stringify({...sessionStorage})")], **PHONE)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["parts"] == [True, False, False, True]
    assert v["typed"] == [4, False] and v["wrong"] == [0, True] and v["still"] == 423
    assert v["prompt"] == "кот на крыше" and v["after"] == 200
    assert "2580" not in v["stored"] and "1111" not in v["stored"]
    assert r["sent"].count("POST /api/lock/pin") == 2, r["sent"]
    assert not known_refusals(problems(r), 423, 403), problems(r)


def test_ten_wrong_pins_turn_the_pad_into_the_password(browser, live):
    login = "pin-ten"
    live.add_user(login)
    spend = f"""(async () => {{ const m = {API}; const codes = [];
      for (let i = 0; i < 5; i++) {{ try {{ await m.api('POST', '/api/lock/pin', {{ pin: '9999' }}); }}
        catch (e) {{ codes.push(e.code); }} }} return codes; }})()"""
    r = browser.drive(live.url + "/", [*phone_with_pin(login), *pin_locked(), ("eval", "spent", spend),
        *wrong("Неверный PIN — осталось 4 попытки"), ("eval", "dots", DOTS),
        *wrong("Неверный PIN — осталось 3 попытки"), *wrong("Неверный PIN — осталось 2 попытки"),
        *wrong("Неверный PIN — осталась 1 попытка"),
        *tap("0000"), ("click", "#lock-pin-ok"), ("wait", f"document.querySelector('#lock-pin').hidden"),
        ("eval", "parts", LOCK_PARTS), ("eval", "usePin", USE_PIN_SHOWN), ("eval", "note", LOCK_NOTE),
        ("type", "#lock-password", "password-123"), ("click", "#lock-password-go"), ("wait", f"!{LOCK_OPEN}"),
        ("eval", "me", ME_STATUS), *pin_locked(), ("eval", "again", LOCK_PARTS)], **PHONE)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["spent"] == ["pin"] * 5 and v["dots"] == 0
    assert v["parts"] == [False, True, False, False] and v["usePin"] is False and v["note"] == EXHAUSTED
    assert v["me"] == 200 and v["again"] == [True, False, False, True]
    assert not known_refusals(problems(r), 423, 403), problems(r)


def test_lock_goes_back_to_the_pin_after_the_password(browser, live):
    """«Открыть паролем» — форма пароля, под ней «Открыть PIN-кодом»; она — снова панель (форма и сама кнопка скрыты,
    набранный пароль и слова отказа стёрты); PIN открывает."""
    login = "pin-back"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*phone_with_pin(login), *pin_locked(), ("eval", "first", USE_PIN_SHOWN),
        ("click", "#lock-use-password"), ("wait", "!document.querySelector('#lock-password-form').hidden"),
        ("eval", "password", f"[...{LOCK_PARTS}, {USE_PIN_SHOWN}]"),
        ("type", "#lock-password", "not-the-password"), ("click", "#lock-password-go"), ("wait", f"{LOCK_NOTE} !== ''"),
        ("click", "#lock-use-pin"),
        ("eval", "back", f"[...{LOCK_PARTS}, {USE_PIN_SHOWN}, {LOCK_NOTE}, document.querySelector('#lock-password').value]"),
        *tap("2580"), ("click", "#lock-pin-ok"), ("wait", f"!{LOCK_OPEN}"), ("eval", "me", ME_STATUS)], **PHONE)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["first"] is False and v["password"] == [False, True, False, False, True]
    assert v["back"] == [True, False, False, True, False, "", ""] and v["me"] == 200
    assert not known_refusals(problems(r), 423, 403, 401), problems(r)


def test_double_ok_sends_one_pin(browser, live):
    """Двойное касание «OK» и Enter, пока идёт запрос, — один запрос и одна попытка."""
    login = "pin-double"
    live.add_user(login)
    double = """(() => { const ok = document.querySelector('#lock-pin-ok'); ok.click(); ok.click();
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })); return ok.disabled; })()"""
    r = browser.drive(live.url + "/", [*phone_with_pin(login), *pin_locked(), *tap("0000"),
        ("eval", "busy", double), ("click", "#lock-pin-ok"), ("press", "Enter"),
        ("wait", f"{LOCK_NOTE} === 'Неверный PIN'"), ("press", "Enter"),
        ("eval", "pins", settled("window.pins", 500)),
        ("eval", "left", "fetch('/api/lock').then(r => r.json()).then(s => s.pin_left)")], init=COUNT_PINS, **PHONE)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["busy"] is True and v["pins"] == 1 and v["left"] == 9
    assert not known_refusals(problems(r), 423, 403), problems(r)


def test_typed_pin_digits_are_gone_after_leaving(browser, live):
    """После 8 цифр новые не принимаются, «OK» — от 4 цифр; уход с экрана стирает набранное. 320 px."""
    login = "pin-gone"
    live.add_user(login)
    clear = "(() => { const b = document.querySelector('#lock-pin-back'); for (let i = 0; i < 7; i++) b.click(); return true; })()"
    fits = f"""[{NO_OVERFLOW}, (b => b.width >= 64 && b.height >= 64)(document.querySelector('[data-digit="5"]').getBoundingClientRect()),
      (b => b.left >= 0 && b.right <= innerWidth)(document.querySelector('#lock-pin').getBoundingClientRect()),
      document.querySelector('#lock-pin-back').getAttribute('aria-label')]"""
    r = browser.drive(live.url + "/", [*phone_with_pin(login), *pin_locked(), ("eval", "fits", fits),
        *tap("123456789"), ("eval", "nine", f"[{DOTS}, {PIN_OK_OFF}]"),
        ("click", "#lock-pin-back"), ("eval", "back", DOTS),
        ("eval", "clear", clear), *tap("25"), ("eval", "two", f"[{DOTS}, {PIN_OK_OFF}]"),
        hide(), show(), ("eval", "after", DOTS)], **{**PHONE, "width": 320})
    assert not r.get("failed"), r
    v = r["values"]
    assert v["fits"] == [True, True, True, "Стереть"]
    assert v["nine"] == [8, False] and v["back"] == 7 and v["two"] == [2, True] and v["after"] == 0
    assert "POST /api/lock/pin" not in r["sent"], r["sent"]
    assert not known_refusals(problems(r), 423), problems(r)


def test_physical_keys_type_the_pin(browser, live):
    login = "pin-keys"
    live.add_user(login)
    keys = [("press", k) for k in ["2", "5", "9", "Backspace", "8", "0", "Enter"]]
    r = browser.drive(live.url + "/", [*phone_with_pin(login), *pin_locked(), *keys,
        ("wait", f"!{LOCK_OPEN}"), ("eval", "me", ME_STATUS)], **PHONE)
    assert not r.get("failed"), r
    assert r["values"]["me"] == 200 and r["sent"].count("POST /api/lock/pin") == 1, r["sent"]
    assert not known_refusals(problems(r), 423), problems(r)


@pytest.mark.parametrize("way", ["return", "open"])
def test_pin_pad_comes_back_when_the_lock_state_was_lost(browser, live, way):
    """GET состояния не пришёл: известный PIN остаётся, «Открыть» и возвращение перечитывают
    состояние. Подготовки passkey, которая увела бы учётку без ключей к паролю, нет."""
    login = f"pin-stale-{way}"
    live.add_user(login)
    retry = [hide(), show()] if way == "return" else [("click", "#lock-open")]
    r = browser.drive(live.url + "/", [*phone_with_pin(login), hide(), ("wait", CURTAIN_OPEN),
        ("eval", "cut", "sessionStorage.setItem('fail', JSON.stringify({'/api/lock': 1}))"),
        later(61000), show(), ("wait", LOCK_OPEN), ("wait", f"{LOCK_NOTE} === 'Нет связи с сервером'"),
        ("eval", "lost", LOCK_PARTS), *retry, ("wait", "document.querySelector('#lock-open').hidden"),
        ("wait", PIN_SHOWN), ("eval", "back", LOCK_PARTS),
        ("eval", "note", LOCK_NOTE),
        *tap("2580"), ("click", "#lock-pin-ok"), ("wait", f"!{LOCK_OPEN}"), ("eval", "me", ME_STATUS)],
        init=FAIL_GETS, **PHONE)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["lost"] == [True, False, True, True] and v["back"] == [True, False, False, True]
    assert v["note"] == "" and v["me"] == 200
    assert "POST /api/lock/challenge" not in r["sent"], r["sent"]
    assert not known_refusals(problems(r), 423), problems(r)


def test_enter_on_a_lock_button_presses_it_not_the_pin(browser, live):
    """Панель на экране, фокус на «Открыть паролем»: цифра с клавиатуры набирается, а Enter не шлёт
    набранный PIN и не отменён — его действие по умолчанию нажимает кнопку в фокусе. (Нажатие драйвера —
    keyDown без text: кнопку оно само не нажимает, поэтому отмену проверяет событие страницы.)"""
    login = "pin-enter"
    live.add_user(login)
    focus = "(() => { document.querySelector('#lock-use-password').focus(); return document.activeElement.id; })()"
    prevented = "!document.activeElement.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }))"
    r = browser.drive(live.url + "/", [*phone_with_pin(login), *pin_locked(), *tap("2580"),
        ("eval", "focus", focus), ("press", "5"), ("press", "Enter"), ("eval", "after", settled(f"[{DOTS}, {PIN_SHOWN}]")),
        ("eval", "prevented", prevented), ("click", "#lock-use-password"),
        ("wait", "!document.querySelector('#lock-password-form').hidden")], **PHONE)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["focus"] == "lock-use-password" and v["after"] == [5, True] and v["prevented"] is False
    assert "POST /api/lock/pin" not in r["sent"], r["sent"]
    assert not known_refusals(problems(r), 423), problems(r)


def test_physical_keys_type_the_pin_with_focus_on_open(browser, live):
    """Учётка с ключом и PIN: showModal() ставит фокус на «Открыть». Цифры и Backspace с клавиатуры без
    касания панели набираются; Enter на «Открыть» PIN не шлёт (нажимает кнопку); фокус ни на чём — Enter открывает."""
    login = "pin-keys-open"
    live.add_user(login)
    pin = [("click", "#pin-set"), ("type", "#pin-password", "password-123"), ("type", "#pin-new", "2580"),
           ("type", "#pin-repeat", "2580"), ("click", "#pin-save"), server_pin_is(True)]
    focus = "(() => { document.querySelector('#lock-open').focus(); return document.activeElement.id; })()"
    keys = [("press", k) for k in ["2", "5", "9", "Backspace", "8", "0"]]
    r = browser.drive(live.url + "/", [*phone_with_key(login), *pin, *pin_locked(), ("wait", PASSKEY_READY),
        ("eval", "parts", LOCK_PARTS), ("eval", "shown", "document.activeElement.id"), ("eval", "focus", focus),
        *keys, ("eval", "dots", DOTS), ("press", "Enter"), ("eval", "after", settled(f"[{DOTS}, {LOCK_OPEN}]")),
        ("eval", "blur", "(() => { document.activeElement.blur(); return document.activeElement === document.body; })()"),
        ("press", "Enter"), ("wait", f"!{LOCK_OPEN}"), ("eval", "me", ME_STATUS)], **PHONE)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["parts"] == [True, False, True, True] and v["focus"] == "lock-open"
    assert v["dots"] == 4 and v["after"] == [4, True] and v["blur"] is True and v["me"] == 200
    assert r["sent"].count("POST /api/lock/pin") == 1, r["sent"]
    assert not known_refusals(problems(r), 423), problems(r)


@pytest.mark.parametrize("gone", ["no_pin", "pin_exhausted"])
def test_pin_taken_away_elsewhere_turns_the_pad_into_the_password(browser, live, gone):
    """Панель на экране, а PIN тем временем убрали (no_pin) или исчерпали (pin_exhausted) на другом
    устройстве: «OK» — панель уходит, поле пароля, при исчерпанном — подпись; пароль открывает."""
    login = f"pin-{gone}"
    live.add_user(login)
    if gone == "no_pin":
        thread = remove_pin_after_a_wrong_one(live, login)
        meanwhile = [*wrong("Неверный PIN"), ("wait", "fetch('/api/lock').then(r => r.json()).then(s => !s.pin)")]
    else:
        thread = None
        spend = f"""(async () => {{ const m = {API}; const left = [];
          for (let i = 0; i < 10; i++) {{ try {{ await m.api('POST', '/api/lock/pin', {{ pin: '9999' }}); }}
            catch (e) {{ left.push(e.detail.left); }} }} return left.at(-1); }})()"""
        meanwhile = [("eval", "spent", spend)]
    try:
        r = browser.drive(live.url + "/", [*phone_with_pin(login), *pin_locked(), *meanwhile,
            ("eval", "still", PIN_SHOWN), *tap("2580"), ("click", "#lock-pin-ok"),
            ("wait", "document.querySelector('#lock-pin').hidden"),
            ("eval", "parts", LOCK_PARTS), ("eval", "note", LOCK_NOTE),
            ("type", "#lock-password", "password-123"), ("click", "#lock-password-go"), ("wait", f"!{LOCK_OPEN}"),
            ("eval", "me", ME_STATUS)], **PHONE)
    finally:
        if thread:
            thread.join(5)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["still"] is True and v["parts"] == [False, True, False, False]
    assert v["note"] == ("" if gone == "no_pin" else EXHAUSTED) and v["me"] == 200
    if gone == "pin_exhausted":
        assert v["spent"] == 0
    assert not known_refusals(problems(r), 423, 403, 409), problems(r)


@pytest.mark.parametrize("width", [390, 1280])
def test_jobs_badge_counts_a_running_picture(browser, live, width):
    """Запустил картинку — у значка «1» сразу (jobs.kick), панель: «Идёт» — «Картинка · SNOFS Krea 2» с ходом,
    «Готово за час» — пусто; значок в окне и не на аватаре."""
    login = f"jobs-run{width}"
    live.add_user(login)
    live.gw.hold = True
    try:
        r = browser.drive(live.url + "/", [*photo_screen(login), ("wait", JOBS_POLLED),
            ("eval", "before", "document.querySelector('#jobs').dataset.running"),
            ("type", "#photo-prompt", "секретный кот"), ("click", "#photo-go"),
            ("wait", "document.querySelector('#jobs').dataset.running === '1'"),
            ("eval", "count", "document.querySelector('#jobs .jobs-count').textContent"),
            ("eval", "label", "document.querySelector('#jobs').getAttribute('aria-label')"),
            ("eval", "placed", JOBS_PLACED),
            ("click", "#jobs"), ("wait", is_open("#jobs-panel")),
            ("eval", "rows", JOBS_ROWS.replace("{list}", "#jobs-running")),
            ("eval", "detail", "document.querySelector('#jobs-running .jobs-detail').textContent"),
            ("eval", "finished", "document.querySelector('#jobs-finished').textContent"),
            ("eval", "inside", JOBS_SHEET_INSIDE),
            ("press", "Escape"), ("wait", "!" + is_open("#jobs-panel")),
            ("eval", "overflow", f"!({NO_OVERFLOW})")],
            width=width, mobile=width == 390)
    finally:
        live.gw.hold = False
    assert not r.get("failed"), r
    v = r["values"]
    assert v["before"] == "0" and v["count"] == "1" and v["label"] == "В работе: 1" and v["placed"]
    assert v["rows"] == [["photo", "Картинка · SNOFS Krea 2", False, "running"]]
    assert re.fullmatch(r"жду карту или генерирую · \d+:\d\d", v["detail"]), v["detail"]
    assert v["finished"] == "За час ничего не закончилось" and v["inside"] and not v["overflow"]
    assert not problems(r), problems(r)


def test_jobs_panel_shows_ready_and_opens_the_record(browser, live):
    """Готовое до открытия страницы — в «Готово за час» с точкой у значка; открытая панель снимает точку
    (и после перезагрузки: отметка на устройстве), «Открыть» ведёт в «Фото» к просмотру картинки."""
    login = "jobs-ready"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*photo_screen(login, cards=1), *reload_page(),
        ("wait", "document.querySelector('#jobs').dataset.new === '1'"),
        ("eval", "dot", "!document.querySelector('#jobs .jobs-dot').hidden"),
        ("click", "#jobs"), ("wait", is_open("#jobs-panel")),
        ("eval", "rows", JOBS_ROWS.replace("{list}", "#jobs-finished")),
        ("eval", "running", "document.querySelector('#jobs-running').textContent"),
        ("eval", "dotOpen", "document.querySelector('#jobs').dataset.new || ''"),
        ("eval", "openName", "document.querySelector('#jobs-finished .jobs-row .jobs-open').getAttribute('aria-label')"),
        ("click", "#jobs-finished .jobs-row .jobs-open"),
        ("wait", is_open("#viewer")),
        ("eval", "hash", "location.hash"), ("eval", "panel", is_open("#jobs-panel")),
        *reload_page("again"), ("wait", JOBS_POLLED),
        ("eval", "dotAfter", "document.querySelector('#jobs').dataset.new || ''")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["dot"] is True and v["rows"] == [["photo", "Картинка · SNOFS Krea 2", True, "done"]]
    assert v["running"] == "Сейчас ничего не идёт" and v["dotOpen"] == ""
    assert v["openName"] == "Открыть: Картинка · SNOFS Krea 2"
    assert v["hash"] == "#/photo" and v["panel"] is False and v["dotAfter"] == ""
    assert not problems(r), problems(r)


def test_jobs_panel_shows_overnight_result_since_last_visit(browser, live):
    login = "jobs-overnight"
    uid = live.add_user(login)
    finished = time.time() - 7200
    live_sql(live, "INSERT INTO images(id, user_id, kind, model, prompt, size, seed, state, detail, created, finished)"
                   " VALUES ('overnight', ?, 'generation', 'snofs', 'test', '832x1216', 1, 'done', '', ?, ?)",
             (uid, finished - 30, finished))
    result = browser.drive(live.url + "/", [*signin(login), ("wait", READY),
        ("wait", "document.querySelector('#jobs').dataset.new === '1'"), ("click", "#jobs"),
        ("wait", "document.querySelector('#jobs-finished .jobs-row[data-section=photo]')"),
        ("eval", "title", "document.getElementById('jobs-finished-title').textContent")],
        init="localStorage.setItem('studio-jobs-seen', String(Date.now() / 1000 - 10000))")
    assert not result.get("failed"), result
    assert result["values"]["title"] == "Готово с прошлого просмотра"
    assert not problems(result), problems(result)


def test_jobs_open_selects_records_in_every_section(browser, live):
    """#/<раздел>?id=<запись>: расшифровка, распознавание и озвучка выбраны в списке, карточка ролика
    подсвечена; ?id из адреса убран. Записи готовы за час — они же в «Готово за час»."""
    login = "jobs-open"
    uid = live.add_user(login)
    now = time.time()
    live_sql(live, "INSERT INTO transcripts(id, user_id, model, name, source_media_id, state, detail, created,"
                   " finished) VALUES ('tr-jobs', ?, 'whisperx', 'Звонок.m4a', 'nope', 'error', 'не вышло', ?, ?)",
             (uid, now - 60, now - 30))
    live_sql(live, "INSERT INTO speeches(id, user_id, model, voice, text, state, detail, created, finished)"
                   " VALUES ('sp-jobs', ?, 'qwen3-tts', 'v', 'Привет', 'error', 'не вышло', ?, ?)",
             (uid, now - 60, now - 20))
    live_sql(live, "INSERT INTO scans(id, user_id, model, name, origin, pages, state, detail, created, finished)"
                   " VALUES ('oc-jobs', ?, 'hunyuan-ocr', 'Скан.pdf', 'section', 2, 'error', 'не вышло', ?, ?)",
             (uid, now - 60, now - 25))
    live_sql(live, "INSERT INTO videos(id, user_id, connection_id, source_media_id, prompt, seconds, quality, smooth,"
                   " state, progress, detail, created, finished) VALUES ('vd-jobs', ?, 1, 'nope', '', 5, 'standard',"
                   " 1, 'failed', 0, 'ролик не получился', ?, ?)", (uid, now - 60, now - 10))
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("wait", JOBS_POLLED),
        ("eval", "badge", "document.querySelector('#jobs').dataset.new"),
        *go("transcribe?id=tr-jobs"),
        ("wait", "document.querySelector('.tr-item[data-id=\"tr-jobs\"][aria-current=true]')"),
        ("eval", "trHash", "location.hash"),
        *go("speech?id=sp-jobs"),
        ("wait", "document.querySelector('.sp-item[data-id=\"sp-jobs\"][aria-current=true]')"),
        ("eval", "spHash", "location.hash"),
        *go("ocr?id=oc-jobs"),
        ("wait", "document.querySelector('.ocr-item[data-id=\"oc-jobs\"][aria-current=true]')"),
        ("eval", "ocHash", "location.hash"),
        *go("video?id=vd-jobs"),
        ("wait", "document.querySelector('.video-card[data-id=\"vd-jobs\"].jobs-focus')"),
        ("eval", "vdHash", "location.hash"),
        ("click", "#jobs"), ("wait", is_open("#jobs-panel")),
        ("eval", "rows", JOBS_ROWS.replace("{list}", "#jobs-finished"))])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["badge"] == "1"
    assert (v["trHash"], v["spHash"], v["ocHash"], v["vdHash"]) == ("#/transcribe", "#/speech", "#/ocr", "#/video")
    assert v["rows"] == [["video", "Ролик · 5 с", True, "error"], ["speech", "Озвучка · Привет", True, "error"],
                         ["ocr", "Распознавание «Скан.pdf»", True, "error"],
                         ["transcribe", "Расшифровка «Звонок.m4a»", True, "error"]]
    assert not known_refusals(problems(r), 404), problems(r)


def test_notification_only_when_hidden_and_without_content(browser, live):
    """«Уведомления» включает флаг устройства; готовое при видимой странице — без
    уведомления, при скрытой — одно: «Студия: картинка готова», tag — id, data.href — запись, без промпта."""
    login = "notify-on"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*notify_settings(login),
        ("eval", "disabled", "document.querySelector('#notify-enabled').disabled"),
        ("click", "#notify-enabled"),
        ("wait", "document.querySelector('#notify-status').textContent.includes('включены')"),
        ("eval", "stored", "localStorage.getItem('studio-notify')"),
        picture_job("first"),
        ("wait", "document.querySelector('#jobs').dataset.new === '1' && document.querySelector('#jobs').dataset.running === '0'"),
        ("eval", "whileVisible", settled("window.shown.length")),
        hide(), picture_job("second"),
        ("wait", "window.shown.length === 1"),
        ("eval", "shown", settled("window.shown", 500)),
        show()], init=NOTIFY_INIT)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["disabled"] is False and v["stored"] == "1" and v["whileVisible"] == 0
    assert v["shown"] == [{"title": "Студия: картинка готова", "options": {
        "tag": v["second"], "renotify": True, "icon": "/static/icons/icon-192.png",
        "data": {"href": f"photo?id={v['second']}"}}}]
    assert "секретный" not in json.dumps(v["shown"], ensure_ascii=False)
    assert not problems(r), problems(r)


def test_notify_toggle_explains_a_refusal(browser, live):
    """Браузер не разрешил уведомления: переключатель снят, флага нет, слова — что сделать."""
    login = "notify-denied"
    live.add_user(login)
    r = browser.drive(live.url + "/", [("idle",), ("eval", "deny", "sessionStorage.setItem('perm', 'denied')"),
        *notify_settings(login), ("click", "#notify-enabled"),
        ("wait", "document.querySelector('#notify-status').textContent !== ''"),
        ("eval", "note", "document.querySelector('#notify-status').textContent"),
        ("eval", "checked", "document.querySelector('#notify-enabled').checked"),
        ("eval", "stored", "localStorage.getItem('studio-notify')")], init=NOTIFY_INIT)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["note"] == "Браузер запретил уведомления — разрешите их в настройках сайта"
    assert v["checked"] is False and v["stored"] is None
    assert not problems(r), problems(r)


def test_jobs_push_replaces_local_notifications_and_leaves_a_fallback(browser, live):
    """Подписанная сессия не дублирует push локальным уведомлением; без подписки локальное остаётся."""
    login = "jobs-push"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("wait", JOBS_POLLED),
        ("eval", "stub", JOBS_STUB),
        ("eval", "notify", "localStorage.setItem('studio-notify', '1')"), hide(),
        ("eval", "push", f"""(async () => {{ window.jobsOut = {{ push: true, running: [],
          finished: [job('translate', 'push-done', 'done', Date.now() / 1000)] }}; {KICK}; }})()"""),
        ("wait", "document.querySelector('#jobs').dataset.new === '1'"),
        ("eval", "withPush", "window.shown.length"),
        ("eval", "local", f"""(async () => {{ window.jobsOut = {{ push: false, running: [],
          finished: [job('speech', 'local-done', 'done', Date.now() / 1000)] }}; {KICK}; }})()"""),
        ("wait", "window.shown.length === 1"), ("eval", "shown", "window.shown"), show()], init=NOTIFY_INIT)
    assert not r.get("failed"), r
    assert r["values"]["withPush"] == 0
    assert r["values"]["shown"] == [{"title": "Студия: озвучка готова", "options": {
        "tag": "local-done", "renotify": True, "icon": "/static/icons/icon-192.png", "data": {"href": "speech?id=local-done"}}}]
    assert not problems(r), problems(r)


def test_jobs_ready_takes_a_retried_record_and_drops_a_deleted_one(browser, live):
    """FINDINGS 06:F2: повторённое задание (тот же id: «Повторить» скана, «Озвучить заново») уходит из «Готово за
    час», пока идёт, и возвращается с новым итогом и уведомлением; открытие панели берёт готовое целиком — запись,
    удалённая в разделе, уходит."""
    login = "jobs-retry"
    live.add_user(login)
    rows = """[...document.querySelectorAll('#jobs-finished .jobs-row')].map((n) => [n.dataset.id, n.dataset.state])"""
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("wait", JOBS_POLLED),
        ("eval", "stub", JOBS_STUB),
        ("eval", "notify", "localStorage.setItem('studio-notify', '1')"),
        ("eval", "failed", f"""(async () => {{ window.jobsOut = {{ running: [],
          finished: [job('ocr', 'sc', 'error', Date.now() / 1000 - 60), job('speech', 'sp', 'done', Date.now() / 1000 - 90)] }};
          {KICK}; return true; }})()"""),
        ("click", "#jobs"), ("wait", is_open("#jobs-panel")),
        ("wait", "document.querySelectorAll('#jobs-finished .jobs-row').length === 2"), hide(),
        ("eval", "retry", f"""(async () => {{ window.jobsOut = {{ running: [job('ocr', 'sc', 'running', null)], finished: [] }};
          {KICK}; return true; }})()"""),
        ("wait", "document.querySelector('#jobs-running .jobs-row[data-id=sc]')"),
        ("eval", "whileRunning", rows),
        ("eval", "done", f"""(async () => {{ window.jobsOut = {{ running: [], finished: [job('ocr', 'sc', 'done', Date.now() / 1000)] }};
          {KICK}; return true; }})()"""),
        ("wait", "document.querySelector('#jobs-finished .jobs-row[data-id=sc][data-state=done]')"),
        ("wait", "window.shown.length === 1"), ("eval", "shown", "window.shown.map((n) => n.title)"),
        ("eval", "afterDone", rows), show(),
        ("press", "Escape"), ("wait", "!" + is_open("#jobs-panel")),
        # «sp» удалили в разделе: сервер его больше не отдаёт, а опрос с since о нём молчит
        ("eval", "deleted", "window.jobsOut = { running: [], finished: [job('ocr', 'sc', 'done', Date.now() / 1000 - 5)] }"),
        ("click", "#jobs"), ("wait", is_open("#jobs-panel")),
        ("wait", "document.querySelectorAll('#jobs-finished .jobs-row').length === 1"),
        ("eval", "reopened", rows)], init=NOTIFY_INIT)
    assert not r.get("failed"), r
    v = r["values"]
    assert v["whileRunning"] == [["sp", "done"]]
    assert v["afterDone"] == [["sc", "done"], ["sp", "done"]] and v["shown"] == ["Студия: распознавание готово"]
    assert v["reopened"] == [["sc", "done"]]
    assert not problems(r), problems(r)


def test_jobs_panel_keeps_rows_and_focus_between_polls(browser, live):
    """Открытая панель на опросе не пересобирается: фокус на «Открыть» остаётся, строка того же id — тот
    же узел с новым ходом, ставшее готовым уходит из «Идёт» и встаёт сверху «Готово за час» (новое)."""
    login = "jobs-keep"
    live.add_user(login)
    r = browser.drive(live.url + "/", [*signin(login), ("wait", READY), ("wait", JOBS_POLLED),
        ("eval", "stub", JOBS_STUB),
        ("eval", "first", f"""(async () => {{ window.jobsOut = {{ running: [job('photo', 'ja', 'running', null),
          job('video', 'jb', 'running', null, {{ progress: 10 }})],
          finished: [job('speech', 'jc', 'done', Date.now() / 1000 - 120)] }}; {KICK}; return true; }})()"""),
        ("wait", "document.querySelector('#jobs').dataset.running === '2'"),
        ("click", "#jobs"), ("wait", is_open("#jobs-panel")),
        ("eval", "opened", settled("document.querySelectorAll('#jobs-panel .jobs-row').length", 500)),
        ("eval", "focus", """(() => { const b = document.querySelector('#jobs-finished .jobs-row[data-id=jc] .jobs-open');
          b.focus(); window.kept = b; window.rowB = document.querySelector('#jobs-running .jobs-row[data-id=jb]');
          return document.activeElement === b; })()"""),
        ("eval", "second", f"""(async () => {{ window.jobsOut = {{
          running: [job('video', 'jb', 'running', null, {{ progress: 50, detail: 'генерирую кадры' }})],
          finished: [job('photo', 'ja', 'done', Date.now() / 1000), job('speech', 'jc', 'done', Date.now() / 1000 - 120)] }};
          {KICK}; return true; }})()"""),
        ("wait", "document.querySelectorAll('#jobs-finished .jobs-row').length === 2"),
        ("eval", "after", """(() => { const b = window.rowB;
          return { focused: document.activeElement === window.kept, sameRow: document.querySelector('#jobs-running .jobs-row[data-id=jb]') === b,
            detail: b.querySelector('.jobs-detail').textContent,
            running: [...document.querySelectorAll('#jobs-running .jobs-row')].map((n) => n.dataset.id),
            finished: [...document.querySelectorAll('#jobs-finished .jobs-row')].map((n) => [n.dataset.id, n.dataset.state, n.classList.contains('new')]) }; })()""")])
    assert not r.get("failed"), r
    v = r["values"]
    assert v["opened"] == 3 and v["focus"] is True
    a = v["after"]
    assert a["focused"] is True and a["sameRow"] is True
    assert re.fullmatch(r"генерирую кадры · 50% · \d+:\d\d", a["detail"]), a["detail"]
    assert a["running"] == ["jb"] and [f[:2] for f in a["finished"]] == [["ja", "done"], ["jc", "done"]]
    assert a["finished"][0][2] is True
    assert not problems(r), problems(r)
