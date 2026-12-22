"""Приоритет помощников, компактное создание сессий и переключатель поиска."""
import pytest

import studio_cli
from fake_bridge import pid
from test_codex import CATALOG as CODEX
from test_ui_opencode import CATALOG as OPENCODE
from test_deepseek import CATALOG as DEEPSEEK
from test_ui_browser import (API, CODE_CHAT_A, CODE_CHAT_B, CODE_FAST_IDLE, DONE_TEXT, GATEWAY_URL, READY, TURN_DONE, browser, code_free_machine,
                             code_online, code_requests, code_send, code_session, go, live, live_sql, problems, set_value,
                             signin)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]


@pytest.mark.parametrize('width', [320, 1280])
@pytest.mark.parametrize('studio_available', [False, True])
def test_priority_saved_in_settings_orders_starters_and_selects_git_agent(browser, live, width, tmp_path, studio_available):
    login = f'agent-priority-{width}-{int(studio_available)}'
    live.add_user(login)
    machine = code_free_machine()
    machine.codex, machine.opencode, machine.deepseek = CODEX, OPENCODE, DEEPSEEK
    machine.antigravity = machine.pi = {"version": "1.0.0", "models": [{"id": "test", "label": "Test model"}],
                                      "efforts": ["high"]}
    machine.studio_install = 'ready'
    settings = studio_cli.Config(api_url=GATEWAY_URL).model_dump_json(exclude={'enabled'})
    live_sql(live, "INSERT OR REPLACE INTO studio_cli VALUES(1,1,"
             " (SELECT id FROM access_groups WHERE system_key='studio_cli'),?,NULL)", (settings,))
    if studio_available:
        live_sql(live, "INSERT INTO access_group_members SELECT g.id, u.id FROM access_groups g, users u"
                 " WHERE g.system_key='studio_cli' AND u.login=?", (login,))
    machine.script = [{'k': 'text', 'text': DONE_TEXT}, {'k': 'done', 'status': 'done'}]
    aid, server = code_online(live, login, machine)
    drawer_closed = [('wait', "document.querySelector('.code-panel').getBoundingClientRect().right <= 0")] if width == 320 else []
    studio_preferences = [
        ('eval', 'studioDefaults', """['effort', 'access'].map(field => {
          const select = document.querySelector('#code-defaults-studio-' + field);
          return select.selectedOptions[0].textContent;
        })"""),
        set_value('#code-defaults-studio-effort', 'medium'), set_value('#code-defaults-studio-access', 'plan'),
        ('click', '#code-defaults-save'),
        ('wait', "document.querySelector('#code-defaults-status').textContent.includes('сохранены')"),
    ] if studio_available else []
    studio_turn = [
        *go(f"code/{aid}/{pid('alpha')}?tab=new"), ('wait', "document.querySelector('#code-new-studio')"),
        ('click', '#code-new-studio'),
        ('wait', "document.querySelector('#code-chat')?.dataset.engine === 'studio' && "
         "document.querySelector('#code-chat')?.dataset.loaded === '1'"),
        *code_send("Проверь проект"), ('wait', "document.querySelector('#code-chat')?.dataset.running === '1'"),
        ('click', '#code-stop'), ('wait', "document.querySelector('#code-chat')?.dataset.running === '0'"),
    ] if studio_available else []
    try:
        result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), *go('settings/code'),
            ('wait', "document.querySelector('#code-engine-order-save')"),
            ('wait', "document.querySelector('#code-defaults-deepseek-model')"),
            ('eval', 'forms', "[...document.querySelectorAll('#code-defaults-rows select[id$=-model]')].map(s => s.id)"),
            ('eval', 'native', "document.querySelector('#code-defaults-deepseek-model').options[0].textContent"),
            ('eval', 'priorities', "[...document.querySelectorAll('#code-engine-order li')].map(li => li.dataset.engine)"),
            ('click', "#code-engine-order [data-engine=codex] .code-engine-up"),
            ('click', "#code-engine-order [data-engine=codex] .code-engine-up"),
            ('click', "#code-engine-order [data-engine=antigravity] .code-engine-up"),
            ('click', "#code-engine-order [data-engine=antigravity] .code-engine-up"),
            ('click', '#code-engine-order-save'),
            ('wait', "document.querySelector('#code-engine-order-status').textContent.includes('сохранён')"),
            *studio_preferences,
            ('eval', 'reload', 'location.reload()'), ('wait', READY),
            ('wait', "document.querySelector('#code-engine-order li')?.dataset.engine === 'codex'"),
            *go('code'), ('wait', "document.querySelector('#code-projects li[data-pid]')"),
            *go(f"code/{aid}/{pid('alpha')}"), ('wait', "document.querySelector('#code-new-opencode')"),
            *drawer_closed,
            ('eval', 'order', "[...document.querySelectorAll('.code-new-chat')].map(b => b.id)"),
            ('eval', 'geometry', """(() => {
              const row = document.querySelector('.code-chat-starters'), r = row.getBoundingClientRect();
              return [...row.children].every(button => {
                const b = button.getBoundingClientRect();
                const hit = document.elementFromPoint(b.left+b.width/2, b.top+b.height/2);
                const label = document.createRange();
                label.selectNodeContents(button);
                const text = label.getBoundingClientRect();
                return b.left>=r.left && b.right<=r.right+1 && button.contains(hit) && label.getClientRects().length===1
                  && text.left>=b.left && text.right<=b.right && text.top>=b.top && text.bottom<=b.bottom;
              }) && row.scrollWidth<=row.clientWidth && document.documentElement.scrollWidth<=innerWidth;
            })()"""),
            ('eval', 'rows', """(() => {
              const rows = new Map();
              for (const button of document.querySelectorAll('.code-chat-starters button')) {
                const top = button.getBoundingClientRect().top;
                rows.set(top, (rows.get(top) || 0) + 1);
              }
              return [...rows.values()];
            })()"""),
            ('eval', 'studioColor', """(() => {
              const studio = document.querySelector('#code-new-studio');
              if (!studio) return null;
              const other = document.querySelector('#code-new-codex');
              return getComputedStyle(studio).backgroundColor !== getComputedStyle(other).backgroundColor;
            })()"""), ('screenshot', str(tmp_path / f'new-sessions-{width}.png')),
            ('wait', "document.querySelector('#code-repo-status')?.textContent"), ('click', '#code-repo-status'),
            ('wait', "document.querySelector('#code-git-commit') && !document.querySelector('#code-git-commit').disabled"),
            ('click', '#code-git-commit'),
            ('wait', TURN_DONE),
            ('eval', 'engine', "document.querySelector('#code-chat').dataset.engine"),
            ('eval', 'studioSaved', f"(async () => (await {API}.api('GET', '/api/me')).code_defaults.studio)()"),
            *studio_turn],
            width=width, mobile=width == 320)
    finally:
        server.stop()
    assert not result.get('failed'), result
    expected_order = ['code-new-codex', 'code-new-chat', 'code-new-antigravity', 'code-new-opencode', 'code-new-deepseek',
                      'code-new-pi']
    if studio_available:
        expected_order.insert(1, 'code-new-studio')
        assert result['values']['studioDefaults'] == ['high', 'Автоматически']
        assert result['values']['studioSaved'] == {'priority': 2, 'model': None, 'effort': 'medium', 'access': 'plan'}
    assert result['values']['order'] == expected_order
    assert result['values']['forms'] == [f'code-defaults-{e}-model' for e in
                                         (*(['studio'] if studio_available else []),
                                          'codex', 'claude', 'opencode', 'deepseek', 'antigravity', 'pi')]
    assert result['values']['native'] == 'DeepSeek Chat'
    assert result['values']['priorities'] == ['studio', 'claude', 'codex', 'opencode', 'deepseek', 'antigravity', 'pi']
    assert result['values']['rows'] == ([4, 3] if studio_available else [3, 3]), result
    assert result['values']['studioColor'] is (True if studio_available else None), result
    assert result['values']['geometry'], result
    assert result['values']['engine'] == 'codex', result
    turn, *following = code_requests(machine, 'turn')
    assert turn['engine'] == 'codex' and turn['project'] == pid('alpha')
    if studio_available:
        [turn] = following
        assert (turn['engine'], turn['effort'], turn['access']) == ('studio', 'medium', 'plan')
    else:
        assert not following
    assert not problems(result), problems(result)


@pytest.mark.parametrize("engine,model", [("antigravity", "gemini-test"), ("pi", "provider/test")])
def test_new_agent_chat_sends_selected_model(browser, live, engine, model):
    login = f"agent-new-{engine}"
    live.add_user(login)
    machine = code_free_machine()
    machine.codex, machine.opencode, machine.deepseek = CODEX, OPENCODE, DEEPSEEK
    catalog = {"version": "1.0.0", "models": [{"id": model, "label": "Test model"}], "efforts": ["high"]}
    machine.antigravity = machine.pi = catalog
    machine.script = [{"k": "text", "text": DONE_TEXT}, {"k": "done", "status": "done"}]
    aid, server = code_online(live, login, machine)
    try:
        result = browser.drive(live.url + "/", [*signin(login), ("wait", READY), *go("code"),
            ("wait", "document.querySelector('#code-projects li[data-pid]')"), *go(f"code/{aid}/{pid('alpha')}"),
            ("wait", "document.querySelectorAll('.code-chat-starters button').length === 6"),
            ("eval", "fits", "document.documentElement.scrollWidth <= innerWidth"),
            ("click", f"#code-new-{engine}"),
            ("wait", f"document.querySelector('#code-chat')?.dataset.engine === '{engine}'"),
            ("wait", "document.querySelector('#code-chat')?.dataset.loaded === '1'"),
            set_value("#code-model", model),
            *code_send("Проверь проект"), ("wait", TURN_DONE)], width=320, mobile=True)
    finally:
        server.stop()
    assert not result.get("failed"), result
    assert result["values"]["fits"] and not problems(result), result
    [turn] = code_requests(machine, "turn")
    assert (turn["engine"], turn["model"]) == (engine, model)


@pytest.mark.parametrize('available, expected', [('opencode', 'opencode'), (None, 'claude')])
def test_auto_chat_skips_agents_missing_from_the_computer(browser, live, available, expected):
    login = f'priority-fallback-{expected}'
    live.add_user(login)
    live_sql(live, 'UPDATE users SET code_defaults = ? WHERE login = ?',
             ('{"codex":{"priority":1},"opencode":{"priority":2},"claude":{"priority":3}}', login))
    machine = code_free_machine()
    if available:
        machine.opencode = OPENCODE
    machine.script = [{'k': 'text', 'text': DONE_TEXT}, {'k': 'done', 'status': 'done'}]
    aid, server = code_online(live, login, machine)
    try:
        result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), *go('code'),
            ('wait', "document.querySelector('#code-projects li[data-pid]')"),
            *go(f"code/{aid}/{pid('alpha')}?tab=git"),
            ('wait', "document.querySelector('#code-git .code-git-branch')"), ('click', '#code-repo-status'),
            ('wait', "document.querySelector('#code-git-commit') && !document.querySelector('#code-git-commit').disabled"),
            ('click', '#code-git-commit'),
            ('wait', TURN_DONE),
            ('eval', 'engine', "document.querySelector('#code-chat').dataset.engine")])
    finally:
        server.stop()
    assert not result.get('failed'), result
    assert result['values']['engine'] == expected
    [turn] = code_requests(machine, 'turn')
    assert turn.get('engine', 'claude') == expected
    assert not problems(result), problems(result)


@pytest.mark.parametrize('width', [320, 1280])
def test_picker_recovers_external_chats_and_opens_each_engine(browser, live, width):
    login = f'external-history-{width}'
    live.add_user(login)
    ids = {engine: f"12345678-2222-4333-8444-{n:012d}" for n, engine in enumerate(
        ("claude", "codex", "opencode", "deepseek", "antigravity", "pi"))}
    machine = code_free_machine({chat: {**code_session("Архив", None, messages=[
        {"id": "one", "role": "user", "text": "Вопрос " + engine, "steps": [], "time": 1}]), "engine": engine}
        for engine, chat in ids.items()})
    machine.codex, machine.opencode, machine.deepseek = CODEX, OPENCODE, DEEPSEEK
    machine.antigravity = machine.pi = {"version": "1.0.0", "models": [{"id": "test", "label": "Test"}], "efforts": []}
    machine.passive_requests = True
    listing = machine._op_chats

    def delayed(req, events):
        if not req.get("passive"):
            return {"items": listing(req, events)["items"][:1], "complete": False}
        return listing(req, events)

    machine._op_chats = delayed
    aid, server = code_online(live, login, machine)
    actions = []
    for engine, chat in ids.items():
        if actions:
            actions.append(("click", "#code-tab-add"))
        actions.extend([("wait", "document.querySelector('#code-chat-search')"),
            set_value("#code-chat-search", engine + " архив"),
            ("wait", f"document.querySelector('#code-chats li[data-chat=\"{chat}\"]:only-child .code-chat-link')"),
            ("click", "#code-chats .code-chat-link"),
            ("wait", f"document.querySelector('#code-chat')?.dataset.engine === '{engine}' && "
                     f"document.querySelector('#code-feed .code-msg.user')?.textContent.includes('Вопрос {engine}')")])
    try:
        result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), *go('code'),
            ('wait', "document.querySelector('#code-projects li[data-pid]')"), *go(f"code/{aid}/{pid('alpha')}"),
            ('wait', "document.querySelectorAll('#code-chats li[data-chat]').length === 6"),
            ('eval', 'fits', 'document.documentElement.scrollWidth <= innerWidth'), *actions],
            width=width, mobile=width == 320, touch=width == 320, init=CODE_FAST_IDLE)
    finally:
        server.stop()
    assert not result.get('failed'), result
    assert result['values']['fits'] and not problems(result), result
    assert {r.get("engine", "claude"): r["chat"] for r in code_requests(machine, "history")} == ids


@pytest.mark.parametrize('width', [320, 1280])
def test_search_switch_is_right_of_input_and_defaults_to_titles(browser, live, width, tmp_path):
    login = f'session-search-mode-{width}'
    live.add_user(login)
    machine = code_free_machine({CODE_CHAT_A: code_session('Заголовок Needle'),
        CODE_CHAT_B: code_session('Другая сессия', messages=[
            {'id': 'one', 'role': 'user', 'text': 'Содержимое Needle', 'steps': [], 'time': 1}])})
    machine.chat_search = True
    aid, server = code_online(live, login, machine)
    rows = "[...document.querySelectorAll('#code-chats li[data-chat]')].map(e => e.dataset.chat)"
    geometry = """(() => {
      const input = document.querySelector('#code-chat-search').getBoundingClientRect();
      const mode = document.querySelector('#code-search-content').getBoundingClientRect();
      return mode.left>=input.right && Math.abs(mode.top+mode.height/2-input.top-input.height/2)<1
        && input.width>=60 && mode.right<=innerWidth && document.documentElement.scrollWidth<=innerWidth;
    })()"""
    try:
        result = browser.drive(live.url + '/', [*signin(login), ('wait', READY), *go('code'),
            ('wait', "document.querySelector('#code-projects li[data-pid]')"), *go(f"code/{aid}/{pid('alpha')}"),
            ('wait', "document.querySelectorAll('#code-chats li[data-chat]').length === 2"),
            ('eval', 'default', "document.querySelector('#code-search-content').getAttribute('aria-checked') === 'false' && document.querySelector('#code-search-content').textContent === 'По заголовкам'"),
            set_value('#code-chat-search', 'Needle'),
            ('eval', 'titles', rows), ('eval', 'geometry', geometry),
            ('click', '#code-search-content'), ('wait', "document.querySelector('.code-search-snippet')"),
            ('eval', 'contents', rows), ('eval', 'mode', "document.querySelector('#code-search-content').textContent"),
            ('eval', 'contentGeometry', geometry), ('screenshot', str(tmp_path / f'session-search-{width}.png')),
            ('click', '#code-search-content'), ('eval', 'titlesAgain', rows),
            *go('photo'), *go(f"code/{aid}/{pid('alpha')}?tab=new"),
            ('wait', "document.querySelector('#code-search-content')"),
            ('eval', 'reset', "document.querySelector('#code-search-content').getAttribute('aria-checked') === 'false'")],
            width=width, mobile=width == 320)
    finally:
        server.stop()
    assert not result.get('failed'), result
    values = result['values']
    assert all(values[key] for key in ('default', 'geometry', 'contentGeometry', 'reset'))
    assert values['titles'] == values['titlesAgain'] == [CODE_CHAT_A]
    assert set(values['contents']) == {CODE_CHAT_A, CODE_CHAT_B} and values['mode'] == 'По содержимому'
    assert len(code_requests(machine, 'chat_search')) == 1
    assert not any('Needle' in url for url in result.get('sent', []))
    assert not problems(result), problems(result)
