"""Chat links grant read access to one snapshot after a fresh, rate-limited PIN check."""
import asyncio
import dataclasses
import json
from urllib.parse import urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet

import auth
import chat_shares
import db
import main
import media
import operations
import security
import state
from conftest import erase_history, make_user, signin
from test_code import A, ALPHA, setup


def regular(s, chat_id="chat", *, user=True):
    uid = make_user(s, "owner") if user else state.DB.execute("SELECT id FROM users WHERE login='owner'").fetchone()[0]
    if user:
        signin(s, "owner")
    state.DB.execute("INSERT INTO chats(id,user_id,title,created,updated) VALUES(?,?,?,0,0)",
                     (chat_id, uid, "Private title"))
    state.DB.execute("INSERT INTO messages(id,chat_id,role,content,status,via,created)"
                     " VALUES(?,?,'user','Private question','done','server',0)", (chat_id + '-u', chat_id))
    state.DB.execute("INSERT INTO messages(id,chat_id,role,content,status,via,created)"
                     " VALUES(?,?,'assistant','**Private answer**','done','server',1)", (chat_id + '-a', chat_id))
    return f"/api/chats/{chat_id}/share", uid


def create(s, endpoint, pin="0123"):
    response = s.c.post(endpoint, json={"pin": pin})
    assert response.status_code == 201, response.text
    return response.json(), urlsplit(response.json()["url"]).fragment


def unlock(s, token, pin="0123", **headers):
    return s.c.post('/share/unlock', json={"token": token, "pin": pin}, headers=headers)


def test_new_link_is_unique_per_creation_and_chat_and_pin_is_required_every_open(studio):
    endpoint, _ = regular(studio)
    out, token = create(studio, endpoint)
    other, _ = regular(studio, "other", user=False)
    _, second = create(studio, other, "9876")
    assert token != second
    row = state.DB.execute("SELECT * FROM chat_shares WHERE chat_id='chat'").fetchone()
    assert token not in row['token_enc'].decode() and row['token_hash'] == security.digest(token)
    assert row['pin_hash'] != '0123' and security.verify_password('0123', row['pin_hash'])
    assert studio.c.get(endpoint).json() == out
    studio.c.cookies.clear()
    page = studio.c.get('/share')
    assert page.status_code == 200 and 'Private' not in page.text and 'share-pin' in page.text
    assert page.headers['cache-control'] == 'no-store' and page.headers['referrer-policy'] == 'no-referrer'
    assert studio.c.head('/share').status_code == 200
    response = unlock(studio, token)
    assert response.status_code == 200 and not response.cookies
    assert response.json()['messages'][1]['text'] == '**Private answer**'
    assert unlock(studio, token, '9876').status_code == 403
    assert unlock(studio, second, '0123').status_code == 403
    assert studio.c.get('/share/check').status_code == 405
    access = response.json()['access']
    assert studio.c.post('/share/check', json={'access': access}).status_code == 204
    assert studio.c.get('/api/chats/chat', headers={'Authorization': 'Bearer ' + access}).status_code == 401
    assert studio.c.post('/api/chats/chat/turns', json={'text': 'write'},
                         headers={'Authorization': 'Bearer ' + access}).status_code == 401


def test_links_use_the_current_allowed_domain(studio, monkeypatch):
    import site_https

    endpoint, _ = regular(studio)
    monkeypatch.setattr(state, "CFG", dataclasses.replace(state.CFG, alternate_origin="https://alt.example.test"))
    monkeypatch.setattr(site_https, "origin", lambda: "https://managed.example.test")
    managed = {"Host": "managed.example.test", "Origin": "https://managed.example.test"}
    response = studio.c.post(endpoint, json={"pin": "0123"}, headers=managed)
    assert response.status_code == 201
    url = response.json()["url"]
    assert url.startswith("https://managed.example.test/share#")
    alternate = {"Host": "alt.example.test"}
    expected = "https://alt.example.test/share#" + urlsplit(url).fragment
    assert studio.c.get(endpoint, headers=alternate).json()["url"] == expected
    share_id = state.DB.execute("SELECT id FROM chat_shares WHERE chat_id='chat'").fetchone()[0]
    assert studio.c.get(f"/api/me/access/shares/{share_id}/link", headers=alternate).json()["url"] == expected


@pytest.mark.parametrize('pin', [None, '', '123', '12345', 1234, 'abcd', '１２３４', '1234\n'])
def test_pin_must_be_exactly_four_ascii_digits(studio, pin):
    endpoint, _ = regular(studio)
    assert studio.c.post(endpoint, json={'pin': pin}).status_code == 422
    assert state.DB.execute('SELECT count(*) FROM chat_shares').fetchone()[0] == 0


def test_rotation_and_revocation_invalidate_previous_readers_and_snapshot_does_not_grow(studio):
    endpoint, _ = regular(studio)
    _, token = create(studio, endpoint)
    visitor = unlock(studio, token).json()['access']
    state.DB.execute("UPDATE messages SET content='Changed' WHERE id='chat-a'")
    assert unlock(studio, token).json()['messages'][1]['text'] == '**Private answer**'
    _, replacement = create(studio, endpoint, '5678')
    assert replacement != token and unlock(studio, token).status_code == 404
    assert studio.c.post('/share/check', json={'access': visitor}).status_code == 404
    assert unlock(studio, replacement).status_code == 403
    assert unlock(studio, replacement, '5678').json()['messages'][1]['text'] == 'Changed'
    assert studio.c.delete(endpoint).status_code == 204
    assert studio.c.get(endpoint).json() == {'enabled': False}
    assert unlock(studio, replacement, '5678').status_code == 404


def test_ownership_csrf_screen_lock_and_history_cleanup(studio):
    endpoint, uid = regular(studio)
    _, token = create(studio, endpoint)
    assert studio.c.post(endpoint, json={'pin': '0123'}, headers={auth.CSRF_HEADER: 'wrong'}).status_code == 403
    state.DB.execute("UPDATE users SET screen_lock=1, screen_lock_sections='[\"chat\"]' WHERE id=?", (uid,))
    state.DB.execute('UPDATE sessions SET seen=0')
    assert studio.c.post(endpoint, json={'pin': '0123'}).status_code == 423
    state.DB.execute('UPDATE users SET screen_lock=0 WHERE id=?', (uid,))
    make_user(studio, 'friend')
    signin(studio, 'friend')
    for method in ('GET', 'POST', 'DELETE'):
        assert studio.c.request(method, endpoint, json={'pin': '0123'}).status_code == 404
    signin(studio, 'owner')
    assert erase_history(studio).status_code == 200
    assert unlock(studio, token).status_code == 404
    assert state.DB.execute('PRAGMA foreign_key_check').fetchall() == []


def test_pin_limit_is_shared_across_addresses_persistent_and_expires(studio):
    endpoint, _ = regular(studio)
    _, token = create(studio, endpoint)
    for n in range(chat_shares.PIN_FAILS):
        assert unlock(studio, token, '9999', **{'X-Forwarded-For': f'198.51.100.{n}'}).status_code == 403
    state.DB.execute("DELETE FROM auth_attempts")
    assert unlock(studio, token).status_code == 429
    studio.clock[0] += chat_shares.LOCK_SEC + 1
    assert unlock(studio, token).status_code == 200


def test_concurrent_attempts_are_reserved_before_hashing(studio, monkeypatch):
    endpoint, _ = regular(studio)
    _, token = create(studio, endpoint)
    calls = []

    def fail(pin, stored):
        calls.append(pin)
        return False

    monkeypatch.setattr(security, 'verify_password', fail)

    async def batch():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='https://testserver') as client:
            return await asyncio.gather(*[client.post('/share/unlock', json={'token': token, 'pin': '9999'})
                                          for _ in range(12)])

    responses = studio.c.portal.call(batch)
    assert sum(r.status_code == 403 for r in responses) == chat_shares.PIN_FAILS
    assert len(calls) == chat_shares.PIN_FAILS
    assert all(r.status_code in (403, 429) for r in responses)


def test_wrong_link_ip_limit_and_cross_origin_requests_do_not_hash(studio, monkeypatch):
    endpoint, _ = regular(studio)
    _, token = create(studio, endpoint)
    assert unlock(studio, token, Origin='https://foreign.invalid').status_code == 403
    monkeypatch.setattr(chat_shares, 'IP_ATTEMPTS', 2)
    assert unlock(studio, 'x' * 43).status_code == 404
    assert unlock(studio, 'y' * 43).status_code == 404
    monkeypatch.setattr(security, 'verify_password', lambda *args: pytest.fail('rate-limited request hashed'))
    assert unlock(studio, token).status_code == 429


def test_anonymous_requests_are_bounded_even_without_content_length(studio):
    response = studio.c.post('/share/unlock', content=iter([b'{"token":"', b'x' * 5000, b'"}']),
                              headers={'content-type': 'application/json'})
    assert response.status_code == 413
    assert response.headers['cache-control'] == 'no-store'
    assert studio.c.post('/share/unlock', json={}).status_code == 422
    assert state.DB.execute('SELECT count(*) FROM chat_share_attempts').fetchone()[0] == 0


@pytest.mark.parametrize('action', ['revoke', 'disable', 'delete'])
def test_recheck_after_pin_hash_refuses_revoked_or_disabled_source(studio, monkeypatch, action):
    endpoint, uid = regular(studio)
    _, token = create(studio, endpoint)

    async def invalidate():
        if action == 'disable':
            state.DB.execute('UPDATE users SET disabled=1 WHERE id=?', (uid,))
        elif action == 'delete':
            state.DB.execute('DELETE FROM users WHERE id=?', (uid,))
        else:
            state.DB.execute('DELETE FROM chat_shares')

    def verify(*args):
        studio.c.portal.call(invalidate)
        return True

    monkeypatch.setattr(security, 'verify_password', verify)
    assert unlock(studio, token).status_code == 404
    assert state.DB.execute('SELECT count(*) FROM chat_share_visitors').fetchone()[0] == 0


def test_file_download_is_scoped_to_snapshot_and_revoked_with_it(studio):
    endpoint, uid = regular(studio)
    mid = media.save(uid, b'private document', 'text/plain', 'document.txt')
    hidden = media.save(uid, b'unshared document', 'text/plain', 'other.txt')
    state.DB.execute("INSERT INTO attachments(id,user_id,message_id,kind,name,media_id,created)"
                     " VALUES('attachment',?,'chat-u','document','document.txt',?,0)", (uid, mid))
    _, token = create(studio, endpoint)
    opened = unlock(studio, token).json()
    assert opened['messages'][0]['attachments'][0]['file'] == mid
    studio.c.cookies.clear()
    body = {'access': opened['access'], 'file': mid}
    response = studio.c.post('/share/file', json=body)
    assert response.status_code == 200 and response.content == b'private document'
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['content-disposition'].startswith('attachment;')
    assert studio.c.post('/share/file', json=body | {'file': hidden}).status_code == 404
    state.DB.execute('DELETE FROM chats')
    assert studio.c.post('/share/file', json=body).status_code == 404


def test_visitor_expires_and_disabling_account_blocks_existing_viewer(studio):
    endpoint, uid = regular(studio)
    _, token = create(studio, endpoint)
    access = unlock(studio, token).json()['access']
    state.DB.execute('UPDATE users SET disabled=1 WHERE id=?', (uid,))
    assert studio.c.post('/share/check', json={'access': access}).status_code == 404
    state.DB.execute('UPDATE users SET disabled=0 WHERE id=?', (uid,))
    studio.clock[0] += chat_shares.VIEW_SEC + 1
    # the link is alive: the reader hears «enter the PIN again», not «link unavailable»
    expired = studio.c.post('/share/check', json={'access': access})
    assert expired.status_code == 404 and expired.json()['detail']['code'] == 'share_view_expired'
    unlock(studio, token, pin='9999')                                # another visitor's attempt keeps the row
    assert studio.c.post('/share/check', json={'access': access}).json()['detail']['code'] == 'share_view_expired'
    state.DB.execute('DELETE FROM chat_shares')
    assert studio.c.post('/share/check', json={'access': access}).json()['detail']['code'] == 'share_gone'


@pytest.mark.parametrize('action', ['history', 'logout', 'lock'])
def test_creation_rechecks_source_and_session_after_hashing(studio, monkeypatch, action):
    endpoint, uid = regular(studio)
    original = security.hash_password

    async def invalidate():
        if action == 'history':
            with operations.barrier(uid):
                state.DB.execute('DELETE FROM chats')
        elif action == 'logout':
            state.DB.execute('DELETE FROM sessions')
        else:
            state.DB.execute("UPDATE users SET screen_lock=1, screen_lock_sections='[\"chat\"]'")
            state.DB.execute('UPDATE sessions SET seen=0')

    def hash_and_invalidate(pin):
        hashed = original(pin)
        studio.c.portal.call(invalidate)
        return hashed

    monkeypatch.setattr(security, 'hash_password', hash_and_invalidate)
    assert studio.c.post(endpoint, json={'pin': '0123'}).status_code == 409
    assert state.DB.execute('SELECT count(*) FROM chat_shares').fetchone()[0] == 0


def test_oversized_snapshot_does_not_replace_existing_link(studio, monkeypatch):
    endpoint, _ = regular(studio)
    _, token = create(studio, endpoint)
    monkeypatch.setattr(chat_shares, 'MAX_MESSAGES', 1)
    assert studio.c.post(endpoint, json={'pin': '4567'}).status_code == 413
    assert unlock(studio, token).status_code == 200


def test_agent_snapshot_fetches_all_pages_and_is_readable_without_bridge(studio):
    aid, machine, _ = setup(studio, pin='1357')
    endpoint = f'/api/code/agents/{aid}/projects/{ALPHA}/chats/{A}/share'
    _, token = create(studio, endpoint)
    data = unlock(studio, token).json()
    assert len(data['messages']) == 250
    assert [data['messages'][n]['text'] for n in (0, 99, 249)] == ['0', '99', '249']
    assert not {'agent_id', 'project', 'session_id'} & data.keys()
    machine.open_sessions.clear()
    assert unlock(studio, token).status_code == 200
    assert studio.c.post(endpoint, json={'pin': '1234'}).status_code == 409
    assert studio.c.delete(endpoint).status_code == 204
    assert unlock(studio, token).status_code == 404


def test_agent_link_keeps_history_images_diffs_and_order_of_text_and_steps(studio):
    """FINDINGS 07:F4: картинки истории (ссылкой {index, name}) дочитываются у моста в снимок ссылки, не вошедшие —
    заглушкой с именем; правки шагов — для диффа; порядок текста и шагов — по timeline, без id шагов. Экспорт
    картинок у моста не читает."""
    import base64
    import bridge
    from test_media import png
    aid, machine, link = setup(studio)
    machine.history_images = True
    link.hello = bridge.parse_hello(machine.hello)
    head = 'До 😀'                                                     # суррогатная пара: позиции — в UTF-16
    cut = len(head.encode('utf-16-le')) // 2
    raw = png(4, 3)
    chat = machine.projects['alpha']['chats'][A]
    chat['messages'] = [
        {'id': 'm1', 'role': 'user', 'text': 'Смотри', 'images': [{'index': 0, 'name': 'screen.png'},
                                                                 {'index': 1, 'name': 'lost.png'}]},
        {'id': 'm2', 'role': 'assistant', 'text': head + '\nПосле', 'steps': [
            {'id': 's1', 'tool': 'Edit', 'input': {'file_path': 'a.py'}, 'text': 'ok',
             'changes': [{'path': 'a.py', 'before': 'x', 'after': 'y', 'secret': 'z'}, 'junk']},
            {'id': 's2', 'tool': 'Edit', 'input': {}, 'text': 'fail', 'error': True,
             'changes': [{'path': 'b.py', 'after': 'q'}]}],
         'timeline': [{'kind': 'text', 'start': 0, 'end': cut}, {'kind': 'step', 'id': 's2'},
                      {'kind': 'step', 'id': 's1'}, {'kind': 'text', 'start': cut, 'end': cut + 6}]},
        {'id': 'm3', 'role': 'assistant', 'text': 'плохой порядок', 'steps': [{'id': 's3', 'tool': 'Bash'}],
         'timeline': [{'kind': 'text', 'start': 0, 'end': 3}]}]
    chat['image_data'] = {('m1', 0): {'mime': 'image/png', 'data': base64.b64encode(raw).decode()}}
    endpoint = f'/api/code/agents/{aid}/projects/{ALPHA}/chats/{A}/share'
    _, token = create(studio, endpoint)
    first, second, third = unlock(studio, token).json()['messages']
    assert first['images'] == [{'name': 'screen.png', 'mime': 'image/png', 'data': base64.b64encode(raw).decode()},
                               {'name': 'lost.png', 'missing': True}]
    assert second['steps'][0]['changes'] == [{'path': 'a.py', 'before': 'x', 'after': 'y'}]
    assert 'changes' not in second['steps'][1] and 'id' not in second['steps'][0]
    assert second['parts'] == [{'text': head}, {'step': 1}, {'step': 0}, {'text': '\nПосле'}]
    assert 'parts' not in third
    machine.requests.clear()
    exported = studio.c.post(endpoint[:-len('share')] + 'export', json={'format': 'md'})
    assert exported.status_code == 200 and 'Вложение: screen.png' in exported.text
    assert not [r for r in machine.requests if r['op'] == 'history_image']


def test_agent_link_without_history_images_bridge_or_budget_keeps_named_placeholders(studio, monkeypatch):
    import base64
    import bridge
    from test_media import png
    aid, machine, link = setup(studio)
    chat = machine.projects['alpha']['chats'][A]
    chat['messages'] = [
        {'id': 'm1', 'role': 'user', 'text': 'x', 'images': [{'index': 0, 'name': 'screen.png'}, {'index': 1}]}]
    chat['image_data'] = {('m1', 0): {'mime': 'image/png', 'data': base64.b64encode(png(40, 40)).decode()}}
    endpoint = f'/api/code/agents/{aid}/projects/{ALPHA}/chats/{A}/share'
    _, token = create(studio, endpoint)
    placeholders = [{'name': 'screen.png', 'missing': True}, {'missing': True}]
    assert unlock(studio, token).json()['messages'][0]['images'] == placeholders
    assert not [r for r in machine.requests if r['op'] == 'history_image']
    machine.history_images = True
    link.hello = bridge.parse_hello(machine.hello)
    monkeypatch.setattr(chat_shares, 'MAX_SNAPSHOT', 300)                # картинка в предел снимка не входит
    _, token = create(studio, endpoint, pin='4567')
    assert unlock(studio, token, pin='4567').json()['messages'][0]['images'] == placeholders
    assert [r['op'] for r in machine.requests].count('history_image') == 2


def _row(chat_id='chat'):
    return state.DB.execute('SELECT * FROM chat_shares WHERE chat_id = ?', (chat_id,)).fetchone()


def test_snapshot_is_encrypted_and_previous_code_reads_only_a_placeholder(studio):
    """FINDINGS «Снимки ссылок … открытым текстом»: переписка — только шифром STUDIO_DATA_KEY; в прежнем столбце —
    JSON-заглушка, которую прежний код (откат) отдаст вместо снимка, не упав."""
    endpoint, _ = regular(studio)
    _, token = create(studio, endpoint)
    row = _row()
    assert b'Private' not in row['sealed'] and 'Private' not in row['snapshot']
    assert 'Private answer' in security.decrypt(row['sealed'])
    old = json.loads(row['snapshot'])                      # как прежний unlock: {"access": …, **snapshot}
    assert old == chat_shares.PLACEHOLDER and isinstance(old['messages'], list)
    assert unlock(studio, token).json()['messages'][1]['text'] == '**Private answer**'


def test_plaintext_snapshots_from_before_the_step_are_sealed_at_start(studio):
    endpoint, _ = regular(studio)
    _, token = create(studio, endpoint)
    plain = json.dumps({'title': 'T', 'messages': [{'role': 'user', 'text': 'Old secret', 'attachments': []}]})
    state.DB.execute('UPDATE chat_shares SET snapshot = ?, sealed = NULL', (plain,))   # так пишет прежний код
    assert chat_shares.seal() == 1 and chat_shares.seal() == 0
    row = _row()
    assert 'Old secret' not in row['snapshot'] and 'Old secret' in security.decrypt(row['sealed'])
    assert unlock(studio, token).json()['messages'][0]['text'] == 'Old secret'


def test_changed_data_key_makes_links_unavailable_without_a_server_error(studio, monkeypatch):
    endpoint, _ = regular(studio)
    _, token = create(studio, endpoint)
    monkeypatch.setattr(state, 'CFG', dataclasses.replace(state.CFG, data_key=Fernet.generate_key().decode()))
    r = unlock(studio, token)
    assert r.status_code == 404 and r.json()['detail']['code'] == 'share_gone'
    assert state.DB.execute('SELECT count(*) FROM chat_share_visitors').fetchone()[0] == 0
    out = studio.c.get(endpoint)
    assert out.status_code == 200 and out.json()['enabled'] is True and out.json()['url'] is None
    for body in ({"preview": True}, {"expected_snapshot": "old"}, {}):
        response = studio.c.put(endpoint, json=body)
        assert response.status_code == 409 and response.json()["detail"]["code"] == "share_gone"
    assert chat_shares.seal() == 0                         # нечитаемое не перешифровывается и не падает
    assert studio.c.delete(endpoint).status_code == 204


def test_right_pin_on_an_unreadable_snapshot_is_not_counted_as_a_failure(studio, monkeypatch):
    """Ревью R6: после смены STUDIO_DATA_KEY верный PIN — «ссылка недоступна» сколько угодно раз, а не пауза
    `share_locked` после PIN_FAILS попыток; в журнал владельца — ни одного `share_pin_fail`."""
    endpoint, uid = regular(studio)
    _, token = create(studio, endpoint)
    monkeypatch.setattr(state, 'CFG', dataclasses.replace(state.CFG, data_key=Fernet.generate_key().decode()))
    for _ in range(chat_shares.PIN_FAILS + 2):
        r = unlock(studio, token)
        assert r.status_code == 404 and r.json()['detail']['code'] == 'share_gone', r.text
    row = state.DB.execute('SELECT attempts, fails FROM chat_shares').fetchone()
    assert tuple(row) == (0, 0)
    assert state.DB.execute('SELECT attempts FROM chat_share_attempts').fetchone()[0] == 0
    assert state.DB.execute("SELECT count(*) FROM security_events WHERE user_id = ? AND kind IN"
                            " ('share_pin_fail', 'share_locked')", (uid,)).fetchone()[0] == 0


def test_reasoning_is_left_out_of_a_link_unless_the_owner_includes_it(studio):
    endpoint, uid = regular(studio)
    state.DB.execute("UPDATE messages SET reasoning = 'Private draft' WHERE id = 'chat-a'")
    _, token = create(studio, endpoint)
    assert 'Private draft' not in security.decrypt(_row()['sealed'])
    assert unlock(studio, token).json()['messages'][1]['reasoning'] is None
    r = studio.c.post(endpoint, json={'pin': '0123', 'reasoning': True})
    token = urlsplit(r.json()['url']).fragment
    assert unlock(studio, token).json()['messages'][1]['reasoning'] == 'Private draft'
    # выгрузка (chat_exports) по-прежнему берёт полный снимок
    assert chat_shares.regular_snapshot(uid, 'chat')[0]['messages'][1]['reasoning'] == 'Private draft'


def test_link_carries_the_answer_plan_and_built_in_steps_without_memory_text(studio):
    """Получатель видит план ответа (`messages.todo`) и шаги встроенных инструментов, как в чате; текста памяти
    в снимке нет (шаг памяти — только действие)."""
    endpoint, _ = regular(studio)
    steps = [{'kind': 'memory', 'action': 'remember', 'text': 'Запомнила'},
             {'kind': 'ask', 'question': 'Какой город?', 'text': '{"answer": "Тула"}'},
             {'kind': 'duplicate', 'tool': 'web_search'}]
    plan = [{'text': 'Найти данные', 'status': 'done'}, {'text': 'Свести', 'status': 'in_progress'}]
    state.DB.execute("UPDATE messages SET tools=?, todo=? WHERE id='chat-a'",
                     (json.dumps(steps, ensure_ascii=False), json.dumps(plan, ensure_ascii=False)))
    _, token = create(studio, endpoint)
    answer = unlock(studio, token).json()['messages'][1]
    assert answer['todo'] == plan
    assert answer['tools'] == [{'kind': 'memory', 'action': 'remember'}, {'kind': 'ask', 'question': 'Какой город?'},
                               {'kind': 'duplicate', 'tool': 'web_search'}]
    assert 'Запомнила' not in json.dumps(answer, ensure_ascii=False)


def test_link_lifetime_defaults_to_a_week_and_expired_links_are_deleted(studio):
    endpoint, _ = regular(studio)
    out, token = create(studio, endpoint)
    assert out['expires'] == out['created'] + 7 * 86400
    access = unlock(studio, token).json()['access']
    for days in (2, 0, -1, '7', True):
        assert studio.c.post(endpoint, json={'pin': '0123', 'days': days}).status_code == 422
    studio.clock[0] += 7 * 86400 + 1
    assert studio.c.post('/share/check', json={'access': access}).status_code == 404
    assert unlock(studio, token).status_code == 404
    assert state.DB.execute('SELECT count(*) FROM chat_shares').fetchone()[0] == 0
    assert studio.c.get(endpoint).json() == {'enabled': False}
    forever = studio.c.post(endpoint, json={'pin': '0123', 'days': None}).json()
    assert forever['expires'] is None
    studio.clock[0] += 3650 * 86400
    assert unlock(studio, urlsplit(forever['url']).fragment).status_code == 200
    signin(studio, 'owner')                                # сессия владельца за десять лет истекла
    one =studio.c.post(endpoint, json={'pin': '0123', 'days': 1}).json()
    assert one['expires'] == studio.clock[0] + 86400
    assert studio.c.post(endpoint, json={'pin': '0123', 'days': 30}).json()['expires'] == studio.clock[0] + 30 * 86400


def test_owner_sees_views_last_view_and_wrong_pins(studio):
    endpoint, _ = regular(studio)
    _, token = create(studio, endpoint)
    out = studio.c.get(endpoint).json()
    assert (out['views'], out['viewed'], out['fails']) == (0, None, 0)
    assert unlock(studio, token, '9999').status_code == 403
    studio.clock[0] += 5
    assert unlock(studio, token).status_code == 200
    out = studio.c.get(endpoint).json()
    assert (out['views'], out['viewed'], out['fails']) == (1, studio.clock[0], 1)


def test_wrong_pins_are_journaled_and_the_total_limit_revokes_the_link(studio, monkeypatch):
    """FINDINGS «PIN из 4 цифр без общего предела попыток»: окно 15 минут не сбрасывает общий счёт — FAILS_MAX
    неверных PIN отзывают ссылку, владельцу — уведомление без содержимого и `share_locked` в журнале."""
    import push
    endpoint, uid = regular(studio)
    _, token = create(studio, endpoint)
    sent = []
    monkeypatch.setattr(push, 'notify_later', lambda *args, **kw: sent.append((args, kw)))
    monkeypatch.setattr(chat_shares, 'FAILS_MAX', 7)
    for n in range(7):
        if n == chat_shares.PIN_FAILS:
            studio.clock[0] += chat_shares.LOCK_SEC + 1   # пауза ссылки кончилась, общий счёт — нет
        assert unlock(studio, token, '9999', **{'X-Forwarded-For': '198.51.100.7'}).status_code in (403, 404)
    assert state.DB.execute('SELECT count(*) FROM chat_shares').fetchone()[0] == 0
    assert unlock(studio, token).status_code == 404
    rows = state.DB.execute("SELECT kind, detail, ip, count FROM security_events WHERE user_id = ? AND kind LIKE 'share_%'"
                            " ORDER BY id", (uid,)).fetchall()
    fails = [r for r in rows if r['kind'] == 'share_pin_fail']
    assert len(fails) == 1 and (fails[0]['count'], fails[0]['ip']) == (7, '198.51.100.7')
    assert [tuple(r)[:2] for r in rows if r['kind'] == 'share_locked'] == [('share_locked', 'pause'), ('share_locked', 'revoked')]
    assert len(sent) == 1 and sent[0][0][0] == uid
    assert 'Private' not in str(sent) and '0123' not in str(sent) and token not in str(sent)


def test_share_schema_migration_keeps_original_chats_and_is_idempotent(env):
    conn = db.connect(env.db_path)
    conn.executescript(db.SCHEMA.split(db.SPEECH_45, 1)[0].removesuffix(db.MEDIA_44).removesuffix(db.MCP_43).removesuffix(db.VOICE_42).removesuffix(db.CODE_41).removesuffix(db.EMAIL_40).removesuffix(db.AGENT_EVENTS_39).removesuffix(db.PROJECTS_38).removesuffix(db.DEVICES_37).removesuffix(db.SHARES_36).removesuffix(db.CHAT_35).removesuffix(db.SECURITY_34).removesuffix(db.SHARES_33) + '\nPRAGMA user_version=32;')
    conn.execute("INSERT INTO users(id,login,name,pw_hash,created) VALUES(1,'u','U','h',0)")
    conn.execute("INSERT INTO chats(id,user_id,title,created,updated) VALUES('c',1,'Keep',0,0)")
    db.migrate(conn)
    db.migrate(conn)
    assert conn.execute('SELECT title FROM chats').fetchone()[0] == 'Keep'
    assert conn.execute('SELECT count(*) FROM chat_shares').fetchone()[0] == 0
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    conn.close()
