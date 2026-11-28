"""«Настройки → Защита»: сессии с «Завершить», журнал безопасности и аварийный выход на 320 и 1280 px.
Аварийный выход стирает только HTTP-кэш (Clear-Site-Data: "cache"): кэш оболочки offline и localStorage живы."""
import time
import uuid

import httpx
import pytest

import db
import security
import security_log
from test_ui_browser import READY, browser, go, live, problems, set_value, signin  # noqa: F401
from test_ui_chat_focus import focus_browser
from test_ui_webkit import pw

pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]

SHELL = "caches.keys().then(keys => keys.some(k => k.startsWith('studio-shell-')))"


@pytest.mark.parametrize('width', [320, 1280])
def test_admin_password_reset_notice_leads_to_security_and_journal_shows_collapsed_failures(browser, live, width, tmp_path):
    """После сброса пароля администратором: окно-совет один раз (закрытие снимает флаг на сервере), «Открыть
    «Защиту»» ведёт в «Защиту»; свёрнутые неудачи в журнале — одной строкой «×N»."""
    login = f'password-reset-{width}'
    uid = live.add_user(login)
    conn = db.connect(live.db_path)
    now = time.time()
    conn.execute("UPDATE users SET password_reset = ? WHERE id = ?", (now - 60, uid))
    conn.execute("INSERT INTO security_events(user_id, created, kind, detail, ip, count, first)"
                 " VALUES (?, ?, 'login_fail', 'login', '203.0.113.5', 5, ?)", (uid, now - 30, now - 600))
    conn.close()
    result = browser.drive(live.url + '/', [*signin(login), ('wait', READY),
        ('wait', "document.querySelector('#password-reset-dialog')?.open"),
        ('eval', 'overflow', 'document.documentElement.scrollWidth > innerWidth'),
        ('screenshot', str(tmp_path / f'password-reset-{width}.png'), '#password-reset-dialog'),
        ('click', '#password-reset-open'),
        ('wait', "location.hash === '#/settings/security' && !document.querySelector('#password-reset-dialog')"),
        ('wait', "document.querySelector('#security-events li[data-kind=login_fail]')"),
        ('eval', 'row', "document.querySelector('#security-events li[data-kind=login_fail]').textContent"),
        ('wait', "fetch('/api/me').then(r => r.json()).then(m => m.password_reset === null)")],
        width=width, mobile=width == 320)
    assert not result.get('failed'), result
    values = result['values']
    assert not values['overflow']
    assert '×5' in values['row'] and '203.0.113.5' in values['row']
    assert not problems(result), problems(result)


@pytest.mark.parametrize('width', [320, 1280])
def test_sessions_journal_and_emergency_exit(browser, live, width, tmp_path):
    login = f'account-security-{width}'
    uid = live.add_user(login)
    conn = db.connect(live.db_path)
    now = time.time()
    conn.execute("INSERT INTO sessions(digest, user_id, csrf, expires, renewed, seen, created, device, active)"
                 " VALUES (?, ?, 'c', ?, ?, ?, ?, 'phone', ?)", (f'phone-{width}', uid, now + 86400, now, now, now - 60, now))
    conn.close()
    rows = "document.querySelectorAll('#sessions .session').length"
    result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), ('wait', SHELL),
        ('eval', 'flag', "localStorage.setItem('studio-test-flag', '1'); true"),
        *go('settings/security'), ('wait', f'{rows} === 2'),
        ('eval', 'listed', "[...document.querySelectorAll('#sessions .session-device')].map(n => n.textContent)"),
        ('wait', "document.querySelector('#security-events li[data-kind=login]')"),
        ('eval', 'overflow', 'document.documentElement.scrollWidth > innerWidth'),
        ('eval', 'shown', "document.querySelector('.sessions-block').scrollIntoView(); true"),
        ('screenshot', str(tmp_path / f'sessions-{width}.png'), '.sessions-block'),
        ('eval', 'shown', "document.querySelector('.emergency-block').scrollIntoView(); true"),
        ('screenshot', str(tmp_path / f'emergency-{width}.png'), '.emergency-block'),
        ('click', '#sessions .session-end'), ('click', '#session-end-confirm'),
        ('wait', f"{rows} === 1 && document.querySelector('#sessions-status').textContent === 'Сессия завершена'"),
        ('eval', 'journal', "fetch('/api/me/security-events').then(r => r.json()).then(p => p.items.map(i => i.kind))"),
        ('click', '#emergency-start'),
        ('wait', "document.querySelector('#emergency-status').textContent === 'Введите пароль учётки'"),
        set_value('#emergency-password', 'wrong-password'), ('click', '#emergency-start'),
        ('click', '#emergency-confirm'),
        ('wait', "document.querySelector('#emergency-dialog .error').textContent === 'Пароль неверен'"),
        ('click', '#emergency-dialog .dialog-close'),
        set_value('#emergency-password', 'password-123'), ('click', '#emergency-start'),
        ('click', '#emergency-confirm'),
        ('wait', "location.pathname === '/login'"),
        ('eval', 'me', "fetch('/api/me').then(r => r.status)"),
        ('eval', 'shell', SHELL),
        ('eval', 'kept', "localStorage.getItem('studio-test-flag')")],
        width=width, mobile=width == 320)
    assert not result.get('failed'), result
    values = result['values']
    assert values['listed'] == ['Компьютер', 'Телефон']
    assert not values['overflow']
    assert values['journal'][:2] == ['session_end', 'login']
    assert values['me'] == 401
    assert values['shell'] is True and values['kept'] == '1'
    conn = db.connect(live.db_path)
    try:
        assert conn.execute("SELECT count(*) FROM sessions WHERE user_id = ?", (uid,)).fetchone()[0] == 0
    finally:
        conn.close()
    # ожидаемые отказы: неверный пароль аварийного выхода (403) и проверка входа после него (401)
    expected = ("status of 403 (Forbidden) (http://localhost", "/api/me/emergency)"), ("status of 401", "/api/me)")
    left = [p for p in problems(result) if not any(a in p and p.endswith(b) for a, b in expected)]
    assert not left, left


@pytest.mark.parametrize('width', [320, 1280])
def test_access_list_revokes_one_grant_and_then_everything(focus_browser, live, width, tmp_path):
    """«Доступы и ссылки»: выдачи проектов компьютера (и к папке, имени которой мост не назвал) и ссылки учётки;
    «Отозвать» по строке, «Отозвать всё» — после подтверждения."""
    login, friend_login = 'access-' + uuid.uuid4().hex[:16], 'friend-' + uuid.uuid4().hex[:16]
    uid = live.add_user(login)
    friend = live.add_user(friend_login)
    conn = db.connect(live.db_path)
    now = time.time()
    aid = conn.execute("INSERT INTO agents(user_id, name, key_hash, created) VALUES (?, 'Рабочий ПК', ?, 0)",
                       (uid, security.new_token())).lastrowid
    for project in ('0123456789abcdef', 'fedcba9876543210'):
        conn.execute("INSERT INTO project_members(agent_id, project, user_id, created) VALUES (?, ?, ?, ?)",
                     (aid, project, friend, now - 60))
    # вторая выдача — наблюдателю на сутки: роль и срок видны в строке
    conn.execute("UPDATE project_members SET role = 'viewer', expires = ? WHERE project = 'fedcba9876543210'", (now + 86400,))
    chat = 'access-chat-' + uuid.uuid4().hex
    conn.execute("INSERT INTO chats(id, user_id, title, created, updated) VALUES (?, ?, 'Отчёт за неделю', 0, 0)", (chat, uid))
    token, session = security.new_token(), str(uuid.uuid4())
    conn.execute("INSERT INTO chat_shares(id, user_id, chat_id, token_hash, token_enc, pin_hash, snapshot, created, views)"
                 " VALUES (?, ?, ?, ?, ?, 'x', '{}', ?, 3)",
                 (uuid.uuid4().hex, uid, chat, uuid.uuid4().hex, security.encrypt(token), now - 30))
    conn.execute("INSERT INTO chat_shares(id, user_id, agent_id, project, session_id, engine, token_hash, token_enc,"
                 " pin_hash, snapshot, created, label) VALUES (?, ?, ?, 'fedcba9876543210', ?, 'claude', ?, ?, 'x', '{}', ?, ?)",
                 (uuid.uuid4().hex, uid, aid, session, uuid.uuid4().hex, security.encrypt(security.new_token()),
                  now - 90, security.encrypt('Чат агента')))
    # ссылка на файл «Моих файлов»: в «Доступах и ссылках» — счётом с переходом, «Отозвать всё» её снимает
    server = conn.execute("INSERT INTO mcp_servers(user_id, name, url, secret_enc) VALUES (?, 'Файлы', 'https://x', 'x')",
                          (uid,)).lastrowid
    conn.execute("INSERT INTO file_links(id, token_hash, user_id, server_id, stamp, path_enc, name_enc, size, created,"
                 " expires) VALUES (?, ?, ?, ?, 'x', 'x', 'x', 1, ?, ?)",
                 (uuid.uuid4().hex, uuid.uuid4().hex, uid, server, now - 10, now + 3600))
    conn.close()
    engine = focus_browser.browser_type.name
    mobile = width == 320 and engine != 'firefox'
    with httpx.Client(base_url=live.url) as client:
        signed = client.post('/login', data={'login': login, 'password': 'password-123'})
        assert signed.status_code == 303
    cookie = '; '.join(f'{key}={value}' for key, value in signed.cookies.items())
    with focus_browser.new_context(viewport={'width': width, 'height': 900}, is_mobile=mobile, has_touch=mobile,
                                   extra_http_headers={'Cookie': cookie}, service_workers='block') as context:
        if engine == 'firefox':
            context.add_cookies([{'name': key, 'value': value, 'url': live.url, 'secure': True,
                                 'httpOnly': True, 'sameSite': 'Lax'} for key, value in signed.cookies.items()])
        # буфер обмена — шпион обоих путей (ClipboardItem с обещанием и writeText), без разрешений браузера
        context.add_init_script("""Object.defineProperty(navigator, 'clipboard', { configurable: true, value: {
          write: async (items) => { window.copied = ['write', await (await items[0].getType('text/plain')).text()]; },
          writeText: async (text) => { window.copied = ['writeText', text]; } } });""")
        page = context.new_page()
        page.set_default_timeout(10000)
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(live.url + '/#/settings/security')
        members, shares = page.locator('#access-members .access-member'), page.locator('#access-shares .access-share')
        pw.expect(members).to_have_count(2)
        pw.expect(members.first).to_contain_text(friend_login)
        pw.expect(members.first).to_contain_text('Рабочий ПК · проект 01234567')
        pw.expect(members.first).to_contain_text('Соавтор · Выдан')
        pw.expect(members.first).to_contain_text('бессрочно')
        pw.expect(members.nth(1)).to_contain_text('Наблюдатель · Выдан')
        pw.expect(members.nth(1)).to_contain_text(' · до ')
        pw.expect(shares).to_have_count(2)
        pw.expect(shares.first).to_contain_text('Отчёт за неделю')
        pw.expect(page.locator('#access-file-links')).to_contain_text('Действующих ссылок на файлы: 1.')
        pw.expect(page.locator('#access-file-links-open')).to_have_attribute('href', '#/myfiles?links=1')
        pw.expect(shares.first).to_contain_text('Проекты · бессрочная · открыта 3 раза')
        # FINDINGS 06:F15: из списка — к чату (обычному и на компьютере) и «Копировать ссылку»
        pw.expect(shares.first.locator('.access-open')).to_have_attribute('href', f'#/chat/{chat}')
        pw.expect(shares.nth(1)).to_contain_text('Чат агента · Рабочий ПК · проект fedcba98')
        pw.expect(shares.nth(1).locator('.access-open')).to_have_attribute(
            'href', f'#/code/{aid}/fedcba9876543210/{session}')
        copy = shares.first.locator('.access-copy')
        (copy.tap if mobile else copy.click)()
        pw.expect(page.locator('#access-status')).to_have_text('Ссылка скопирована')
        how, copied = page.evaluate('window.copied')
        assert how == 'write' and copied.endswith('/share#' + token), (how, copied)
        block = page.locator('.access-block')
        block.scroll_into_view_if_needed()
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        block.screenshot(path=str(tmp_path / f'access-{engine}-{width}.png'))
        revoke = members.first.locator('.access-revoke')
        (revoke.tap if mobile else revoke.click)()
        pw.expect(members).to_have_count(1)
        pw.expect(page.locator('#access-status')).to_have_text('Доступ отозван')
        page.locator('#access-revoke-all').click()
        pw.expect(page.locator('#access-revoke-all-dialog')).to_be_visible()
        page.locator('#access-revoke-all-confirm').click()
        pw.expect(page.locator('#access-status')).to_have_text('Все доступы и ссылки отозваны')
        pw.expect(members).to_have_count(0)
        pw.expect(shares).to_have_count(0)
        pw.expect(page.locator('#access-file-links')).to_have_text('Ссылок на файлы нет.')
        pw.expect(page.locator('#access-revoke-all')).to_be_hidden()
        journal = page.evaluate("fetch('/api/me/security-events').then(r => r.json()).then(p => p.items.map(i => i.kind))")
        assert journal[:4] == ['file_link_revoke', 'share_revoke', 'project_member_remove', 'project_member_remove']
        assert not errors, errors
    conn = db.connect(live.db_path)
    try:
        assert conn.execute("SELECT count(*) FROM project_members WHERE agent_id = ?", (aid,)).fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM chat_shares WHERE user_id = ?", (uid,)).fetchone()[0] == 0
    finally:
        conn.close()


@pytest.mark.parametrize('width', [320, 1280])
@pytest.mark.parametrize('theme', ['light', 'dark'])
def test_detailed_sessions_can_be_named_refreshed_and_ended_with_keyboard_and_touch(focus_browser, live, width, theme, tmp_path):
    engine = focus_browser.browser_type.name
    mobile = width == 320 and engine != 'firefox'
    login = 'devices-' + uuid.uuid4().hex[:16]
    uid = live.add_user(login)
    with httpx.Client(base_url=live.url) as client:
        signed = client.post('/login', data={'login': login, 'password': 'password-123'})
        assert signed.status_code == 303
        cookie = '; '.join(f'{key}={value}' for key, value in signed.cookies.items())
        conn = db.connect(live.db_path)
        now = time.time()
        other = security.new_token()
        digest = security.digest(other)
        sid = security_log.handle(digest)
        conn.execute("UPDATE users SET theme = ? WHERE id = ?", (theme, uid))
        conn.execute("INSERT INTO sessions(digest,user_id,csrf,expires,renewed,created,active,device,browser,os,model,ip)"
                     " VALUES(?,?,'c',?,?,?,?, 'phone','Safari 18.6','iOS 18.6.2','iPhone','2001:db8:85a3::8a2e:370:7334')",
                     (digest, uid, now + 86400, now, now - 3600, now - 60))
        conn.close()
        with focus_browser.new_context(viewport={'width': width, 'height': 900}, is_mobile=mobile, has_touch=mobile,
                                       extra_http_headers={'Cookie': cookie}, service_workers='block') as context:
            if engine == 'firefox':
                context.add_cookies([{'name': key, 'value': value, 'url': live.url, 'secure': True,
                                     'httpOnly': True, 'sameSite': 'Lax'} for key, value in signed.cookies.items()])
            page = context.new_page()
            page.set_default_timeout(10000)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(live.url + '/#/settings/security')
            other_row = page.locator(f'#sessions [data-id="{sid}"]')
            pw.expect(other_row).to_contain_text('Safari 18.6 · iOS 18.6.2')
            pw.expect(other_row).to_contain_text('2001:db8:85a3::8a2e:370:7334')
            pw.expect(page.locator('.session-current')).to_have_text('Это устройство')
            assert page.locator('#sessions .session-end').count() == 1
            rename = other_row.locator('.session-rename')
            (rename.tap if mobile else rename.click)()
            pw.expect(page.locator('#session-name-dialog')).to_be_visible()
            assert page.evaluate("document.activeElement.id !== 'session-name'")  # не поднимаем клавиатуру телефона
            page.locator('#session-name').fill('Личный телефон <script>window.deviceXss=1</script>')
            if mobile:
                page.locator('#session-name-save').tap()
            else:
                page.locator('#session-name').press('Enter')
            pw.expect(other_row.locator('.session-device')).to_have_text('Личный телефон <script>window.deviceXss=1</script>')
            assert page.evaluate('!window.deviceXss')
            # Пользовательское имя остаётся после обновления страницы, а браузер и модель — отдельно.
            page.reload()
            pw.expect(other_row).to_contain_text('iPhone · Safari 18.6 · iOS 18.6.2')
            pw.expect(other_row.locator('.session-device')).to_contain_text('Личный телефон')
            other_row.locator('.session-rename').click()
            page.locator('#session-name').fill('Д' * 80)
            page.locator('#session-name-save').click()
            pw.expect(other_row.locator('.session-device')).to_have_text('Д' * 80)
            other_row.scroll_into_view_if_needed()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.locator('.sessions-block').screenshot(path=str(tmp_path / f'devices-{engine}-{width}-{theme}.png'))
            # Текущую сессию тоже можно назвать; её выход остаётся отдельным действием.
            current_row = page.locator('#sessions .session').filter(has=page.locator('.session-current'))
            current_row.locator('.session-rename').click()
            page.locator('#session-name').fill('Это мой браузер')
            page.locator('#session-name-save').click()
            pw.expect(current_row.locator('.session-device')).to_have_text('Это мой браузер')
            pw.expect(current_row.locator('.session-end')).to_have_count(0)
            # Очистка имени возвращает модель; при завершении показаны сведения выбранной сессии.
            other_row.locator('.session-rename').click()
            page.locator('#session-name').fill('')
            page.locator('#session-name-save').click()
            pw.expect(other_row.locator('.session-device')).to_have_text('iPhone')
            if width == 320 and theme == 'light':
                # Запоздавший ответ «Обновить» не должен затереть имя, сохранённое следующим запросом.
                baseline = page.evaluate("fetch('/api/me/sessions').then(r => r.json())")
                held = []

                def hold_first(route):
                    if not held:
                        held.append(route)
                    else:
                        route.continue_()

                page.route('**/api/me/sessions', hold_first)
                page.locator('#sessions-refresh').click()
                pw.expect(page.locator('#sessions-refresh')).to_be_disabled()
                other_row.locator('.session-rename').click()
                page.locator('#session-name').fill('Проверенное имя')
                # Ошибка сохранения оставляет окно открытым и позволяет повторить действие.
                def fail_once(route):
                    page.unroute('**/api/me/sessions/' + sid, fail_once)
                    route.fulfill(status=503, json={'detail': {'code': 'temporary', 'message': 'Временный отказ'}})

                page.route('**/api/me/sessions/' + sid, fail_once)
                page.locator('#session-name-save').click()
                pw.expect(page.locator('#session-name-dialog .error').last).to_have_text('Временный отказ')
                pw.expect(page.locator('#session-name-save')).to_be_enabled()
                pw.expect(other_row.locator('.session-device')).to_have_text('iPhone')
                page.locator('#session-name-save').click()
                pw.expect(other_row.locator('.session-device')).to_have_text('Проверенное имя')
                assert len(held) == 1
                with page.expect_response(lambda response: response.url.endswith('/api/me/sessions')):
                    held[0].fulfill(json=baseline)
                page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
                pw.expect(other_row.locator('.session-device')).to_have_text('Проверенное имя')
                page.unroute('**/api/me/sessions', hold_first)
            other_row.locator('.session-end').click()
            pw.expect(page.locator('#session-end-dialog')).to_contain_text('Safari 18.6')
            pw.expect(page.locator('#session-end-dialog')).to_contain_text('2001:db8:85a3::8a2e:370:7334')
            page.locator('#session-end-dialog .dialog-close').click()
            pw.expect(other_row).to_be_visible()
            other_row.locator('.session-end').click()
            page.locator('#session-end-confirm').click()
            pw.expect(other_row).to_have_count(0)
            page.locator('#sessions-refresh').click()
            pw.expect(page.locator('#sessions .session')).to_have_count(1)
            assert not errors, errors
        conn = db.connect(live.db_path)
        try:
            assert conn.execute('SELECT 1 FROM sessions WHERE digest = ?', (digest,)).fetchone() is None
        finally:
            conn.close()


#: TOTP в странице (WebCrypto HMAC-SHA-1) по ключу из окна подключения — как приложение на телефоне
TOTP_FILL = r"""(async () => {
  const secret = document.querySelector('#totp-secret').textContent.replace(/\s/g, '');
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567';
  const bits = [...secret].map((c) => alphabet.indexOf(c).toString(2).padStart(5, '0')).join('');
  const key = new Uint8Array(Math.floor(bits.length / 8)).map((_, i) => parseInt(bits.slice(i * 8, i * 8 + 8), 2));
  const counter = new DataView(new ArrayBuffer(8));
  counter.setUint32(4, Math.floor(Date.now() / 30000));
  const hmac = await crypto.subtle.importKey('raw', key, { name: 'HMAC', hash: 'SHA-1' }, false, ['sign']);
  const mac = new Uint8Array(await crypto.subtle.sign('HMAC', hmac, counter.buffer));
  const at = mac[19] & 15;
  const value = (((mac[at] & 127) << 24) | (mac[at + 1] << 16) | (mac[at + 2] << 8) | mac[at + 3]) % 1000000;
  const input = document.querySelector('#totp-code');
  input.value = String(value).padStart(6, '0');
  return input.value;
})()"""


@pytest.mark.parametrize('width', [320, 1280])
def test_authenticator_app_setup_shows_qr_and_backup_codes_then_signs_in_with_a_backup_code(browser, live, width, tmp_path):
    """«Защита → Приложение-аутентификатор»: пароль, QR в canvas и ключ текстом, проверочный код, 10 резервных кодов
    один раз; следующий вход после пароля — страница кода, резервный код открывает студию."""
    login = f'totp-{width}'
    uid = live.add_user(login)
    codes = "[...document.querySelectorAll('#totp-codes code')].map(n => n.textContent)"
    result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), *go('settings/security'),
        ('wait', "document.querySelector('#totp-setup') && document.querySelector('#login-notice').checked"),
        ('click', '#login-notice'),                       # «Письмо о входе с нового устройства» — сразу, без пароля
        ('wait', "document.querySelector('#login-notice-status').textContent === 'Сохранено'"),
        ('eval', 'notice', "fetch('/api/me').then(r => r.json()).then(m => m.login_notice)"),
        set_value('#totp-setup-password', 'password-123'), ('click', '#totp-setup'),
        ('wait', "document.querySelector('#totp-dialog')?.open && document.querySelector('#totp-qr')"),
        ('eval', 'qr', "(() => { const c = document.querySelector('#totp-qr'); return [c.width, c.getBoundingClientRect().width]; })()"),
        ('eval', 'overflow', "document.querySelector('#totp-dialog').scrollWidth > document.querySelector('#totp-dialog').clientWidth"),
        ('screenshot', str(tmp_path / f'totp-setup-{width}.png'), '#totp-dialog'),
        ('eval', 'code', TOTP_FILL), ('click', '#totp-enable'),
        ('wait', "document.querySelector('#totp-codes-dialog')?.open"),
        ('eval', 'codes', codes),
        ('eval', 'keep', f"localStorage.setItem('totp-test-code', {codes}[0]); true"),
        ('click', '#totp-codes-dialog .dialog-close'),
        ('wait', "document.querySelector('#totp-on')"),
        ('eval', 'on', "document.querySelector('#totp-on').textContent"),
        ('eval', 'out', "fetch('/logout', { method: 'POST' }).then(() => location.assign('/login'))"),
        ('wait', "location.pathname === '/login' && document.querySelector('#login')"),
        ('type', '#login', login), ('type', '#password', 'password-123'), ('click', '#submit'),
        ('wait', "location.pathname === '/account/totp' && document.querySelector('#code')"),
        ('eval', 'fill', "(() => { const e = document.querySelector('#code'); e.value = localStorage.getItem('totp-test-code');"
                         " return e.value; })()"),
        ('click', '#account-form button[type=submit]'),
        ('wait', READY)],
        width=width, mobile=width == 320)
    assert not result.get('failed'), result
    values = result['values']
    assert values['notice'] is False
    assert values['qr'][0] > 100 and values['qr'][1] > 100 and not values['overflow']
    assert len(values['codes']) == 10 and all(len(c) == 11 for c in values['codes'])
    assert '10' in values['on']
    assert not problems(result), problems(result)
    conn = db.connect(live.db_path)
    try:
        assert conn.execute('SELECT count(*) FROM totp_backup WHERE user_id = ?', (uid,)).fetchone()[0] == 9
    finally:
        conn.close()
