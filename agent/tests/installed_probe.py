"""Проверка установленного моста в его собственной среде с подставной Studio на loopback."""
import asyncio
import os
import secrets
import sys
import tempfile
from pathlib import Path


async def probe(work):
    from fake_sdk import FakeFactory
    from fake_studio import FakeStudio
    from studio_agent import VERSION, projects, store
    from studio_agent.agent import Agent
    from studio_agent.link import Link
    from studio_agent.native import core
    from studio_agent.pin import PinStore
    from studio_agent.turns import Runner

    assert core.VERSION == VERSION
    assert Path(core.__file__).resolve().is_relative_to(Path.cwd().resolve())
    root = work / "projects"
    (root / "demo").mkdir(parents=True)
    pins = PinStore(work)
    pins.set_pin("2468")
    runner = Runner(lambda frame: machine.emit(frame), choices=store.Choices(work), cli_path=None,
                    factory=FakeFactory([]))
    machine = Agent(store.Config(projects_root=str(root)), pins, runner, cc_version="2.3.1",
                    models=[{"id": "test", "label": "Test"}], efforts=["low"])
    key = secrets.token_hex(32)
    async with FakeStudio(key) as studio:
        link = Link(studio.url, key, machine)
        task = asyncio.create_task(link.run())
        try:
            await studio.connected()
            assert studio.hellos[0]["has_pin"] and studio.hellos[0]["agent_version"] == VERSION
            assert (await studio.request("projects"))["code"] == "closed"
            assert (await studio.request("open", pin="2468"))["ok"]
            items = (await studio.request("projects"))["data"]["items"]
            assert [(i["pid"], i["name"]) for i in items] == [(projects.pid("demo"), "demo")]
            await studio.close(1012)
            await studio.connected(2)
            assert (await studio.request("projects", passive=True))["ok"]
        finally:
            await link.stop()
            await task


if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent)]
    with tempfile.TemporaryDirectory() as temporary:
        os.environ["STUDIO_AGENT_HOME"] = temporary
        asyncio.run(probe(Path(temporary)))
