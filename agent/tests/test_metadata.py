"""Кэши проверяются с управляемыми ожиданиями, отзывом и сменой настоящих путей."""
import asyncio
import _winapi
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from studio_agent import github_status, metadata, projects, project_summary, sessions, store
from studio_agent.codex import CodexRunner
from studio_agent.errors import Refused
from test_agent import make, opened, req, CHAT


def test_history_index_limits_bytes_without_losing_a_valid_older_snapshot():
    index = metadata.HistoryIndex(maximum=3, budget=10)
    for key in ("first", "second"):
        index.put(key, 1, 1, [key[0]])
    assert index.size == 10 and index.get("first", 1) == ["f"]
    index.put("third", 1, 1, ["t"])
    assert index.get("second", 1) is None
    index.put("first", 2, 2, ["длинная строка"])
    assert index.get("first", 1) == ["f"] and index.get("first", 2) is None
    index.put("first", 3, 3, [])
    assert index.size == 7
    index.clear()
    assert index.size == 0 and index.get("first", 3) is None


async def test_shared_read_survives_one_cancel_and_invalidated_read_cannot_restore_snapshot():
    clock = [0]
    cache = metadata.Cache(now=lambda: clock[0])
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def load():
        calls.append(1)
        entered.set()
        await release.wait()
        return {'value': len(calls)}

    first = asyncio.create_task(cache.get(('p', 'summary'), load, ttl=20))
    await entered.wait()
    second = asyncio.create_task(cache.get(('p', 'summary'), load, ttl=20))
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    assert await second == {'value': 1} and len(calls) == 1
    assert await cache.get(('p', 'summary'), load, ttl=20) == {'value': 1}
    clock[0] = 21
    release.clear(); entered.clear()
    old = asyncio.create_task(cache.get(('p', 'summary'), load, ttl=20))
    await entered.wait()
    cache.invalidate('p')
    release.set()
    await old
    assert cache.peek(('p', 'summary')) is None
    assert await cache.get(('p', 'summary'), load, ttl=20) == {'value': 3}


def test_catalog_reuses_scan_but_rechecks_junction_and_configuration(tmp_path, monkeypatch):
    root, outside = tmp_path / 'projects', tmp_path / 'outside'
    project = root / 'demo'
    project.mkdir(parents=True); outside.mkdir()
    cfg = store.Config(projects_root=str(root))
    clock = [0]
    cache = projects.Catalog(now=lambda: clock[0])
    scan = Mock(wraps=projects.scan_catalog)
    monkeypatch.setattr(projects, 'scan_catalog', scan)
    for _ in range(3):
        assert cache.find(cfg, projects.pid('demo')) == project
    assert scan.call_count == 1
    project.rmdir()
    _winapi.CreateJunction(str(outside), str(project))
    with pytest.raises(Refused):
        cache.find(cfg, projects.pid('demo'))
    cfg.set_project_roots([str(outside)])
    assert cache.list(cfg) == []


async def test_catalogs_are_parallel_shared_and_activity_is_not_cached(home, tmp_path, monkeypatch):
    root = tmp_path / 'projects'; (root / 'demo').mkdir(parents=True)
    agent = make(home, root)
    pid = projects.pid('demo')
    entered = [asyncio.Event(), asyncio.Event()]
    release = asyncio.Event()
    calls = [0, 0]
    live = {}

    def backend(index):
        async def chats(project):
            calls[index] += 1
            entered[index].set()
            await release.wait()
            return [{'chat': CHAT, 'title': 'metadata'}]

        async def listing(project):
            return await chats(project), True

        return SimpleNamespace(catalog={}, chat_listing=listing, live=lambda: live, activity=lambda: [])

    agent.codex, agent.opencode = backend(0), backend(1)
    monkeypatch.setattr(sessions, 'chats', lambda *args: [])
    await opened(agent)
    pending = asyncio.create_task(agent.handle(req('chats', project=pid)))
    await asyncio.gather(*(event.wait() for event in entered))
    release.set()
    assert (await pending)[0]['data']['complete']
    live[CHAT] = True
    result = (await agent.handle(req('chats', project=pid)))[0]['data']
    assert calls == [1, 1] and all(row['running'] and row['asking'] for row in result['items'])
    agent.emit({'t': 'ev', 'project': pid, 'e': {'k': 'done'}})
    await agent.handle(req('chats', project=pid))
    assert calls == [2, 2]


async def test_only_manual_refresh_asks_codex_to_reconcile_its_session_index(home, tmp_path, monkeypatch):
    root = tmp_path / 'projects'; (root / 'demo').mkdir(parents=True)
    agent = make(home, root)
    pid = projects.pid('demo')
    calls = []

    async def codex_chats(project, refresh=False):
        calls.append(('codex', refresh))
        return [], True

    async def opencode_chats(project):
        calls.append(('opencode', False))
        return [], True

    agent.codex = SimpleNamespace(catalog={}, chat_listing=codex_chats, live=lambda: {}, activity=lambda: [])
    agent.opencode = SimpleNamespace(catalog={}, chat_listing=opencode_chats, live=lambda: {}, activity=lambda: [])
    monkeypatch.setattr(sessions, 'chats', lambda *args: [])
    await opened(agent)
    assert (await agent.handle(req('chats', project=pid)))[0]['data']['complete']
    assert (await agent.handle(req('chats', project=pid, refresh=True, passive=True)))[0]['data']['complete']
    assert sorted(calls) == [('codex', False), ('opencode', False)]
    assert (await agent.handle(req('chats', project=pid, refresh=True)))[0]['data']['complete']
    assert sorted(calls) == [('codex', False), ('codex', True), ('opencode', False), ('opencode', False)]


async def test_passive_refresh_rereads_only_incomplete_engine_catalog(home, tmp_path, monkeypatch):
    root = tmp_path / 'projects'; (root / 'demo').mkdir(parents=True)
    agent = make(home, root)
    pid = projects.pid('demo')
    calls = []

    async def codex_chats(project, refresh=False):
        calls.append(refresh)
        return [{'chat': CHAT, 'title': 'Recovered catalog'}], len(calls) > 1

    claude = Mock(return_value=[])
    monkeypatch.setattr(sessions, 'chats', claude)
    agent.codex = SimpleNamespace(catalog={}, chat_listing=codex_chats, live=lambda: {}, activity=lambda: [])
    await opened(agent)
    assert not (await agent.handle(req('chats', project=pid)))[0]['data']['complete']
    result = (await agent.handle(req('chats', project=pid, refresh=True, passive=True)))[0]['data']
    assert result['complete'] and result['items'][0]['title'] == 'Recovered catalog'
    assert calls == [False, False]
    claude.assert_called_once()


async def test_catalog_timeout_keeps_shared_read_until_the_next_request(home, tmp_path, monkeypatch):
    root = tmp_path / 'projects'; (root / 'demo').mkdir(parents=True)
    agent = make(home, root)
    pid = projects.pid('demo')
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def chats(project):
        calls.append(project)
        entered.set()
        await release.wait()
        return [{'chat': CHAT, 'title': 'late catalog'}], True

    agent.codex = SimpleNamespace(catalog={}, chat_listing=chats, live=lambda: {}, activity=lambda: [])
    monkeypatch.setattr(sessions, 'chats', lambda *args: [])
    await opened(agent)
    original_timeout = asyncio.timeout
    with monkeypatch.context() as patch:
        # Срок наступает на следующем обороте цикла, без реального ожидания восьми секунд.
        patch.setattr(asyncio, 'timeout', lambda seconds: original_timeout(0 if seconds == 8 else seconds))
        partial = (await agent.handle(req('chats', project=pid)))[0]['data']
    await entered.wait()
    assert partial['complete'] is False
    assert (pid, 'chats', 'codex') in agent._metadata.pending
    release.set()
    complete = (await agent.handle(req('chats', project=pid)))[0]['data']
    assert complete['complete'] and complete['items'][0]['title'] == 'late catalog'
    assert len(calls) == 1


async def test_codex_catalog_uses_state_index_without_repair_scan(home):
    class Rpc:
        def __init__(self, *args): pass
        async def connect(self): pass
        async def disconnect(self): pass
        async def request(self, method, params):
            assert method == 'thread/list' and params['useStateDbOnly'] is True
            return {'data': []}

    runner = CodexRunner(lambda frame: None, home=home, find_cli=lambda: home / 'codex.exe', factory=Rpc)
    runner.catalog = {}
    try:
        assert await runner.chats(home) == []
    finally:
        await runner.close(final=True)


async def test_codex_catalog_fills_its_window_while_history_rpc_is_busy(home, monkeypatch):
    reading, finish = asyncio.Event(), asyncio.Event()
    monkeypatch.setattr(metadata.limits, "CHATS_MAX", 1)

    class Rpc:
        def __init__(self, *args): pass
        async def connect(self): pass
        async def disconnect(self): pass
        async def request(self, method, params):
            if method == "thread/read":
                reading.set()
                await finish.wait()
                return {}
            return {"data": [{"id": CHAT, "cwd": str(home)}], "nextCursor": "older"}

    runner = CodexRunner(lambda frame: None, home=home, find_cli=lambda: home / 'codex.exe', factory=Rpc)
    runner.catalog = {}
    history = asyncio.create_task(runner._metadata(home, "thread/read", {}))
    try:
        await reading.wait()
        rows, complete = await asyncio.wait_for(runner.chat_listing(home), timeout=0.5)
        assert complete and [row["chat"] for row in rows] == [CHAT]
    finally:
        finish.set()
        await history
        await runner.close(final=True)


async def test_code_size_is_on_demand_and_refresh_remeasures(home, tmp_path, monkeypatch):
    root = tmp_path / "projects"
    project = root / "demo"
    project.mkdir(parents=True)
    agent = make(home, root)
    await opened(agent)
    frame = req("project_summary", project=projects.pid("demo"))
    listing = req("projects")
    (home / "code-sizes-v2.json").write_text('{"%s": 999}' % projects.code_size_key(project))
    assert "last_code_bytes" not in (await agent.handle(listing))[0]["data"]["items"][0]
    assert "code_bytes" not in (await agent.handle(frame))[0]["data"]
    frame["code_size"] = True
    empty = (await agent.handle(frame))[0]["data"]
    assert empty["code_size_version"] == 3 and empty["code_bytes"] == 0
    (project / "demo.py").write_bytes(b"print()")
    assert (await agent.handle(frame))[0]["data"]["code_bytes"] == 0
    assert (await agent.handle({**frame, "refresh": True}))[0]["data"]["code_bytes"] == 7
    restarted = make(home, root)
    await opened(restarted)
    scan = Mock(return_value=None)
    monkeypatch.setattr(project_summary, "code_bytes", scan)
    cached = (await restarted.handle(listing))[0]["data"]["items"][0]
    assert cached["code_size_version"] == 3 and cached["last_code_bytes"] == 7
    scan.assert_not_called()
    assert (await restarted.handle(frame))[0]["data"]["code_bytes"] is None
    assert (await restarted.handle(listing))[0]["data"]["items"][0]["last_code_bytes"] == 7


async def test_github_does_not_block_local_summary_and_remote_reads_are_shared(home, tmp_path, monkeypatch):
    root = tmp_path / 'projects'; (root / 'demo').mkdir(parents=True)
    agent = make(home, root)
    clock = [1000]
    agent._wall = lambda: clock[0]
    pid = projects.pid('demo')
    monkeypatch.setattr(project_summary, 'read', lambda *args, **kw: {
        'changed': 0, '_github': ('main', 'a' * 40, 'test/repo')})
    read = Mock(return_value={'state': 'current', 'behind': 0, 'ahead': 0})
    monkeypatch.setattr(github_status, 'read', read)
    await opened(agent)
    first = (await agent.handle(req('project_summary', project=pid)))[0]['data']
    assert first['changed'] == 0 and first['github_pending'] is True
    second = (await agent.handle(req('project_summary', project=pid, remote=True)))[0]['data']
    assert second['github']['state'] == 'current' and read.call_count == 1
    assert second['github_checked_at'] == 1000
    assert '_github' not in second
    release = threading.Event()
    def blocked(*args, **kwargs):
        assert release.wait(2)
        return {'state':'ahead','behind':0,'ahead':1}
    read.side_effect = blocked
    clock[0] = 2000
    forced = (await agent.handle(req('project_summary', project=pid, refresh=True)))[0]['data']
    assert forced['github_pending']
    waiting = asyncio.create_task(agent.handle(req('project_summary', project=pid, remote=True)))
    await asyncio.sleep(0)
    assert not waiting.done()
    release.set()
    fresh = (await waiting)[0]['data']
    assert fresh['github_checked_at'] == 2000 and fresh['github']['state'] == 'ahead'
    assert read.call_count == 2


async def test_quota_and_catalog_go_idle_independently_and_reopen(home, monkeypatch):
    monkeypatch.setattr(metadata, "RPC_IDLE_SEC", 0)
    entered, release = asyncio.Event(), asyncio.Event()
    instances = []

    class Rpc:
        def __init__(self, *args):
            self.closed = asyncio.Event()
            instances.append(self)

        async def connect(self): pass
        async def disconnect(self): self.closed.set()
        async def request(self, method, params):
            if method == 'account/read':
                entered.set(); await release.wait()
            return {'data': []} if method == 'thread/list' else {}

    runner = CodexRunner(lambda frame: None, home=home, find_cli=lambda: home / 'codex.exe', factory=Rpc)
    runner.catalog = {}
    quota = asyncio.create_task(runner.subscription_usage(home))
    try:
        await entered.wait()
        assert await runner.chats(home) == []
        assert len(instances) == 2 and not quota.done()
        await asyncio.wait_for(instances[1].closed.wait(), 1)
        assert not instances[0].closed.is_set()
        release.set()
        assert await quota == {"account": {}, "limits": {}, "usage": {}}
        await asyncio.wait_for(instances[0].closed.wait(), 1)
        await runner.chats(home)
        await runner.subscription_usage(home)
        assert len(instances) == 4
    finally:
        release.set()
        await quota
        await runner.close(final=True)
    assert all(rpc.closed.is_set() for rpc in instances)


def test_history_index_reuses_pages_and_rejects_concurrent_source_change(monkeypatch,tmp_path):
    from test_sessions import U
    info=SimpleNamespace(last_modified=1000,file_size=100)
    source=[U('one','First')]
    calls=[]
    changing=[False]
    def read(*args,**kwargs):
        calls.append(1)
        if changing[0]: info.file_size+=1
        return list(source)
    monkeypatch.setattr(sessions,'get_session_info',lambda *args,**kwargs:info)
    monkeypatch.setattr(sessions,'get_session_messages',read)
    index=metadata.HistoryIndex()
    assert sessions.history(tmp_path,CHAT,None,30,index=index)['total']==1
    assert sessions.history(tmp_path,CHAT,1,30,index=index)['total']==1
    assert len(calls)==1
    source.append(U('two','Second')); info.file_size+=1
    assert sessions.history(tmp_path,CHAT,None,30,index=index)['total']==2
    assert len(calls)==2
    info.file_size+=1; changing[0]=True
    sessions.history(tmp_path,CHAT,None,30,index=index)
    sessions.history(tmp_path,CHAT,None,30,index=index)
    assert len(calls)==4  # Две разные ревизии вокруг чтения не попадают в индекс.


async def test_opencode_catalog_connection_is_shared_and_closed(home):
    from studio_agent.opencode import OpenCodeRunner
    opened=[]
    class Rpc:
        def __init__(self,*args):self.closed=False;self.info={};opened.append(self)
        async def connect(self):pass
        async def disconnect(self):self.closed=True
        async def request(self,method,params):
            assert method=='session/list'
            return {'sessions':[]}
    runner=OpenCodeRunner(lambda frame:None,home=home,find_cli=lambda:home/'opencode.exe',factory=Rpc)
    runner.catalog={}
    assert await runner.chats(home)==await runner.chats(home)==[]
    assert len(opened)==1 and not opened[0].closed
    await runner.close(final=True)
    assert opened[0].closed
