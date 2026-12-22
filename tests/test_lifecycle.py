"""Workers finish before the application closes the database and HTTP clients."""
import asyncio
import re
import subprocess
import sys
from contextlib import asynccontextmanager

import httpx
import pytest

import knowledge
import lifecycle
import state
from conftest import APP


def test_fast_client_cleans_up_after_failure_before_reusing_the_portal(studio_portal):
    from fastapi import FastAPI
    from fast_http import FastTestClient

    events = []

    @asynccontextmanager
    async def lifespan(app):
        events.append("start")
        try:
            yield {"job": asyncio.create_task(asyncio.Event().wait())}
        finally:
            events.append("stop")

    app = FastAPI(lifespan=lifespan)
    first = FastTestClient(app, base_url="https://testserver", backend_options={})
    with pytest.raises(RuntimeError, match="deliberate"):
        with first.on_portal(studio_portal):
            job = first.app_state["job"]
            raise RuntimeError("deliberate")
    assert job.cancelled() and first.portal is None
    second = FastTestClient(app, base_url="https://testserver", backend_options={})
    with second.on_portal(studio_portal):
        assert not second.app_state["job"].done()
    assert second.app_state["job"].cancelled()
    assert events == ["start", "stop", "start", "stop"]


def test_task_owners_have_a_lifetime():
    registered = {name.split(".")[0] for name in lifecycle.SHUTDOWN + lifecycle.STOP_USER}
    registered |= lifecycle.REQUESTS | lifecycle.LOOPS | lifecycle.WORKERS
    pattern = re.compile(r"\bcreate_task\(|^(VIEWS|LINKS|WORKER|INDEXER|LINK_SNAPSHOTS|DOWNLOADS)\b", re.M)
    owners = {p.stem for p in APP.glob("*.py") if pattern.search(p.read_text(encoding="utf-8"))}
    assert not owners - registered


def test_shutdown_awaits_index_worker(env, schema_db, monkeypatch):
    import main

    env.db_path.write_bytes(schema_db)
    monkeypatch.setattr(state, "WATCHER", False)
    monkeypatch.setattr(state, "make_http", lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda _: None)))

    async def probe():
        before = asyncio.all_tasks()
        async with main.lifespan(main.app):
            task = asyncio.create_task(asyncio.Event().wait())
            knowledge.WORKER[:] = [task]
        assert task.cancelled() and not knowledge.WORKER
        assert not asyncio.all_tasks() - before

    asyncio.run(probe())


@pytest.mark.integration
@pytest.mark.parametrize("module", ["chat_stream", "chat_summary", "chat_mcp_turn"])
def test_console_can_import_chat_components_before_main(module):
    result = subprocess.run([sys.executable, "-c", f"import {module}"], cwd=APP, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
