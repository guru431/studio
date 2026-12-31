"""Управляемые медленные ответы: сначала полезный снимок, затем свежие проверки."""
import pytest

from fake_bridge import FakeMachine, T0, pid
from test_ui_desktop import desktop_browser
from test_ui_browser import READY, browser, live, code_online, code_tab_ready, go, signin, problems, CODE_MSGS

pytestmark = [pytest.mark.integration, pytest.mark.timeout(90)]
A = '11111111-1111-4111-8111-111111111111'
B = '22222222-2222-4222-8222-222222222222'


def session(title):
    return {'title': title, 'created': T0, 'modified': T0, 'messages': [
        {'id': 'm', 'role': 'assistant', 'text': title, 'steps': [], 'time': T0}]}


def test_background_markdown_preserves_sanitization_references_code_and_selection(browser, live):
    check = r'''(async () => {
      const {renderMarkdown, renderMarkdownInto} = await import('/static/js/markdown.js');
      const NativeWorker = window.Worker; let workers = 0;
      window.Worker = class extends NativeWorker { constructor(...args) { super(...args); workers++; } };
      const host = document.createElement('div'); host.className = 'md'; document.querySelector('#view').append(host);
      const block = '## Heading\n\n[Reference][ref]\n\n```python\nprint("ok")\n```\n\n'
        + '| a | b | c |\n|:---|:---:|---:|\n| one<br>two | three | four |\n\n<img src=x onerror="window.__pwned=1">\n\n';
      const text = block.repeat(80) + '[ref]: https://example.org/test\n';
      let frames = 0, watching = true;
      const tick = () => { frames++; if (watching) requestAnimationFrame(tick); }; requestAnimationFrame(tick);
      const rendered = await renderMarkdownInto(host, text); watching = false;
      const expected = document.createElement('div'); expected.append(renderMarkdown(text));
      const range = document.createRange(); range.selectNodeContents(host);
      const selection = getSelection(); selection.removeAllRanges(); selection.addRange(range);
      const result = { rendered, workers, frames, sameText: host.textContent === expected.textContent,
        references: host.querySelectorAll('a[href="https://example.org/test"][target="_blank"]').length,
        tables: host.querySelectorAll('td br').length, code: host.querySelectorAll('pre code .hljs-string').length,
        alignments: [...host.querySelectorAll('th, td')].map(cell => getComputedStyle(cell).textAlign),
        copies: host.querySelectorAll('pre .copy').length,
        safe: !host.querySelector('img,script,[onerror]') && !window.__pwned,
        selectable: selection.toString().includes('Reference') && selection.toString().includes('print("ok")') };
      selection.removeAllRanges(); host.remove(); window.Worker = NativeWorker; return result;
    })()'''
    result = browser.drive(live.url+'/', [*signin(), ('wait', READY), ('eval', 'markdown', check)])
    assert not result.get('failed'), result
    value = result['values']['markdown']
    assert value['rendered'] and value['workers'] == 1 and value['frames'] > 1, value
    assert value['sameText'] and value['safe'] and value['selectable'], value
    assert [value[key] for key in ('references', 'tables', 'code', 'copies')] == [80] * 4, value
    assert value['alignments'] == ['left', 'center', 'right'] * 160, value
    assert not problems(result), problems(result)


def test_background_markdown_cancels_replaced_work_and_falls_back_safely(browser, live):
    check = r'''(async () => {
      const {renderMarkdownInto} = await import('/static/js/markdown.js');
      const host = document.createElement('div'); document.querySelector('#view').append(host);
      const text = 'Old **answer**\n\n'.repeat(600);
      const old = renderMarkdownInto(host, text), latest = renderMarkdownInto(host, 'New answer');
      const results = await Promise.all([old, latest]);
      const replaced = !results[0] && results[1] && host.textContent.trim() === 'New answer';
      const NativeWorker = window.Worker; let terminated = false;
      document.dispatchEvent(new Event('studio-code-clear'));
      window.Worker = class { postMessage() {} terminate() { terminated = true; } };
      const pending = renderMarkdownInto(host, text);
      document.dispatchEvent(new Event('studio-code-clear'));
      const cancelled = !await pending && terminated;
      window.Worker = class { constructor() { throw new Error('Unavailable'); } };
      const raw = '<img src=x onerror="window.__pwned=1">'.repeat(300);
      const fallback = !await renderMarkdownInto(host, raw) && host.textContent === raw
        && !host.querySelector('img') && !window.__pwned;
      window.Worker = NativeWorker; host.remove(); return { replaced, cancelled, fallback };
    })()'''
    result = browser.drive(live.url+'/', [*signin(), ('wait', READY), ('eval', 'markdown', check)])
    assert not result.get('failed'), result
    assert all(result['values']['markdown'].values()), result['values']
    assert not problems(result), problems(result)


def test_offline_shell_references_only_precached_assets(browser, live):
    check = """(async () => {
      await navigator.serviceWorker.ready;
      const name = (await caches.keys()).find(name => name.startsWith('studio-shell-'));
      const cache = await caches.open(name);
      const response = await cache.match('/offline.html');
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const missing = [];
      for (const node of doc.querySelectorAll('[src],link[href]')) {
        const path = node.getAttribute('src') || node.getAttribute('href');
        if (path.startsWith('/static/') && !await cache.match(path)) missing.push(path);
      }
      return missing;
    })()"""
    result = browser.drive(live.url+'/', [*signin(), ('wait', READY), ('eval', 'missing', check)])
    assert not result.get('failed'), result
    assert result['values']['missing'] == []
    assert not problems(result), problems(result)


@pytest.mark.parametrize("route,automatic", [("/#/photo?id=test-photo", False),
                                              ("/share#test-snapshot", False),
                                              ("/account/reset#test-action", True)])
@pytest.mark.parametrize("desktop_browser", ["chromium"], indirect=True)
def test_offline_retry_preserves_navigation_url(desktop_browser, live, route, automatic):
    with desktop_browser.new_context() as context:
        signed = context.request.post(live.url + "/login", form={"login": "owner", "password": "password-123"},
                                      max_redirects=0)
        assert signed.status == 303
        page = context.new_page()
        page.set_default_timeout(10000)
        page.add_init_script("window.initialFragment = location.hash")
        if not automatic:
            page.add_init_script("addEventListener('online', event => event.stopImmediatePropagation())")
        # Из другого пути даже открытие фото на / — навигация, а не локальная смена hash.
        page.goto(live.url + "/robots.txt")
        page.evaluate("""async () => {
          await navigator.serviceWorker.register('/sw.js');
          if (!navigator.serviceWorker.controller) {
            await new Promise(resolve => navigator.serviceWorker.addEventListener('controllerchange', resolve, {once:true}));
          }
        }""")
        context.set_offline(True)
        target = live.url + route
        page.goto(target)
        page.wait_for_url(target)
        retry = page.locator("#retry")
        retry.wait_for()
        assert page.url == target
        if automatic:
            probes = []

            def health(route):
                probes.append(route.request.method)
                if len(probes) == 1:
                    route.fulfill(status=503)
                else:
                    route.continue_()

            context.route('**/health', health)
            with page.expect_event("domcontentloaded"):
                context.set_offline(False)
            assert probes[:2] == ['HEAD', 'HEAD'], probes
        else:
            context.set_offline(False)
            with page.expect_event("domcontentloaded"):
                retry.click()
        path, fragment = target.split("#")
        assert page.url.split("#")[0] == path and retry.count() == 0
        # Страница почтового действия штатно убирает секрет из адресной строки после чтения.
        assert page.evaluate("window.initialFragment") == f"#{fragment}"


@pytest.mark.parametrize("desktop_browser", ["chromium"], indirect=True)
def test_offline_shell_opens_the_address_when_the_service_answers_again(desktop_browser, live):
    """Сеть была, а служба не отвечала: события `online` не будет — офлайн-оболочка сама опрашивает `/health` и
    открывает исходный адрес, как только служба ответила."""
    with desktop_browser.new_context() as context:
        signed = context.request.post(live.url + "/login", form={"login": "owner", "password": "password-123"},
                                      max_redirects=0)
        assert signed.status == 303
        page = context.new_page()
        page.set_default_timeout(15000)
        page.add_init_script("addEventListener('online', event => event.stopImmediatePropagation())")
        page.goto(live.url + "/robots.txt")
        page.evaluate("""async () => {
          await navigator.serviceWorker.register('/sw.js');
          if (!navigator.serviceWorker.controller) {
            await new Promise(resolve => navigator.serviceWorker.addEventListener('controllerchange', resolve, {once:true}));
          }
        }""")
        context.set_offline(True)
        target = live.url + "/#/photo"
        page.goto(target)
        page.locator("#retry").wait_for()
        with page.expect_event("domcontentloaded"):
            context.set_offline(False)
        assert page.url == target and page.locator("#retry").count() == 0


def test_history_strength_includes_retired_models(browser, live):
    check = """(async () => {
      const {strengthOf} = await import('/static/js/chain.js');
      return ['lustify', 'muse', 'snofs', 'jib-moss', 'flux'].map(model => strengthOf({model, strength: 0.65}));
    })()"""
    result = browser.drive(live.url+'/', [*signin(), ('wait', READY), ('eval', 'strength', check)])
    assert not result.get('failed'), result
    assert result['values']['strength'] == [0.65, 0.65, 0.65, 0.65, None]


@pytest.mark.parametrize('width', [320, 1280])
def test_cross_project_cached_text_does_not_wait_for_catalog_but_sending_does(browser, live, width):
    login = f'perf-cross-project-{width}'
    live.add_user(login)
    machine = FakeMachine({'alpha': {'chats': {A: session('Alpha text')}},
                           'beta': {'chats': {B: session('Beta text')}}})
    aid, bridge = code_online(live, login, machine)
    alpha, beta = f'code/{aid}/{pid("alpha")}/{A}', f'code/{aid}/{pid("beta")}/{B}'
    gate = f"""(() => {{
      const original = window.fetch;
      window.__hold = false; window.__turns = 0;
      window.fetch = (url, options = {{}}) => {{
        const path = new URL(String(url), location.href).pathname;
        if (path.endsWith('/turn')) window.__turns++;
        if (window.__hold && path === '/api/code/agents/{aid}/projects/{pid('alpha')}/chats')
          return new Promise(resolve => {{ window.__release = () => resolve(original(url, options)); }});
        return original(url, options);
      }};
      return true;
    }})()"""
    try:
        result = browser.drive(live.url+'/', [*signin(login), ('wait', READY), ('eval', 'gate', gate),
            *go(alpha), code_tab_ready(A), *go(beta), code_tab_ready(B),
            ('eval', 'hold', 'window.__hold=true; true'), *go(alpha),
            ('wait', "typeof window.__release==='function' && document.querySelector('#code-feed .md')?.textContent.trim()==='Alpha text'"),
            ('eval', 'waiting', "document.querySelector('#code-chat').dataset.loaded!=='1' && document.querySelector('#code-send').disabled"),
            ('eval', 'navigation', "[...document.querySelectorAll('.code-chat-history nav > button')]"
             ".filter(button => button.getBoundingClientRect().width > 0).map(button => button.id)"),
            ('click', '#code-find'), ('wait', "document.activeElement?.id === 'code-find-input'"),
            ('eval', 'enter', "document.querySelector('#code-text').value='Do not send'; document.querySelector('#code-text').closest('form').requestSubmit(); true"),
            ('eval', 'noTurn', 'window.__turns===0'),
            ('eval', 'release', 'window.__hold=false; window.__release(); true'), code_tab_ready(A),
            ('eval', 'messages', CODE_MSGS)], width=width, mobile=width == 320, touch=width == 320)
    finally:
        bridge.stop()
    assert not result.get('failed'), result
    assert result['values']['waiting'] and result['values']['noTurn']
    assert result['values']['navigation'] == [
        'code-find', 'code-read', 'code-message-up', 'code-toggle-steps', 'code-message-down',
    ]
    assert result['values']['messages'] == [['assistant', 'Alpha text']]
    assert not problems(result), problems(result)


@pytest.mark.parametrize('direct_chat, persistent', [(False, False), (True, False), (False, True)])
def test_partial_session_list_retries_in_background(browser, live, direct_chat, persistent):
    class PartialMachine(FakeMachine):
        def _op_chats(self, req, events):
            self.listings.append(req)
            if persistent or len(self.listings) == 1:
                return {'items': [], 'complete': False}
            return super()._op_chats(req, events)

    login = f'perf-session-recovery-{int(direct_chat)}-{int(persistent)}'
    live.add_user(login)
    machine = PartialMachine({'alpha': {'chats': {A: session('Recovered session')}}})
    machine.listings = []
    machine.passive_requests = True
    aid, bridge = code_online(live, login, machine)
    tail = f'/{A}' if direct_chat else '?tab=new'
    ready = code_tab_ready(A) if direct_chat else (
        'wait', f"!!document.querySelector('#code-chats li[data-chat=\"{A}\"]')")
    if persistent:
        ready = ('wait', "document.querySelector('#code-status')?.textContent.includes('Не все сессии')")
    try:
        result = browser.drive(live.url + '/', [*signin(login), ('wait', READY),
            *go(f'code/{aid}/{pid("alpha")}{tail}'), ready,
            ('eval', 'status', "document.querySelector('#code-status').textContent")], width=1280)
    finally:
        bridge.stop()
    assert not result.get('failed'), result
    assert ('Не все сессии' in result['values']['status']) is persistent
    initial, *repeated = machine.listings
    assert not initial.get('refresh')
    assert len(repeated) == (2 if persistent else 1)
    assert all(req.get('passive') is True for req in repeated)
    assert not problems(result), problems(result)


def test_completed_summary_appears_before_slow_project_and_is_reused_on_return(browser, live):
    login = 'perf-summary'
    live.add_user(login)
    machine = FakeMachine({'alpha': {}, 'beta': {}})
    machine.project_summary = True
    _, bridge = code_online(live, login, machine)
    gate = f"""(() => {{
      const original=window.fetch; window.__summaries=0; let held=false;
      window.fetch=(url, options) => {{
        const path=new URL(String(url),location.href).pathname;
        if (path.endsWith('/summary')) {{
          window.__summaries++;
          if (!held && path.includes('/{pid('beta')}/')) {{ held=true;
            return new Promise(resolve=>window.__release=()=>resolve(original(url,options))); }}
        }}
        return original(url,options);
      }}; return true;
    }})()"""
    try:
        result = browser.drive(live.url+'/', [*signin(login), ('wait', READY), ('eval', 'gate', gate), *go('code'),
            ('wait', f"document.querySelector('#code-projects li[data-pid=\"{pid('alpha')}\"] .code-project-findings')?.textContent==='П: 0' && typeof window.__release==='function'"),
            ('eval', 'stillLoading', "document.querySelector('.code-panel-footer').getAttribute('aria-busy') === 'true'"),
            ('eval', 'release', 'window.__release(); true'),
            ('wait', "document.querySelector('#code-project-updated')?.textContent.startsWith('Обновлено:')"),
            ('eval', 'before', 'window.__summaries'), *go('photo'), ('wait', "!!document.querySelector('#photo-feed')"),
            *go('code'), ('wait', "document.querySelectorAll('#code-projects li').length===2"),
            ('eval', 'after', 'window.__summaries'), ('eval', 'cached', "document.querySelector('.code-project-findings').textContent")], width=1280)
    finally:
        bridge.stop()
    assert not result.get('failed'), result
    assert result['values']['stillLoading'] and result['values']['before'] == result['values']['after'] == 2
    assert result['values']['cached'] == 'П: 0'
    assert not problems(result), problems(result)


def test_hidden_mobile_panel_does_not_read_other_projects(browser, live):
    login='perf-hidden-panel'
    live.add_user(login)
    machine=FakeMachine({**{'alpha': {'chats': {A: session('Only selected chat')}}},
                         **{f'project-{i:02d}': {} for i in range(40)}})
    machine.project_summary=True
    aid, bridge=code_online(live,login,machine)
    try:
        result=browser.drive(live.url+'/', [*signin(login),('wait',READY),
            *go(f'code/{aid}/{pid("alpha")}/{A}'), code_tab_ready(A),
            ('eval','panelHidden',"document.querySelector('#code-panel').getBoundingClientRect().right<=0")],width=320,mobile=True)
    finally:
        bridge.stop()
    assert not result.get('failed'),result
    assert result['values']['panelHidden']
    assert not [r for r in machine.requests if r['op']=='project_summary']
    assert not problems(result),problems(result)


def test_module_alias_is_single_instance_and_settings_share_agent_read(browser,live):
    login='perf-imports-settings'
    live.add_user(login)
    gate="""(() => { const original=window.fetch; window.__agents=0;
      window.fetch=(url,options)=>{if(String(url)==='/api/agents')window.__agents++;return original(url,options)};
      return true; })()"""
    imports="""(async()=>{
      const map=JSON.parse(document.querySelector('script[type=importmap]').textContent);
      const alias=await import('/static/js/api.js'), versioned=await import(map.imports['/static/js/']+'api.js');
      return alias===versioned && !!alias.me && map.imports['/static/js/'].startsWith('/static/v/');
    })()"""
    result=browser.drive(live.url+'/',[*signin(login),('wait',READY),('eval','imports',imports),
        ('eval','gate',gate),*go('settings/code'),('wait',"!!document.querySelector('#code-defaults-save') && !!document.querySelector('#agents')"),
        ('eval','reads','window.__agents')])
    assert not result.get('failed'),result
    assert result['values']['imports'] and result['values']['reads']==1
    assert not problems(result),problems(result)


def test_failed_parameter_check_keeps_sending_disabled_until_verified_retry(browser,live):
    login='perf-state-error'
    live.add_user(login)
    machine=FakeMachine({'alpha':{'chats':{A:session('History remains readable')}}})
    aid,bridge=code_online(live,login,machine)
    gate="""(() => {const original=window.fetch;window.__deny=true;window.__turns=0;
      window.fetch=(url,options)=>{const path=new URL(String(url),location.href).pathname;
        if(path.endsWith('/turn'))window.__turns++;
        if(window.__deny&&path.endsWith('/state'))return Promise.resolve(new Response(JSON.stringify({detail:{code:'timeout',message:'Параметры недоступны'}}),{status:504,headers:{'content-type':'application/json'}}));
        return original(url,options);};return true;})()"""
    try:
        result=browser.drive(live.url+'/',[*signin(login),('wait',READY),('eval','gate',gate),
            *go(f'code/{aid}/{pid("alpha")}/{A}'),code_tab_ready(A),
            ('eval','blocked',"document.querySelector('#code-send').disabled && document.querySelector('#code-feed').textContent.includes('History remains readable')"),
            ('eval','enter',"document.querySelector('#code-text').value='Do not send';document.querySelector('#code-text').closest('form').requestSubmit();true"),
            ('eval','noTurn','window.__turns===0'),
            ('eval','retry',"window.__deny=false;const model=document.querySelector('#code-model');model.value='opus';model.dispatchEvent(new Event('change'));true"),
            ('wait',"!document.querySelector('#code-send').disabled"),
            ('eval','cleared',"!document.querySelector('#code-status').textContent.includes('Параметры недоступны')")])
    finally:
        bridge.stop()
    assert not result.get('failed'),result
    assert all(result['values'][key] for key in ('blocked','noTurn','cleared'))
    assert not [row for row in machine.requests if row['op']=='turn']


def test_changed_engine_rebuilds_cached_chat_without_duplicate_forms(browser,live):
    from test_codex import CATALOG
    login='perf-engine-change'
    live.add_user(login)
    machine=FakeMachine({'alpha':{'chats':{A:session('Alpha')}},'beta':{'chats':{B:session('Beta')}}})
    machine.codex=CATALOG
    read=machine._op_chats
    reads=[]
    def change(req,events):
        if req['project']==pid('alpha'):
            reads.append(1)
            if len(reads)==2:machine.projects['alpha']['chats'][A]['engine']='codex'
        return read(req,events)
    machine._op_chats=change
    aid,bridge=code_online(live,login,machine)
    try:
        result=browser.drive(live.url+'/',[*signin(login),('wait',READY),
            *go(f'code/{aid}/{pid("alpha")}/{A}'),code_tab_ready(A),
            *go(f'code/{aid}/{pid("beta")}/{B}'),code_tab_ready(B),
            *go(f'code/{aid}/{pid("alpha")}/{A}'),code_tab_ready(A),
            ('wait',"document.querySelector('#code-chat').dataset.engine==='codex'"),
            ('eval','forms',"[document.querySelectorAll('#code-send').length,document.querySelectorAll('#code-feed').length]")])
    finally:
        bridge.stop()
    assert not result.get('failed'),result
    assert result['values']['forms']==[1,1]
    assert not problems(result),problems(result)


def test_partial_catalog_does_not_guess_engine_of_unknown_session(browser,live):
    login='perf-partial-catalog'
    live.add_user(login)
    machine=FakeMachine({'alpha':{'chats':{A:session('Known session')}}})
    aid,bridge=code_online(live,login,machine)
    gate="""(() => {const original=window.fetch;
      window.fetch=(url,options)=>new URL(String(url),location.href).pathname.endsWith('/chats')
        ?Promise.resolve(new Response(JSON.stringify({items:[],complete:false}),{status:200,headers:{'content-type':'application/json'}}))
        :original(url,options);return true;})()"""
    try:
        result=browser.drive(live.url+'/',[*signin(login),('wait',READY),('eval','gate',gate),
            *go(f'code/{aid}/{pid("alpha")}/{B}'),
            ('wait',"document.querySelector('#code-status')?.textContent.includes('Не удалось проверить движок')"),
            ('eval','noForm',"!document.querySelector('#code-send')")])
    finally:
        bridge.stop()
    assert not result.get('failed'),result
    assert result['values']['noForm']
    assert not [row for row in machine.requests if row['op'] in ('history','state','turn')]


def test_agent_catalog_defers_markdown_libraries_and_chat_loads_each_once(browser, live):
    login = 'perf-lazy-markdown'
    live.add_user(login)
    _, bridge = code_online(live, login, FakeMachine({'alpha': {}}))
    libraries = """performance.getEntriesByType('resource').filter(row =>
      /\\/vendor\\/(marked|purify|highlight)\\.min\\.js/.test(row.name)).map(row => new URL(row.name).pathname)"""
    try:
        signed = browser.drive(live.url+'/', [*signin(login), ('wait', READY)])
        assert not signed.get('failed'), signed
        result = browser.drive(live.url+'/#/code', [('wait', READY),
            ('wait', "!!document.querySelector('#code-projects li[data-pid]')"),
            ('eval', 'catalog', libraries), *go('chat'), ('wait', "!!document.querySelector('#chat-input')"),
            ('eval', 'loaded', libraries), *go('photo'), ('wait', "!!document.querySelector('#photo-feed')"),
            *go('chat'), ('wait', "!!document.querySelector('#chat-input')"), ('eval', 'reused', libraries)], width=320)
    finally:
        bridge.stop()
    assert not result.get('failed'), result
    assert result['values']['catalog'] == []
    paths = result['values']['loaded']
    assert len(paths) == len(set(paths)) == 3
    assert all(path.startswith('/static/v/') for path in paths)
    assert result['values']['reused'] == paths
    assert not problems(result), problems(result)
