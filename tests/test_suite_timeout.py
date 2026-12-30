"""Срок теста в быстром наборе: зависший тест падает по сроку один раз и с именем, а не валит процесс xdist снова и
снова (`pytest_xdist_make_scheduler` в conftest.py). Набор — отдельным pytest в подпроцессе: секунды."""
import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from threading import Event, Thread

import pytest

pytestmark = pytest.mark.integration


def test_live_server_stops_with_an_open_stream(tmp_path, monkeypatch):
    import httpx
    from fastapi import FastAPI
    from starlette.responses import StreamingResponse

    import main
    from live_app import start_live_app

    app = FastAPI()
    stopped = Event()

    @app.get('/held')
    async def held():
        async def body():
            try:
                yield b'ready'
                await asyncio.Future()
            finally:
                stopped.set()

        return StreamingResponse(body())

    monkeypatch.setattr(main, 'app', app)
    live = start_live_app(tmp_path)
    try:
        with httpx.stream('GET', live.url + '/held', timeout=5) as response:
            assert response.status_code == 200 and next(response.iter_raw()) == b'ready'
            live.stop()
            assert stopped.is_set()
    finally:
        live.stop()


def _stalled_devtools(handshake_delay=None, **timeouts):
    from browser import DRIVER, find_node
    from websockets.exceptions import ConnectionClosed
    from websockets.sync.server import serve

    node = find_node()
    if not node:
        pytest.skip('нет node 22+ для драйвера DevTools')
    commands = []
    finished = Event()

    def slow_handshake(connection, request):
        # Без задержки в параметрах держим открытие до выхода драйвера.
        finished.wait(handshake_delay)

    def stall(connection):
        try:
            for message in connection:
                commands.append(json.loads(message)['method'])
        except ConnectionClosed:
            pass

    with serve(stall, '127.0.0.1', 0, process_request=slow_handshake) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            job = {'port': server.socket.getsockname()[1], 'page': 'stalled',
                   'url': 'about:blank', **timeouts}
            result = subprocess.run([node, str(DRIVER)], input=json.dumps(job),
                                    capture_output=True, encoding='utf-8', timeout=10)
        finally:
            finished.set()
            server.shutdown()
            worker.join(timeout=5)
    assert result.returncode != 0, result
    return commands, result.stderr


def test_browser_driver_reports_a_devtools_connection_timeout():
    commands, error = _stalled_devtools(timeout=100)
    assert commands == [], (commands, error)
    assert 'браузер не открыл соединение DevTools за 100 мс' in error, error


def test_browser_driver_names_the_devtools_command_that_never_replies():
    # Открытие под нагрузкой длится дольше, чем драйвер ждёт ответа на одну команду.
    commands, error = _stalled_devtools(handshake_delay=0.2, openTimeout=5000, timeout=100)
    assert commands == ['Page.enable'], (commands, error)
    assert 'нет ответа DevTools Page.enable за 100 мс' in error, error


HUNG = '''
import time
import pytest


@pytest.fixture
def hanging_fixture():
    yield
    TEARDOWN


@pytest.mark.timeout(2)
def test_hung(hanging_fixture):
    CALL


def test_fine():
    pass
'''


@pytest.mark.parametrize("phase", ["call", "teardown"])
def test_hung_test_crashes_its_worker_once(tmp_path, request, phase):
    case = HUNG.replace("CALL", "time.sleep(1000)" if phase == "call" else "pass")
    case = case.replace("TEARDOWN", "time.sleep(1000)" if phase == "teardown" else "pass")
    (tmp_path / "test_hung_case.py").write_text(case, encoding="utf-8")
    # Ускоряем тот же диагностический срок, который включает основной набор.
    diagnostic_timeout = min(1, float(request.config.getini("faulthandler_timeout")))
    (tmp_path / "pytest.ini").write_text(
        f"[pytest]\nfaulthandler_timeout = {diagnostic_timeout}\n", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parent)}     # conftest.py набора — плагином `-p conftest`
    out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "conftest", "-p", "no:cacheprovider",
                          "-n", "2", "--dist", "loadgroup", "test_hung_case.py"], cwd=tmp_path,
                         capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=120)
    passed = 1 if phase == "call" else 2  # тело уже прошло, если процесс погиб при teardown
    assert f"1 failed, {passed} passed" in out.stdout, out.stdout[-2000:]
    assert out.stdout.count("node down: Not properly terminated") == 1, out.stdout[-2000:]
    assert "crashed while running 'test_hung_case.py::test_hung'" in out.stdout, out.stdout[-2000:]
    assert 'Timeout (0:00:01)!' in out.stderr, out.stderr[-4000:]
    frame = "in test_hung" if phase == "call" else "in hanging_fixture"
    assert 'test_hung_case.py' in out.stderr and frame in out.stderr, out.stderr[-4000:]


@pytest.mark.timeout(40)
def test_failed_media_scenario_releases_its_writer_before_the_portal_closes(tmp_path):
    case = tmp_path / "test_failed_write.py"
    case.write_text('''import asyncio
import pytest


# The limit covers cold application import, the assertion, and fixture teardown.
@pytest.mark.timeout(15)
def test_failed_write(studio, write_gate):
    hold, reached, _ = write_gate
    studio.c.portal.start_task_soon(asyncio.to_thread, hold)
    assert reached.wait(2)
    raise RuntimeError("deliberate write scenario failure")
''', encoding="utf-8")
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": str(root / "tests")}
    out = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-n0", "--tb=short", "-c", str(root / "pytest.ini"),
         "-p", "conftest", "-p", "test_media", str(case)],
        cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=30)
    assert out.returncode == 1, out.stdout + out.stderr
    assert "deliberate write scenario failure" in out.stdout, out.stdout + out.stderr
    # В итог могут попасть предупреждения библиотек (ldap3 на pyasn1), но не ошибка разборки.
    assert re.search(r"\b1 failed(, \d+ warnings?)? in ", out.stdout), out.stdout + out.stderr
