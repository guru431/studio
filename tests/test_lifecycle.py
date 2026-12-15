"""Workers finish before the application closes the database and HTTP clients."""
import asyncio
import re
import subprocess
import sys

import pytest

import knowledge
import lifecycle
import main
import state
from conftest import APP


def test_task_owners_have_a_lifetime():
    registered = {name.split(".")[0] for name in lifecycle.SHUTDOWN + lifecycle.STOP_USER}
    registered |= lifecycle.REQUESTS | lifecycle.LOOPS | lifecycle.WORKERS
    pattern = re.compile(r"\bcreate_task\(|^(VIEWS|LINKS|WORKER|INDEXER|LINK_SNAPSHOTS|DOWNLOADS)\b", re.M)
    owners = {p.stem for p in APP.glob("*.py") if pattern.search(p.read_text(encoding="utf-8"))}
    assert not owners - registered


def test_shutdown_awaits_index_worker(env, monkeypatch):
    monkeypatch.setattr(state, "WATCHER", False)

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
