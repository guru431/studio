"""Controller без Tk и трея: канал, привязка, настройка, PIN, выход — с подставными Link, привязкой и автозапуском."""

import asyncio
import http.client
import json
import pathlib
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from claude_agent_sdk import PermissionResultDeny

from fake_sdk import FakeFactory, result_ok
from studio_agent import app, autostart, enroll, projects, sessions, setup, store, turns, updater
from studio_agent.agent import Agent
from studio_agent.link import Link
from studio_agent.pin import PinStore
from turn_events import bare

pytestmark = pytest.mark.usefixtures("fast_scrypt")

MODELS = [{"id": "opus", "label": "Opus"}]


WELCOME = {"t": "welcome", "agent_id": 3, "name": "Рабочий"}


class FakeLink:
    """Канал без сети: `welcome` и `online` до `stop()`; `result` — чем кончится `run()` сам (`revoked`,
    `replaced`); `order` — список, куда пишется `stop`."""

    def __init__(self, url, key, agent, on_state, result=None, on_welcome=None, welcome=WELCOME, order=None):
        self.url, self.key, self.on_state, self.result = url, key, on_state, result
        self.on_welcome, self.welcome, self.order = on_welcome, welcome, order
        self.hello = agent.hello()
        self.stopped = False
        self.ending = None
        self._stop = asyncio.Event()

    async def run(self):
        if self.result is not None:
            self.on_state(self.result)
            return self.result
        self.on_state("connecting")
        if self.on_welcome is not None:
            self.on_welcome(self.welcome)
        self.on_state("online")
        await self._stop.wait()
        state = self.ending or "stopped"
        self.on_state(state)
        return state

    async def stop(self):
        if self.order is not None:
            self.order.append("stop")
        self.stopped = True
        self._stop.set()

    def end(self, state):
        """Студия закрыла канал (`revoked`, `replaced`); звать в цикле ядра."""
        self.ending = state
        self._stop.set()


class FakeAutostart:
    def __init__(self):
        self.calls = []

    def set_enabled(self, on):
        self.calls.append(on)

    def enabled(self):
        return bool(self.calls and self.calls[-1])


async def forever(sec):
    await asyncio.Event().wait()


def until(check, sec: float = 5):
    deadline = time.monotonic() + sec
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError("не дождались")
        time.sleep(0.002)


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "projects"
    r.mkdir()
    return r


@pytest.fixture
def configured(home, root):
    store.save_key(home, "k0")
    store.save_config(home, store.Config(agent_id=3, name="Рабочий", projects_root=str(root)))


@pytest.fixture
def make(home):
    made = []

    def build(result=None, probe=None, enroll_calls=None, sleep=forever, find_cli=lambda: None,
              cli_version=lambda p: "2.3.1", sdk=None, unenroll=lambda url, key: (204, True), welcomes=None,
              order=None, codex_factory=None, opencode_factory=None, deepseek_factory=None,
              antigravity_factory=None, pi_factory=None):
        links, probes, probe_paths, unenrolls = [], [], [], []

        def link_factory(url, key, agent, on_state, on_welcome=None, on_disabled=None):
            welcome = welcomes[min(len(links), len(welcomes) - 1)] if welcomes else WELCOME
            links.append(FakeLink(url, key, agent, on_state, result, on_welcome, welcome, order))
            links[-1].on_disabled = on_disabled
            return links[-1]

        def fake_unenroll(url, key):
            unenrolls.append((url, key))
            if order is not None:
                order.append("studio")
            return unenroll(url, key)

        async def fake_probe(root, cli_path, factory=None):
            probes.append((root, len(links)))
            probe_paths.append(cli_path)
            return (MODELS, ["low", "high"]) if probe is None else probe(len(probes))

        def fake_enroll(url, login, password, name):
            enroll_calls.append((url, login, name)) if enroll_calls is not None else None
            return 7, "k", login.strip().lower()

        extra = {"sdk_factory": sdk} if sdk is not None else {}
        ctrl = app.Controller(home, link_factory=link_factory, find_cli=find_cli, cli_version=cli_version,
                              probe=fake_probe, enroll_fn=fake_enroll, unenroll_fn=fake_unenroll,
                              autostart=FakeAutostart(), sleep=sleep, codex_factory=codex_factory,
                              opencode_factory=opencode_factory, deepseek_factory=deepseek_factory,
                              antigravity_factory=antigravity_factory, pi_factory=pi_factory, **extra)
        ctrl.links, ctrl.probes, ctrl.probe_paths, ctrl.unenrolls = links, probes, probe_paths, unenrolls
        made.append(ctrl)
        return ctrl

    yield build
    for ctrl in made:
        ctrl.quit()


def test_installed_turn_limit_is_migrated_before_startup(make, configured, home):
    path = home / store.CONFIG
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.pop("max_turns_revision")
    raw["max_turns"] = 8
    path.write_text(json.dumps(raw), encoding="utf-8")
    ctrl = make()
    assert store.load_config(home).max_turns == 12
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.agent.cfg.max_turns == ctrl.runner.max_turns == 12


def test_studio_version_follows_current_channel_and_is_not_saved(make, configured, home):
    ctrl = make(welcomes=[{"t": "welcome", "studio_version": "0.1.0"},
                          {"t": "welcome", "studio_version": "0.2.0"},
                          {"t": "welcome"},
                          {"t": "welcome", "studio_version": "bad\nversion"}])
    before = store.load_config(home)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.studio_version == "0.1.0"
    ctrl._on_welcome(ctrl._gen - 1, {"studio_version": "9.9.9"}, key=ctrl.links[0].key)
    assert ctrl.studio_version == "0.1.0"
    for count, expected in ((2, "0.2.0"), (3, None), (4, None)):
        ctrl.restart_link()
        until(lambda: len(ctrl.links) == count and ctrl.state == "online")
        assert ctrl.studio_version == expected
    assert store.load_config(home) == before
    ctrl.quit()
    assert ctrl.studio_version is None


def form(root, **kw):
    return {"url": "https://studio.example.com", "login": "", "password": "", "name": "Рабочий",
            "projects_root": str(root), "pin": "", "pin2": "", "no_pin": False, "autostart": True, **kw}


def test_local_desktop_permission_is_applied_live_and_restored_on_restart(make, configured, home):
    ctrl = make()
    ctrl.start()
    until(lambda: ctrl.state == 'online')
    assert not ctrl.agent.desktop.status()['enabled']
    links = len(ctrl.links)
    ctrl.set_desktop_enabled(True)
    assert ctrl.agent.desktop.status()['enabled'] and store.load_config(home).desktop_enabled
    assert len(ctrl.links) == links
    ctrl.quit()
    restarted = make()
    restarted.start()
    until(lambda: restarted.state == 'online')
    assert restarted.agent.desktop.status()['enabled']
    restarted.set_desktop_enabled(False)
    assert not restarted.agent.desktop.status()['enabled'] and not store.load_config(home).desktop_enabled


def test_update_waits_for_each_backend(make, home):
    from types import SimpleNamespace

    ctrl = make()
    backends = [turns.Runner(lambda event: None, choices=store.Choices(home), cli_path=None) for _ in range(3)]
    ctrl.runner, ctrl.codex, ctrl.opencode = backends
    assert ctrl._update_active() is False
    for backend in backends:
        backend._turns['chat'] = SimpleNamespace(asks={})
        assert ctrl._update_active() is True
        backend._turns.clear()
    assert ctrl._update_active() is False


async def test_update_preserves_a_write_across_reconnect_and_can_restart_with_a_pending_read(make, home, monkeypatch):
    ctrl = make()
    ctrl.runner = turns.Runner(lambda event: None, choices=store.Choices(home), cli_path=None)
    agent = ctrl.agent = Agent(store.Config(), PinStore(home), ctrl.runner, cc_version="", models=[], efforts=[])
    session = "a" * 32
    read_started, write_started = asyncio.Event(), asyncio.Event()
    finish_read, finish_write = asyncio.Event(), asyncio.Event()
    waiting, recheck, read_cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    actions = []

    async def read(frame, after):
        read_started.set()
        try:
            await finish_read.wait()
        except asyncio.CancelledError:
            read_cancelled.set()
            raise
        return {"items": []}

    async def write(frame, after):
        write_started.set()
        await finish_write.wait()
        return {}

    async def sleep(seconds):
        waiting.set()
        await recheck.wait()

    monkeypatch.setattr(agent, "_op_chats", read)
    monkeypatch.setattr(agent, "_op_save", write)
    agent.updater = updater.Updater(home, ctrl._update_active, lambda: actions.append("quit"),
                                    prepare_fn=lambda h, release: home, launch_fn=lambda stage, h: actions.append("launch"),
                                    sleep=sleep, holds=ctrl._update_holds)
    previous_link = ctrl._link = Link("https://studio.example", "key", agent)
    queue = asyncio.Queue()
    previous_link._queue = queue

    def frame(op, **fields):
        return {"t": "req", "id": "1" * 16, "op": op, "session": session, **fields}

    assert (await agent.handle(frame("open", pin=None)))[0]["ok"]
    previous_link._on_frame(frame("chats", project="2" * 16), queue)
    previous_link._on_frame(frame("save", project="2" * 16, path="a.txt", text="a", version="3" * 64), queue)
    try:
        await asyncio.gather(read_started.wait(), write_started.wait())
        assert ctrl._update_holds()["requests"] == 1
        ctrl._link = Link("https://studio.example", "key", agent)
        agent.updater.start({"version": "99.0.0", "sha256": "a" * 64, "size": 1})
        await waiting.wait()
        status = (await agent.handle(frame("agent_update_status")))[0]["data"]
        assert status["holds"]["requests"] == 1 and actions == []
        finish_write.set()
        assert (await queue.get())["ok"]
        recheck.set()
        await agent.updater.task
        assert actions == ["launch", "quit"] and not finish_read.is_set()
        reply = (await agent.handle(frame("open", pin=None)))[0]
        assert reply["code"] == "busy"
        await agent.cancel_reads_for_exit()
        assert read_cancelled.is_set()
    finally:
        finish_write.set()
        finish_read.set()
        recheck.set()
        await asyncio.gather(*previous_link._requests, return_exceptions=True)


def test_local_activity_and_idle_exit_include_every_runner_desktop_and_requests(make, home):
    from types import SimpleNamespace

    ctrl = make()
    backends = [turns.Runner(lambda event: None, choices=store.Choices(home), cli_path=None) for _ in range(3)]
    ctrl.runner, ctrl.codex, ctrl.opencode = backends
    desktop = {"active": True, "enabled": True}
    ctrl.agent = SimpleNamespace(desktop=SimpleNamespace(status=lambda: dict(desktop)),
                                 software=SimpleNamespace(busy=False), restart_blocking_requests=0, mirror_active=False)
    exits, snapshots = [], []
    ctrl.on_idle_quit = lambda: exits.append(True)
    ctrl.on_activity(snapshots.append)
    for i, backend in enumerate(backends):
        backend._turns[str(i)] = SimpleNamespace(asks={"private-prompt": True} if i == 1 else {})
    ctrl._refresh_activity()
    assert ctrl.activity_status() == {"tasks": 3, "waiting": 1, "desktop_active": True, "quit_when_idle": False,
                                      "updating": False}
    assert ctrl._update_holds() == {"tasks": 3, "asking": 1, "desktop": True, "requests": 0}  # для Студии — числа
    ctrl.agent.updater = SimpleNamespace(state="waiting")
    ctrl._refresh_activity()
    assert ctrl.activity_status()["updating"] is True
    del ctrl.agent.updater
    assert "private-prompt" not in str(snapshots)
    ctrl.set_quit_when_idle(True)
    assert not exits
    for backend in backends:
        backend._turns.clear()
        ctrl._refresh_activity()
        assert not exits
    ctrl.agent.restart_blocking_requests = 1
    desktop["active"] = False
    ctrl._refresh_activity()
    assert ctrl.activity_status()["desktop_active"] is False and not exits
    ctrl.agent.restart_blocking_requests = 0
    ctrl.agent.software.busy = True
    ctrl._refresh_activity()
    assert not exits
    ctrl.agent.software.busy = False
    ctrl.agent.mirror_active = True
    ctrl._refresh_activity()
    assert not exits
    ctrl.agent.mirror_active = False
    ctrl._refresh_activity()
    ctrl._refresh_activity()
    assert exits == [True]
    snapshot = ctrl.activity_status()
    snapshot["tasks"] = 99
    assert ctrl.activity_status()["tasks"] == 0
    ctrl.agent = ctrl.runner = ctrl.codex = ctrl.opencode = ctrl._link = None


def test_idle_exit_before_start_waits_for_a_quit_handler(make):
    ctrl = make()
    ctrl.set_quit_when_idle(True)
    exits = []
    ctrl.on_idle_quit = lambda: exits.append(True)
    ctrl._refresh_activity()
    ctrl._refresh_activity()
    assert exits == [True]


def test_cancel_idle_exit_keeps_bridge_available(make):
    from types import SimpleNamespace

    ctrl = make()
    live = {"task": False}
    ctrl.runner = SimpleNamespace(live=lambda: dict(live))
    exits = []
    ctrl.on_idle_quit = lambda: exits.append(True)
    ctrl.set_quit_when_idle(True)
    ctrl.set_quit_when_idle(False)
    live.clear()
    ctrl._refresh_activity()
    assert not exits and ctrl.activity_status()["quit_when_idle"] is False


def test_not_configured_does_not_link(make):
    ctrl = make()
    assert ctrl.state == "setup" and not ctrl.enrolled
    ctrl.start()
    ctrl.restart_link().result(5)
    assert ctrl.state == "setup"
    assert ctrl.links == [] and ctrl.probes == []


def test_models_are_probed_before_the_first_link(make, configured, root):
    ctrl = make()
    states = []
    ctrl.on_state(states.append)
    assert ctrl.state == "connecting"
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.probes == [(str(root), 0)]
    lk = ctrl.links[0]
    assert (lk.url, lk.key) == ("https://studio.example.com", "k0")
    assert lk.hello["models"] == MODELS and lk.hello["efforts"] == ["low", "high"]
    assert lk.hello["cc_version"] == "2.3.1" and lk.hello["projects_root"] == str(root)
    assert states[-1] == "online"


def test_the_core_is_ready_before_the_slow_cli_version_check(make, configured):
    """Метка готовности обновления (`_built`) не ждёт `claude --version` (до 30 с при первом запуске под
    антивирусом): иначе хелпер видел `unconfirmed` и автозапуск оставался на прежней копии."""
    gate = threading.Event()

    def slow(path):
        gate.wait(5)
        return "2.3.1"

    ctrl = make(cli_version=slow)
    ctrl.start()
    try:
        until(lambda: ctrl._built.is_set())
        assert ctrl.state != "online"                          # знакомство — уже с версией
    finally:
        gate.set()
    until(lambda: ctrl.state == "online")
    assert ctrl.links[0].hello["cc_version"] == "2.3.1"


def test_models_are_probed_again_every_hour(make, configured):
    gate, pauses = asyncio.Event(), []

    async def sleep(sec):
        pauses.append(sec)
        await gate.wait()
        gate.clear()

    found = {1: ["m1"], 2: ["m1"], 3: ["m1", "m3"], 4: []}

    def probe(n):
        return [{"id": m, "label": "M"} for m in found[n]], ["low"] if found[n] else []

    ctrl = make(sleep=sleep, probe=probe)
    ctrl.start()
    until(lambda: ctrl.state == "online" and pauses)
    assert pauses == [app.PROBE_EVERY_SEC]
    ctrl._loop.call_soon_threadsafe(gate.set)
    until(lambda: len(ctrl.probes) == 2 and len(pauses) == 2)
    assert len(ctrl.links) == 1                                 # набор тот же — канал прежний
    ctrl._loop.call_soon_threadsafe(gate.set)
    until(lambda: len(ctrl.links) == 2 and ctrl.state == "online" and len(pauses) == 3)
    assert ctrl.links[0].stopped                                # набор сменился — новый hello с новыми моделями
    assert [m["id"] for m in ctrl.links[1].hello["models"]] == ["m1", "m3"]
    ctrl._loop.call_soon_threadsafe(gate.set)
    until(lambda: len(ctrl.probes) == 4 and len(pauses) == 4)
    assert len(ctrl.links) == 2 and [m["id"] for m in ctrl.agent.models] == ["m1", "m3"]  # сбой пробы — без канала


def test_studio_refreshes_claude_models_without_a_new_channel(make, configured):
    found = {1: ["m1"], 2: ["m1", "m2"]}
    ctrl = make(probe=lambda n: ([{"id": m, "label": "M"} for m in found[n]], ["low"]))
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.links[0].hello["claude_models"] is True
    ok = asyncio.run_coroutine_threadsafe(ctrl.agent.claude_probe(), ctrl._loop).result(5)
    assert ok and [m["id"] for m in ctrl.agent.models] == ["m1", "m2"] and len(ctrl.links) == 1
    assert ctrl.backend_status()["claude"] == {"status": "ready", "models": 2}


def test_catalogs_are_in_hello_and_revocation_stops_all_runners(make, configured, home):
    class Backend:
        def __init__(self, emit, home, choices):
            self.catalog = None
            self.choices = choices
            self.closes = []
            self.reopened = 0

        async def probe(self, root):
            self.catalog = {"version": "test", "models": [{"id": "codex-test", "label": "Codex"}], "efforts": ["ultra"]}
            return True

        async def close(self, **kwargs):
            self.closes.append(kwargs)

        def reopen(self):
            self.reopened += 1

    ctrl = make(codex_factory=Backend, opencode_factory=Backend, deepseek_factory=Backend)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.links[0].hello["codex"]["efforts"] == ["ultra"]
    assert ctrl.links[0].hello["opencode"]["efforts"] == ["ultra"]
    assert ctrl.links[0].hello["deepseek"]["efforts"] == ["ultra"] and ctrl.links[0].hello["deepseek_models"] is True
    assert ctrl.deepseek.choices.path == home / "deepseek" / store.CHOICES
    assert ctrl.codex.choices is ctrl.runner.choices
    assert ctrl.opencode.choices.path == home / "opencode" / store.CHOICES
    ctrl.opencode.choices.update("test-chat", access="default")
    assert ctrl.opencode.choices.details("test-chat")["access"] == "default"
    assert ctrl.runner.choices.details("test-chat") == {}
    assert ctrl.codex.reopened == ctrl.opencode.reopened == ctrl.deepseek.reopened == 1
    ctrl._loop.call_soon_threadsafe(ctrl.links[0].end, "revoked")
    until(lambda: ctrl.codex.closes and ctrl.opencode.closes and ctrl.deepseek.closes)
    assert ctrl.codex.closes == ctrl.opencode.closes == ctrl.deepseek.closes == [{"hold": True}] and ctrl.runner._closing
    ctrl.quit()
    assert ctrl.codex.closes[-1] == ctrl.opencode.closes[-1] == ctrl.deepseek.closes[-1] == {"final": True}


@pytest.mark.parametrize("engine", ("codex", "opencode", "deepseek", "antigravity", "pi"))
def test_backend_statuses_are_independent_and_do_not_reuse_a_stale_success(make, configured, engine):
    class Backend:
        def __init__(self, *args, **kwargs):
            self.catalog = None
            self.ready = True

        async def probe(self, root):
            if self.ready:
                self.catalog = {"models": [{"id": "codex-test"}], "efforts": []}
            return self.ready

        async def close(self, **kwargs):
            pass

        def reopen(self):
            pass

    ctrl = make(probe=lambda n: ([], []) if n == 1 else (MODELS, ["high"]), **{engine + "_factory": Backend})
    changes = []
    ctrl.on_backends(changes.append)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    others = {name: {"status": "unavailable", "models": 0}
              for name in ("codex", "opencode", "deepseek", "antigravity", "pi") if name != engine}
    assert ctrl.backend_status() == {"claude": {"status": "unavailable", "models": 0},
                                     engine: {"status": "ready", "models": 1}, **others}
    backend = getattr(ctrl, engine)
    backend.ready = False
    asyncio.run_coroutine_threadsafe(ctrl._refresh_models(), ctrl._loop).result(5)
    assert backend.catalog is not None
    assert ctrl.backend_status() == {"claude": {"status": "ready", "models": 1},
                                     engine: {"status": "unavailable", "models": 0}, **others}
    assert changes[-1] == ctrl.backend_status()
    changes[-1][engine]["status"] = "ready"
    assert ctrl.backend_status()[engine]["status"] == "unavailable"


def test_local_google_login_announces_models_only_after_authorization(make, configured, home, monkeypatch):
    from studio_agent import acp, antigravity_cli

    signed_in = False
    path = home / "antigravity-cli" / "agy.exe"
    catalog = {"version": "1.6.2", "models": [{"id": "test", "label": "Test"}], "efforts": []}

    async def login(exe, *, interactive=False):
        nonlocal signed_in
        assert exe == path
        if interactive:
            signed_in = True
        return signed_in

    async def probe(self, root):
        assert signed_in and self.find_acp() == path
        self.catalog, self.unavailable = catalog, None
        return True

    monkeypatch.setattr(antigravity_cli, "find", lambda h: path)
    monkeypatch.setattr(antigravity_cli, "login", login)
    monkeypatch.setattr(acp.AcpRunner, "_probe", probe)
    ctrl = make(antigravity_factory=lambda *args, **kw: app.AntigravityRunner(*args, **kw))
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert "antigravity" not in ctrl.links[0].hello
    assert ctrl.backend_status()["antigravity"]["reason"] == "login"
    ctrl.check_antigravity(sign_in=True)
    until(lambda: ctrl.state == "online" and len(ctrl.links) == 2)
    assert ctrl.links[1].hello["antigravity"] == catalog
    assert ctrl.backend_status()["antigravity"] == {"status": "ready", "models": 1}
    signed_in = False
    ctrl.check_antigravity()
    until(lambda: ctrl.state == "online" and len(ctrl.links) == 3)
    assert "antigravity" not in ctrl.links[-1].hello
    ctrl.check_antigravity(sign_in=True)
    until(lambda: ctrl.state == "online" and len(ctrl.links) == 4)
    assert ctrl.links[-1].hello["antigravity"] == catalog
    signed_in = False
    ctrl._loop.call_soon_threadsafe(ctrl.antigravity._forget_catalog, "login")
    until(lambda: ctrl.state == "online" and len(ctrl.links) == 5)
    assert "antigravity" not in ctrl.links[-1].hello
    assert ctrl.backend_status()["antigravity"]["reason"] == "login"


@pytest.mark.parametrize("signed_in", [True, False])
def test_startup_restores_antigravity_from_studio_without_interactive_login(make, configured, home, monkeypatch, signed_in):
    from studio_agent import acp, antigravity_cli

    path = home / "antigravity-cli" / "agy.exe"
    catalog = {"version": "1.6.2", "models": [{"id": "test", "label": "Test"}], "efforts": []}
    login = AsyncMock(return_value=signed_in)

    async def ensure(h):
        assert h == home and ctrl.state == "online"
        path.parent.mkdir()
        path.touch()
        return path

    async def probe(self, root):
        assert signed_in
        self.catalog = catalog
        return True

    restore = AsyncMock(side_effect=ensure)
    monkeypatch.setattr(antigravity_cli, "find", lambda h: path if path.is_file() else None)
    monkeypatch.setattr(antigravity_cli, "ensure", restore)
    monkeypatch.setattr(antigravity_cli, "login", login)
    monkeypatch.setattr(acp.AcpRunner, "_probe", probe)
    ctrl = make(antigravity_factory=app.AntigravityRunner)
    ctrl.start()
    until(lambda: ctrl.state == "online" and restore.await_count == 1 and ctrl._antigravity_task is None)
    assert "antigravity" not in ctrl.links[0].hello
    login.assert_awaited_once_with(path)
    if signed_in:
        assert ctrl.links[-1].hello["antigravity"] == catalog
    else:
        assert ctrl.backend_status()["antigravity"]["reason"] == "login" and len(ctrl.links) == 1


def test_controller_builds_four_backends_and_probes_deepseek(make, configured, home):
    built, probed = [], []

    class Backend:
        def __init__(self, emit, home, choices):
            self.catalog = None
            self.choices = choices

        async def probe(self, root):
            probed.append(root)
            self.catalog = {"version": "0.2.2-rc.5", "models": [{"id": "m", "label": "M"}], "efforts": [],
                            "defaults": {}, "settings": {}}
            return True

        async def close(self, **kwargs):
            pass

        def reopen(self):
            pass

    def factory(emit, *, home, choices):
        built.append(choices.path)
        return Backend(emit, home, choices)

    import inspect
    assert inspect.signature(app.Controller).parameters["deepseek_factory"].default is app.DeepSeekRunner
    ctrl = make(deepseek_factory=factory)
    assert ctrl.backend_status()["deepseek"] == {"status": "checking", "models": 0}
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert built == [home / "deepseek" / store.CHOICES] and probed == [str(ctrl.agent.cfg.projects_root)]
    assert ctrl.backend_status()["deepseek"] == {"status": "ready", "models": 1}
    assert ctrl.links[0].hello["deepseek"]["version"] == "0.2.2-rc.5"
    assert ctrl.agent.deepseek is ctrl.deepseek and ctrl.backend_status()["codex"]["status"] == "unavailable"


def test_core_start_sweeps_deepseek_overlays(make, configured, home):
    """Мост упал посреди хода: наложение с настройками провайдеров стирается до создания помощника."""
    folder = home / "deepseek"
    (folder / "overlay-scratch-a1").mkdir(parents=True)
    (folder / "overlay-scratch-a1" / "storage.json").write_text("{}")
    (folder / "overlay-0123456789abcdef.json").write_text('{"secret": 1}')
    (folder / "keep.json").write_text("{}")
    seen = []

    def factory(emit, *, home, choices):
        seen.append(sorted(p.name for p in (home / "deepseek").iterdir()))
        return SimpleNamespace(catalog=None, choices=choices, probe=AsyncMock(return_value=False),
                               close=AsyncMock(), reopen=Mock())

    ctrl = make(deepseek_factory=factory)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert seen == [["keep.json"]] and not list(folder.glob("overlay-*"))


def test_theme_is_saved_without_restarting_the_link(make, configured, home, root):
    ctrl = make()
    ctrl.start()
    until(lambda: ctrl.state == "online")
    link = ctrl.links[0]
    ctrl.set_theme("dark")
    ctrl.set_theme("light")
    cfg = store.load_config(home)
    assert cfg.theme == "light" and cfg.projects_root == str(root) and cfg.agent_id == 3
    assert ctrl.links == [link] and not link.stopped and store.load_key(home) == "k0"
    with pytest.raises(ValueError, match="theme"):
        ctrl.set_theme("invalid")
    assert store.load_config(home).theme == "light"


def test_turn_limit_is_persistent_and_updates_all_runners_without_reconnecting(make, configured, home):
    class Backend(turns.Runner):
        def __init__(self, emit, *, home, choices):
            super().__init__(emit, choices=choices, cli_path=None)
            self.catalog = None

        async def probe(self, root):
            return False

    ctrl = make(codex_factory=Backend, opencode_factory=Backend, deepseek_factory=Backend)
    ctrl.set_max_turns(12)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    link = ctrl.links[0]
    assert ctrl.agent.cfg.max_turns == 12
    assert [backend.max_turns for backend in (ctrl.runner, ctrl.codex, ctrl.opencode, ctrl.deepseek)] == [12] * 4
    ctrl.set_max_turns(3)
    assert ctrl.agent.cfg.max_turns == 3
    assert [backend.max_turns for backend in (ctrl.runner, ctrl.codex, ctrl.opencode, ctrl.deepseek)] == [3] * 4
    assert store.load_config(home).max_turns == 3
    assert ctrl.links == [link] and not link.stopped
    for value in (0, -1, True, 2.5, "8"):
        with pytest.raises(ValueError, match="max_turns"):
            ctrl.set_max_turns(value)
    assert store.load_config(home).max_turns == 3
    ctrl.restart_link().result(5)
    assert ctrl.agent.cfg.max_turns == 3 and ctrl.runner.max_turns == 3


def test_models_changed_while_revoked_do_not_bring_the_link_back(make, configured):
    gate, pauses = asyncio.Event(), []

    async def sleep(sec):
        pauses.append(sec)
        await gate.wait()
        gate.clear()

    ctrl = make(result="revoked", sleep=sleep, probe=lambda n: ([{"id": f"m{n}", "label": "M"}], ["low"]))
    ctrl.start()
    until(lambda: ctrl.state == "revoked" and pauses)
    ctrl._loop.call_soon_threadsafe(gate.set)
    until(lambda: len(ctrl.probes) == 2 and len(pauses) == 2)
    assert len(ctrl.links) == 1 and ctrl.state == "revoked"


def test_setup_errors_change_nothing(make, root):
    calls = []
    ctrl = make(enroll_calls=calls)
    ctrl.start()
    errors = ctrl.apply_setup(form(root, login="owner", password="x", pin="12", pin2="12", autostart=False))
    assert errors == ["PIN — от 4 до 8 цифр"]
    assert calls == [] and ctrl._autostart.calls == []
    ctrl.restart_link().result(5)
    assert ctrl.links == [] and ctrl.state == "setup"


def test_setup_enrolls_sets_autostart_and_links(make, home, root):
    calls = []
    ctrl = make(enroll_calls=calls, welcomes=[{**WELCOME, "agent_id": 7}])
    ctrl.start()
    assert ctrl.apply_setup(form(root, login="owner", password="пароль", autostart=False)) == []
    assert calls == [("https://studio.example.com", "owner", "Рабочий")]
    assert ctrl._autostart.calls == [False]
    until(lambda: ctrl.state == "online")
    assert ctrl.links[0].key == "k" and ctrl.enrolled
    assert store.load_config(home).agent_id == 7


def test_rebinding_revokes_the_previous_computer(make, configured, home, root, monkeypatch):
    """Меню Linux: новая привязка поверх ключа отзывает прежний — второй компьютер в студии не остаётся."""
    first_welcome = threading.Event()
    release_old_write = threading.Event()
    old_write_done = threading.Event()
    saved_at_revoke = []

    def revoke(*_):
        release_old_write.set()
        if old_write_done.wait(5):
            saved_at_revoke.append(store.load_config(home).agent_id)
        return 204, True

    ctrl = make(welcomes=[WELCOME, {**WELCOME, "agent_id": 7}], unenroll=revoke)
    remember = ctrl._remember

    def delayed_remember(gen, login, name, agent_id, *, key):
        if agent_id != 3:
            return remember(gen, login, name, agent_id, key=key)
        first_welcome.set()
        try:
            if release_old_write.wait(5):
                return remember(gen, login, name, agent_id, key=key)
        finally:
            old_write_done.set()

    monkeypatch.setattr(ctrl, '_remember', delayed_remember)
    ctrl.start()
    try:
        until(lambda: ctrl.state == "online" and first_welcome.is_set())
        assert ctrl.apply_setup(form(root, login="owner", password="x")) == []
    finally:
        release_old_write.set()
    assert ctrl.unenrolls == [("https://studio.example.com", "k0")]
    assert saved_at_revoke == [7]
    until(lambda: ctrl.state == "online" and ctrl.links[-1].key == "k")
    assert store.load_config(home).agent_id == 7


def test_failed_rebinding_keeps_the_previous_computer(home, root):
    store.save_key(home, "k0")
    store.save_config(home, store.Config(agent_id=3, name="Рабочий", projects_root=str(root)))

    def refused(*_):
        raise enroll.EnrollError("login", "Неверный логин или пароль")

    form_ = form(root, login="owner", password="x")
    old = setup.previous(home, form_)
    with pytest.raises(enroll.EnrollError):
        setup.apply(home, form_, enroll_fn=refused)
    assert old == ("https://studio.example.com", "k0")
    assert store.load_key(home) == "k0" and store.load_config(home).agent_id == 3
    assert setup.previous(home, form(root)) is None  # без логина ключ не меняется


def test_enrolled_but_new_address_needs_login(make, configured, root):
    ctrl = make()
    assert ctrl.apply_setup(form(root, url="https://other.example")) == ["Неверный логин или пароль"]


def test_pin_change_restarts_link_with_new_hello(make, configured, root):
    ctrl = make()
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.links[0].hello["has_pin"] is False
    assert ctrl.apply_setup(form(root, pin="2468", pin2="2468")) == []
    until(lambda: len(ctrl.links) == 2 and ctrl.state == "online")
    assert ctrl.links[0].stopped
    assert ctrl.links[1].hello["has_pin"] is True
    assert len(ctrl.probes) == 1  # модели уже есть


@pytest.mark.parametrize("result", ["revoked", "replaced"])
def test_revoked_or_replaced_link_stays_down(make, configured, result):
    ctrl = make(result=result)
    ctrl.start()
    until(lambda: ctrl.state == result)
    time.sleep(0.05)
    assert len(ctrl.links) == 1 and ctrl.state == result


def test_a_vanished_cli_is_found_again_and_its_version_goes_to_the_next_hello(make, configured, tmp_path):
    old, new = tmp_path / "2.1.311.exe", tmp_path / "2.1.312.exe"
    old.write_bytes(b"")
    found = [old]
    ctrl = make(find_cli=lambda: found[-1], cli_version=lambda p: p.stem if p is not None else "встроенный")
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.links[0].hello["cc_version"] == "2.1.311" and ctrl.probe_paths == [old]
    old.unlink()                                                # VS Code обновил расширение
    new.write_bytes(b"")
    found.append(new)
    ctrl.restart_link().result(5)
    until(lambda: len(ctrl.links) == 2 and ctrl.state == "online")
    assert ctrl.links[1].hello["cc_version"] == "2.1.312" and ctrl.runner.cli_path == new


@pytest.mark.parametrize("result", ["revoked", "replaced"])
def test_revoked_or_replaced_link_stops_running_turns(make, configured, root, monkeypatch, result):
    monkeypatch.setattr(sessions, "exists", lambda project, chat: False)
    monkeypatch.setattr(sessions, "last_model", lambda project, chat: None)
    monkeypatch.setattr(sessions, "mark_studio", lambda project, chat: None)
    (root / "demo").mkdir()
    chat, session = "0b1e2c3d-4f50-4617-8899-aabbccddeeff", "3b1e" * 8
    sdk = FakeFactory([("ask", "Bash", {"command": "ls"}, []), result_ok()])
    ctrl = make(sdk=sdk)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    sent = []
    ctrl.agent.send = sent.append
    ctrl._loop.call_soon_threadsafe(ctrl.agent.open.open, session)
    ctrl._loop.call_soon_threadsafe(ctrl.runner.start, root / "demo", projects.pid("demo"), chat, "x", None, None)
    until(lambda: dict(ctrl.runner.live()).get(chat))           # карточка открыта
    ctrl._loop.call_soon_threadsafe(ctrl.links[0].end, result)
    until(lambda: ctrl.state == result and not ctrl.runner._turns)
    client = sdk.clients[0]
    assert client.decisions == [PermissionResultDeny(message="Остановлено", interrupt=True)] and client.disconnected
    until(lambda: sent and sent[-1]["e"]["k"] == "done")
    assert bare(sent[-1]["e"]) == {"k": "done", "status": "error", "message": turns.BRIDGE_STOPPED}
    until(lambda: not ctrl.agent.open.sessions)                 # открытые сессии прочь
    assert len(ctrl.links) == 1


def test_disabled_account_stops_running_turns_but_keeps_the_link(make, configured, root, monkeypatch):
    """4403 (учётку отключили): ход прерван, открытые сессии прочь, как при отзыве, — но канал тот же и
    переподключается сам, а новые ходы не держатся: после «Включить» компьютер работает без новой привязки."""
    monkeypatch.setattr(sessions, "exists", lambda project, chat: False)
    monkeypatch.setattr(sessions, "last_model", lambda project, chat: None)
    monkeypatch.setattr(sessions, "mark_studio", lambda project, chat: None)
    (root / "demo").mkdir()
    chat, session = "0b1e2c3d-4f50-4617-8899-aabbccddeeff", "3b1e" * 8
    sdk = FakeFactory([("ask", "Bash", {"command": "ls"}, []), result_ok()])
    ctrl = make(sdk=sdk)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    sent = []
    ctrl.agent.send = sent.append
    ctrl._loop.call_soon_threadsafe(ctrl.agent.open.open, session)
    ctrl._loop.call_soon_threadsafe(ctrl.runner.start, root / "demo", projects.pid("demo"), chat, "x", None, None)
    until(lambda: dict(ctrl.runner.live()).get(chat))
    asyncio.run_coroutine_threadsafe(ctrl.links[0].on_disabled(), ctrl._loop).result(15)
    assert not ctrl.runner._turns and not ctrl.agent.open.sessions and not ctrl.runner._closing
    until(lambda: sent and sent[-1]["e"]["k"] == "done")
    assert bare(sent[-1]["e"]) == {"k": "done", "status": "error", "message": turns.BRIDGE_STOPPED}
    assert len(ctrl.links) == 1 and not ctrl.links[0].stopped


def test_a_broken_config_starts_as_not_configured(make, home, caplog):
    store.save_key(home, "k0")
    (home / "config.json").write_text("{битый", encoding="utf-8")
    ctrl = make()
    assert ctrl.state == "setup"                                # окно настройки, а не тихий незапуск
    ctrl.start()
    ctrl.restart_link().result(5)
    assert ctrl.state == "setup" and ctrl.links == []
    assert (home / "config.json").read_text(encoding="utf-8") == "{битый"
    assert "config.json не читается: JSONDecodeError" in caplog.text


def test_reset_pin_unlocks(make, home, configured):
    pins = PinStore(home)
    pins.set_pin("2468")
    for _ in range(5):
        pins.check("0000")
    ctrl = make()
    assert ctrl.pin_locked
    ctrl.reset_pin()
    assert not ctrl.pin_locked


def test_quit_closes_runner_and_link(make, configured):
    ctrl = make()
    ctrl.start()
    until(lambda: ctrl.state == "online")
    closed = []
    real_close = ctrl.runner.close

    async def close(**kw):
        closed.append(kw)
        await real_close(**kw)

    ctrl.runner.close = close
    ctrl.quit()
    assert closed == [{"final": True}]                          # ходы после выхода не начинаются
    assert ctrl.links[0].stopped
    assert not ctrl._thread.is_alive()


async def test_quit_closes_the_link_before_waiting_for_a_cancelled_install(make, configured, monkeypatch):
    ctrl = make()
    ctrl._built, ctrl._quit = asyncio.Event(), asyncio.Event()
    ctrl._relink_lock = asyncio.Lock()
    main = asyncio.create_task(ctrl._main())
    await ctrl._built.wait()
    started, release = asyncio.Event(), asyncio.Event()
    async def installing():
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
    worker = ctrl.agent.studio.task = asyncio.create_task(installing())
    await started.wait()
    real_wait = asyncio.wait
    async def capped(tasks, **kwargs):
        if worker in tasks:
            assert 0 < kwargs["timeout"] <= 2 and ctrl.agent.studio.stopping.is_set()
            return set(), {worker}
        return await real_wait(tasks, **kwargs)
    monkeypatch.setattr(asyncio, "wait", capped)
    ctrl._quit.set()
    try:
        await main
        assert not worker.done() and ctrl._link is None
    finally:
        release.set()
        await worker


async def test_quit_waits_for_welcome_write(make, monkeypatch):
    """Запись welcome держится до выхода ядра; паузу потока задают события, а не часы."""
    ctrl = make()
    ctrl._built, ctrl._quit = asyncio.Event(), asyncio.Event()
    ctrl._relink_lock = asyncio.Lock()
    started, release, dropped = asyncio.Event(), asyncio.Event(), asyncio.Event()
    real_thread, real_drop = asyncio.to_thread, ctrl._drop_link

    async def to_thread(fn, *args, **kw):
        if fn == ctrl._remember:
            started.set()
            await release.wait()
        return await real_thread(fn, *args, **kw)

    async def drop():
        await real_drop()
        if ctrl._quit.is_set():
            dropped.set()

    monkeypatch.setattr(asyncio, "to_thread", to_thread)
    monkeypatch.setattr(ctrl, "_drop_link", drop)
    main = asyncio.create_task(ctrl._main())
    try:
        await ctrl._built.wait()
        await ctrl._relink_task()
        ctrl._on_welcome(ctrl._gen, {"login": "owner"}, key=None)
        await started.wait()
        ctrl._quit.set()
        await dropped.wait()
        assert not main.done(), "ядро вышло, пока запись welcome ещё ждёт"
        release.set()
        await main
        assert not ctrl._background
    finally:
        ctrl._quit.set()
        release.set()
        await main
        await asyncio.gather(*ctrl._background)


def test_autostart_command_runs_the_pyw_of_this_repo():
    repo = autostart.REPO
    assert autostart.command() == rf'"{repo}\.venv\Scripts\pythonw.exe" "{repo}\studio_agent.pyw"'
    assert (repo / "studio_agent.pyw").is_file()



@pytest.fixture
def enrolled(home, configured):
    """Привязан: ключ, PIN, логин в config.json, автозапуск выключен."""
    PinStore(home).set_pin("2468")
    cfg = store.load_config(home)
    cfg.login, cfg.autostart = "owner", False
    store.save_config(home, cfg)


def forgotten(home, root):
    """Ключ, PIN, id и логин стёрты; адрес, имя, папка и автозапуск — прежние."""
    assert not (home / "key.bin").exists() and not (home / "pin.bin").exists()
    assert store.load_config(home) == store.Config(agent_id=None, name="Рабочий", projects_root=str(root),
                                                   autostart=False, login="")


def test_unenroll_asks_studio_and_forgets(make, home, root, enrolled):
    ctrl = make()
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.unenroll() == (True, "")
    assert ctrl.unenrolls == [("https://studio.example.com", "k0")]
    forgotten(home, root)
    assert ctrl.state == "setup" and ctrl.links[0].stopped and not ctrl.enrolled
    ctrl.restart_link().result(5)                               # канал без ключа не поднимается
    assert len(ctrl.links) == 1 and ctrl.state == "setup"
    assert ctrl.links[0].hello["has_pin"] is True and ctrl.agent.has_pin is False


@pytest.mark.parametrize("stage", ["_close_runners", "_drop_link"])
def test_unenroll_cleanup_error_propagates_without_reading_unassigned_result(make, enrolled, monkeypatch, stage):
    ctrl = make()
    ctrl.start()
    until(lambda: ctrl.state == "online")

    async def failure(*args, **kwargs):
        raise OSError("cleanup failed")

    with monkeypatch.context() as patch:
        patch.setattr(ctrl, stage, failure)
        with pytest.raises(OSError, match="cleanup failed"):
            ctrl.unenroll()
    assert ctrl.enrolled and not ctrl.unenrolls


@pytest.mark.parametrize("answer", [405, 403, 401, 500, "unavailable", "broken"])
def test_unenroll_without_studio_still_forgets(make, home, root, enrolled, answer):
    def unenroll(url, key):
        if answer == "unavailable":
            raise enroll.EnrollError("unavailable", "Студия недоступна (URLError)")
        if answer == "broken":  # не обёрнутое urllib — и такое не роняет отвязку
            raise http.client.IncompleteRead(b"")
        return answer, False

    ctrl = make(unenroll=unenroll)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    ok, words = ctrl.unenroll()
    assert ok and words == ("Студия недоступна — компьютер остался в её списке: отзовите его в «Настройки» → "
                            "«Компьютеры»")
    forgotten(home, root)
    assert ctrl.state == "setup"


def test_unenroll_401_counts_as_done(make, home, root, enrolled):
    ctrl = make(unenroll=lambda url, key: (401, True))
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.unenroll() == (True, "")
    forgotten(home, root)


def test_unenroll_stops_turns_and_link_first(make, home, root, enrolled, monkeypatch):
    monkeypatch.setattr(sessions, "exists", lambda project, chat: False)
    monkeypatch.setattr(sessions, "last_model", lambda project, chat: None)
    monkeypatch.setattr(sessions, "mark_studio", lambda project, chat: None)
    (root / "demo").mkdir()
    chat = "0b1e2c3d-4f50-4617-8899-aabbccddeeff"
    order = []
    sdk = FakeFactory([("ask", "Bash", {"command": "ls"}, []), result_ok()])
    ctrl = make(sdk=sdk, order=order)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    sent = []

    def send(frame):
        sent.append(frame)
        if frame.get("e", {}).get("k") == "done":
            order.append("done")

    ctrl.agent.send = send
    ctrl._loop.call_soon_threadsafe(ctrl.runner.start, root / "demo", projects.pid("demo"), chat, "x", None, None)
    until(lambda: dict(ctrl.runner.live()).get(chat))           # карточка открыта
    real_close = ctrl.runner.close

    async def close(**kw):
        order.append("close")
        await real_close(**kw)

    ctrl.runner.close = close
    assert ctrl.unenroll() == (True, "")
    assert order == ["close", "done", "stop", "studio"]         # ход прерван до закрытия канала, запрос — после
    assert bare(sent[-1]["e"]) == {"k": "done", "status": "error", "message": turns.BRIDGE_STOPPED}
    assert sdk.clients[0].disconnected
    time.sleep(0.05)
    assert len(ctrl.links) == 1 and ctrl.state == "setup"


def test_a_turn_already_on_its_way_does_not_start_after_unenroll(make, home, root, enrolled, monkeypatch):
    """Просьба `turn`, чей `find_project` ещё идёт, пока идёт отвязка: ход не начат, `claude.exe` не поднят."""
    (root / "demo").mkdir()
    entered, release = threading.Event(), threading.Event()
    real = projects.Catalog.find

    def slow(catalog, config, pid):
        entered.set()
        release.wait(5)
        return real(catalog, config, pid)

    monkeypatch.setattr(projects.Catalog, "find", slow)
    sdk = FakeFactory([result_ok()])
    ctrl = make(sdk=sdk)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    session = "3b1e" * 8
    ctrl._loop.call_soon_threadsafe(ctrl.agent.open.open, session)
    frame = {"t": "req", "id": "0123456789abcdef", "op": "turn", "session": session, "project": projects.pid("demo"),
             "chat": "0b1e2c3d-4f50-4617-8899-aabbccddeeff", "text": "x", "model": None, "effort": None}
    answer = asyncio.run_coroutine_threadsafe(ctrl.agent.handle(frame), ctrl._loop)
    assert entered.wait(5)
    ctrl.unenroll()
    release.set()
    res = answer.result(5)[0]
    assert (res["ok"], res["code"], res["message"]) == (False, "busy", turns.CLOSING)
    assert sdk.clients == [] and ctrl.runner.live() == {} and ctrl.state == "setup"


@pytest.mark.parametrize("result", ["revoked", "replaced"])
def test_turns_stay_refused_after_revoked_until_a_new_link(make, configured, root, result):
    ctrl = make(result=result)
    ctrl.start()
    until(lambda: ctrl.state == result and ctrl.runner._closing)
    with pytest.raises(Exception) as e:
        asyncio.run_coroutine_threadsafe(_start(ctrl, root), ctrl._loop).result(5)
    assert getattr(e.value, "code", None) == "busy"


async def _start(ctrl, root):
    (root / "demo").mkdir(exist_ok=True)
    ctrl.runner.start(root / "demo", projects.pid("demo"), "0b1e2c3d-4f50-4617-8899-aabbccddeeff", "x", None, None)


def erase_pauses():
    """Паузы повторов стирания — без настоящего времени; часовая проба — навсегда."""
    pauses = []

    async def sleep(sec):
        if sec == app.PROBE_EVERY_SEC:
            await forever(sec)
        pauses.append(sec)

    return pauses, sleep


def busy(monkeypatch, name, times):
    """Файл `name` первые `times` раз не удаляется: WinError 32, его читает другой поток."""
    left, real = [times], pathlib.Path.unlink

    def unlink(self, missing_ok=False):
        if self.name == name and left[0]:
            left[0] -= 1
            raise PermissionError(13, "файл занят другим процессом")
        return real(self, missing_ok=missing_ok)

    monkeypatch.setattr(pathlib.Path, "unlink", unlink)


def test_unenroll_retries_a_busy_file(make, home, root, enrolled, monkeypatch):
    pauses, sleep = erase_pauses()
    busy(monkeypatch, "pin.bin", 3)
    ctrl = make(sleep=sleep)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.unenroll() == (True, "")
    assert pauses == [app.ERASE_PAUSE_SEC] * 3
    forgotten(home, root)
    assert ctrl.state == "setup"


def test_unenroll_that_cannot_erase_the_key_brings_the_link_back(make, home, root, enrolled, monkeypatch, caplog):
    pauses, sleep = erase_pauses()
    with monkeypatch.context() as patch:
        busy(patch, "key.bin", 99)
        ctrl = make(sleep=sleep)
        ctrl.start()
        until(lambda: ctrl.state == "online")
        assert ctrl.unenroll() == (False, "Не удалось стереть ключ компьютера — закройте окно моста и нажмите "
                                          "«Отключиться» снова")
        assert pauses == [app.ERASE_PAUSE_SEC] * 9
        assert "отвязка: ключ не стёрт: PermissionError" in caplog.text
        until(lambda: len(ctrl.links) == 2 and ctrl.state == "online")  # после отказа канал поднимается заново
        assert ctrl.links[1].key == "k0" and PinStore(home).has_pin
    assert ctrl.unenroll() == (True, "")                              # «Отключиться» снова
    forgotten(home, root)


def test_unenroll_that_erased_the_key_but_not_the_pin_is_not_linked(make, home, root, enrolled, monkeypatch):
    pauses, sleep = erase_pauses()
    busy(monkeypatch, "pin.bin", 99)
    ctrl = make(sleep=sleep)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    ok, words = ctrl.unenroll()
    assert not ok and not (home / "key.bin").exists() and PinStore(home).has_pin   # PIN остался — сторона безопасная
    assert words == ("Компьютер отключён, но прежний PIN стереть не удалось — после новой привязки смените или "
                     "уберите его в окне моста")                     # вид «Вход»: кнопки «Отключиться» там нет
    until(lambda: ctrl.state == "setup")
    assert len(ctrl.links) == 1


def test_reenroll_after_revoked_skips_studio(make, home, root, enrolled):
    ctrl = make(result="revoked")
    ctrl.start()
    until(lambda: ctrl.state == "revoked")
    assert ctrl.unenroll(ask_studio=False) == (True, "")
    assert ctrl.unenrolls == []
    forgotten(home, root)
    assert ctrl.state == "setup"


def test_unenroll_before_start_forgets_too(make, home, root, enrolled):
    ctrl = make()
    assert ctrl.unenroll() == (True, "")
    forgotten(home, root)
    assert ctrl.state == "setup"


def test_a_new_login_from_welcome_reaches_subscribers_after_it_is_saved(make, home, root):
    welcomes = [{"t": "welcome", "agent_id": 7, "name": "Рабочий", "login": "ivanov"},
                {"t": "welcome", "agent_id": 7, "name": "Рабочий"}]
    ctrl = make(welcomes=welcomes)
    logins = []
    ctrl.on_login(lambda login: logins.append((login, ctrl.login)))
    # Настройка до старта ядра: иначе первое подключение ядра и `restart_link` настройки гоняются,
    # первый канал с login гасится, а `welcome` второго — без login, и событие не приходит никогда.
    assert ctrl.apply_setup(form(root, login=" Owner ", password="x")) == []
    ctrl.start()
    until(lambda: logins)
    assert logins == [("ivanov", "ivanov")]                    # окно и трей прочтут уже записанный
    ctrl.restart_link().result(5)
    until(lambda: len(ctrl.links) == 2 and ctrl.state == "online")
    time.sleep(0.05)
    assert logins == [("ivanov", "ivanov")]                    # логин тот же — события нет


def test_login_from_enroll_and_welcome(make, home, root):
    welcomes = [{"t": "welcome", "agent_id": 7, "name": "Рабочий ПК", "login": "ivanov"},
                {"t": "welcome", "agent_id": 7, "name": "Рабочий ПК"}]
    ctrl = make(welcomes=welcomes)
    assert ctrl.apply_setup(form(root, login=" Owner ", password="x")) == []   # до старта: см. выше
    ctrl.start()
    assert ctrl.fresh                                           # первый online — уведомление трея
    until(lambda: ctrl.login == "ivanov")                      # welcome сильнее ответа привязки
    assert store.load_config(home).name == "Рабочий ПК"
    ctrl.restart_link().result(5)
    until(lambda: len(ctrl.links) == 2 and ctrl.state == "online")
    time.sleep(0.05)
    assert ctrl.login == "ivanov"                              # без login в welcome — прежний


def test_welcome_of_a_replaced_computer_renames_and_renumbers_it(make, home, root):
    """IDEAS 09:I8: «Заменить компьютер» в Студии отдаёт ключ этого моста прежнему компьютеру — `welcome` несёт его id
    и имя, и `config.json` (статус консоли, меню Linux) показывает их."""
    ctrl = make(welcomes=[{"t": "welcome", "agent_id": 3, "name": "Старый ПК", "login": "ivanov"}])
    assert ctrl.apply_setup(form(root, login="ivanov", password="x")) == []
    assert store.load_config(home).agent_id == 7
    ctrl.start()
    until(lambda: store.load_config(home).agent_id == 3)
    assert store.load_config(home).name == "Старый ПК"


def test_login_comes_from_the_enroll_answer(make, home, root):
    ctrl = make(welcomes=[{"t": "welcome", "agent_id": 7, "name": "Рабочий"}])
    assert ctrl.apply_setup(form(root, login=" Owner ", password="x")) == []
    assert ctrl.login == "owner"


def test_set_pin_restarts_link(make, home, configured):
    ctrl = make()
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.pin_status() == "none" and not ctrl.has_pin
    ctrl.agent.open.open("ab" * 16)
    ctrl.set_pin("2468")
    until(lambda: len(ctrl.links) == 2 and ctrl.state == "online")
    assert ctrl.links[0].stopped and ctrl.links[1].hello["has_pin"] is True
    assert ctrl.has_pin and ctrl.pin_status() == "set"
    assert not ctrl.agent.open.touch("ab" * 16)
    for _ in range(5):
        PinStore(home).check("0000")
    assert ctrl.pin_status() == "locked"
    ctrl.set_pin(None)
    until(lambda: len(ctrl.links) == 3 and ctrl.state == "online")
    assert ctrl.links[2].hello["has_pin"] is False and ctrl.pin_status() == "none"


def test_set_pin_while_revoked_keeps_the_link_down(make, home, configured):
    ctrl = make(result="replaced")
    ctrl.start()
    until(lambda: ctrl.state == "replaced")
    ctrl.set_pin("2468")
    time.sleep(0.05)
    assert len(ctrl.links) == 1 and ctrl.state == "replaced" and ctrl.has_pin


def test_pin_changes_from_the_window_reach_the_tray(make, home, configured):
    ctrl = make()
    hits = []
    ctrl.on_pin_changed = lambda: hits.append(ctrl.pin_status())
    ctrl.set_pin("2468")
    for _ in range(5):
        PinStore(home).check("0000")
    ctrl.reset_pin()                                           # «Снять блок» окна — меню трея заново
    ctrl.set_pin(None)
    assert hits == ["set", "set", "none"]


def test_set_folder_validates_and_restarts(make, home, configured, tmp_path):
    ctrl = make()
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.set_folder(str(tmp_path / "нет")) == ["Папки нет"]
    assert ctrl.set_folder("  ") == ["Папки нет"]
    other = tmp_path / "other"
    other.mkdir()
    assert ctrl.set_folder(f" {other} ") == []
    until(lambda: len(ctrl.links) == 2 and ctrl.state == "online")
    assert ctrl.links[1].hello["projects_root"] == str(other)
    assert store.load_config(home).projects_root == str(other)


def test_set_folders_saves_together_and_restarts_with_all_projects(make, home, configured, tmp_path):
    from studio_agent import projects

    ctrl = make()
    original = store.load_config(home).projects_root
    other = tmp_path / "personal"
    (other / "second").mkdir(parents=True)
    ctrl.start()
    until(lambda: ctrl.state == "online")
    assert ctrl.set_folders([original, str(other / "missing")]) == ["Папки нет"]
    assert store.load_config(home).projects_roots == [original]
    assert ctrl.set_folders([original, str(other)]) == []
    until(lambda: len(ctrl.links) == 2 and ctrl.state == "online")
    assert ctrl.agent.cfg.projects_roots == [original, str(other)]
    second = next(row for row in projects.list_projects(ctrl.agent.cfg) if row["name"] == "second")
    assert projects.find_project(ctrl.agent.cfg, second["pid"]) == other / "second"
    assert ctrl.set_folders([str(other)]) == []
    until(lambda: len(ctrl.links) == 3 and ctrl.state == "online")
    assert projects.find_project(ctrl.agent.cfg, second["pid"]) == other / "second"


def test_autostart_box_follows_the_registry_not_the_config(make, home, configured):
    ctrl = make()
    cfg = store.load_config(home)
    cfg.autostart = True
    store.save_config(home, cfg)
    assert not ctrl.autostart_enabled()                        # в реестре нет — снята
    ctrl._autostart.set_enabled(True)
    assert ctrl.autostart_enabled()


def test_set_autostart_writes_registry_and_config(make, home, configured):
    ctrl = make()
    ctrl.set_autostart(False)
    assert ctrl._autostart.calls == [False] and store.load_config(home).autostart is False
    ctrl.set_autostart(True)
    assert ctrl._autostart.calls == [False, True] and store.load_config(home).autostart is True
