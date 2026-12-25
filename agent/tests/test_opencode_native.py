"""Изолированный OpenCode без генерации: настоящий API, история, дети и ветвление."""

import asyncio
import http.client
import json
import os

import pytest

from studio_agent import opencode, opencode_native, opencode_rpc, projects
from studio_agent.errors import Refused

pytestmark = [pytest.mark.integration, pytest.mark.timeout(60)]


@pytest.fixture
def isolated(home, monkeypatch):
    path = opencode_rpc.find_cli()
    if path is None:
        pytest.skip('OpenCode не установлен')
    for key in ('XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME', 'TEMP', 'TMP'):
        directory = home / key.lower()
        directory.mkdir()
        monkeypatch.setenv(key, str(directory))
    for key in list(os.environ):
        if key.startswith('OPENCODE_'):
            monkeypatch.delenv(key)
    monkeypatch.setenv('OPENCODE_DISABLE_MODELS_FETCH', '1')
    monkeypatch.setenv('OPENCODE_DISABLE_AUTOUPDATE', '1')
    project = home / 'native-project'
    project.mkdir()
    return path, project


async def test_real_native_fork_children_and_acp_history_preserve_source(home, isolated):
    path, project = isolated
    targets = []
    runner = opencode.OpenCodeRunner(lambda _: None, home=home, find_cli=lambda: path)
    runner.catalog = {}
    try:
        async with opencode_native.Client(path, project) as client:
            original = (await client.request('POST', '/session', {'location': {'directory': str(project)}}))['data']
            targets.append(original['id'])
            sid = 'ses_studio_native_fixture'
            info = {**original, 'id': sid}
            messages = [{'id': 'msg_first', 'type': 'user', 'text': 'Первый вопрос', 'time': {'created': 1000}},
                        {'id': 'msg_second', 'type': 'user', 'text': 'Второй вопрос', 'time': {'created': 2000}}]
            await client.request('POST', '/experimental/session/import', {'info': info, 'messages': messages})
            targets.append(sid)
            child = (await client.request('POST', '/session', {'parentID': sid}))['data']
            assert child['parentID'] == sid
            rows, complete = await runner.chat_listing(project)
            [external] = [row for row in rows if runner.aliases.target(project, row['chat']) == sid]
            assert complete and external['tag'] is None
            chat = external['chat']
            rpc = opencode_rpc.Client(path, project)
            await rpc.connect()
            try:
                await rpc.request('session/load', {'sessionId': sid, 'cwd': str(project), 'mcpServers': [],
                    'additionalDirectories': [str(home)]})
                await rpc.request('session/set_config_option', {'sessionId': sid, 'configId': 'mode', 'value': 'plan'})
                await runner.state(project, chat)
                listed = await rpc.request('session/list', {'cwd': str(project)})
                row = next(row for row in listed['sessions'] if row['sessionId'] == sid)
                assert row['additionalDirectories'] == [str(home)]
                assert (await runner.state(project, chat))['settings']['agent_mode'] == 'plan'
            finally:
                await rpc.disconnect()
            history = await runner.history(project, chat, None, 10)
            assert [m['id'] for m in history['items']] == ['msg_first', 'msg_second']
            branch = await runner.fork_chat(project, chat, 'msg_second')
            branch_target = runner.aliases.target(project, branch['chat'])
            targets.append(branch_target)
            assert branch['draft'] == 'Второй вопрос'
            assert [m['text'] for m in (await runner.history(project, branch['chat'], None, 10))['items']] == ['Первый вопрос']
            assert (await runner.history(project, chat, None, 10)) == history
            full = await runner.fork_chat(project, chat)
            targets.append(runner.aliases.target(project, full['chat']))
            assert [m['text'] for m in (await runner.history(project, full['chat'], None, 10))['items']] == ['Первый вопрос', 'Второй вопрос']
            full_state = await runner.state(project, full['chat'])
            assert full_state['settings']['agent_mode'] == 'plan'
            assert full_state['settings']['additional_directories'] == [str(home)]
            listing = await runner.subagents(project, chat)
            assert [row['id'] for row in listing['items']] == [child['id']]
            assert listing['complete']
            assert (await runner.subagent_history(project, chat, child['id']))['items'] == []
            with pytest.raises(Refused, match='not_found'):
                await runner.subagent_history(project, chat, branch_target)
            # Порт слушает только loopback; без временного пароля доступ закрыт.
            connection = http.client.HTTPConnection('127.0.0.1', client.port, timeout=5)
            try:
                connection.request('GET', '/api/session')
                assert connection.getresponse().status == 401
            finally:
                connection.close()
    finally:
        await runner.close(final=True)
        async with opencode_native.Client(path, project) as cleanup:
            for target in reversed(targets):
                await cleanup.request('DELETE', '/session/' + target)


async def test_real_background_results_continue_parent_after_acp_end_turn(home, isolated, monkeypatch):
    """Шесть детей заканчивают работу после первого ответа родителя. Модель — локальная заглушка."""
    path, project = isolated
    names = 'ABCDEF'
    ready, release = asyncio.Event(), asyncio.Event()
    chat = '11111111-2222-4333-8444-555555555555'
    events = []

    async def provider(reader, writer):
        try:
            headers = (await reader.readuntil(b'\r\n\r\n')).decode().lower().splitlines()
            size = int(next(line.split(':')[1] for line in headers if line.startswith('content-length:')))
            request = json.loads(await reader.readexactly(size))
            messages = request['messages']
            users = '\n'.join(str(m['content']) for m in messages if m['role'] == 'user')
            delta = {'role': 'assistant', 'content': ''}
            if not request.get('tools'):
                delta['content'] = 'Test'
            elif 'child-probe-' in users and 'main-probe' not in users:
                await release.wait()
                delta['content'] = 'report-' + next(name for name in names if 'child-probe-' + name in users)
            elif not any(m['role'] == 'assistant' for m in messages):
                delta['tool_calls'] = [
                    {'index': i, 'type': 'function', 'id': 'call_' + name, 'function': {
                        'name': 'subagent', 'arguments': json.dumps({
                            'agent': 'general', 'description': 'Test ' + name, 'prompt': 'child-probe-' + name})}}
                    for i, name in enumerate(names)]
            else:
                delta['content'] = 'Final' if all('report-' + name in users for name in names) else 'Waiting'
            chunks = []
            for block, reason in [(delta, None), ({}, 'tool_calls' if 'tool_calls' in delta else 'stop')]:
                packet = {'id': 'chatcmpl-demo', 'object': 'chat.completion.chunk', 'created': 1, 'model': 'test',
                          'choices': [{'index': 0, 'delta': block, 'finish_reason': reason}]}
                if reason:
                    packet['usage'] = {'prompt_tokens': 7, 'completion_tokens': 3, 'total_tokens': 10}
                chunks.append('data: ' + json.dumps(packet) + '\n\n')
            data = (''.join(chunks) + 'data: [DONE]\n\n').encode()
            writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\nContent-Length: '
                         + str(len(data)).encode() + b'\r\n\r\n' + data)
            await writer.drain()
        finally:
            writer.close()

    def emit(frame):
        events.append(frame['e'])
        if not turn.pending or frame['e']['k'] == 'done':
            ready.set()

    async with await asyncio.start_server(provider, '127.0.0.1', 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setenv('OPENCODE_CONFIG_CONTENT', json.dumps({'model': 'local/test', 'providers': {'local': {
            'name': 'Local', 'package': '@opencode/ai/providers/openai-compatible',
            'settings': {'baseURL': f'http://127.0.0.1:{port}/v1', 'apiKey': 'dummy'},
            'models': {'test': {'name': 'Test', 'limit': {'context': 32000, 'output': 4096},
                                'capabilities': {'tools': True}}}}}}))
        runner = opencode.OpenCodeRunner(emit, home=home, find_cli=lambda: path)
        runner.start(project, projects.pid(project.name), chat, 'main-probe', 'local/test', None)
        turn = runner._turns[chat]
        try:
            await asyncio.wait_for(ready.wait(), 20)
            assert not turn.task.done() and turn.feed.text == 'Waiting'
            live = (await runner.subagents(project, chat))['items']
            assert len(live) == len(names) and all(r['status'] == 'running' for r in live)
            release.set()
            await asyncio.wait_for(turn.task, 20)
            assert events[-1]['status'] == 'done' and turn.feed.text.endswith('\n\nFinal')
            assert 'report-' not in turn.feed.text
            rows = (await runner.subagents(project, chat))['items']
            assert len(rows) == len(names) and all(r['status'] == 'completed' and r['total_tokens'] == 10
                                                  and r['duration_ms'] > 0 and r['ended_at'] > r['started_at'] for r in rows)
            saved = await runner.history(project, chat, None, 10)
            assert saved['items'][-1]['text'] == turn.feed.text
            history = await runner.subagent_history(project, chat, rows[0]['id'])
            assert history['items'][-1]['text'].startswith('report-')
        finally:
            release.set()
            await runner.close(final=True)
