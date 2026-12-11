"""Контракты CLI для Antigravity и Pi без сети и установленных программ."""

import asyncio
import os

import pytest

from studio_agent import acp, antigravity, pi_agent
from studio_agent.errors import Refused


@pytest.mark.skipif(os.name != "nt", reason="Antigravity returns /C:/ paths on Windows")
def test_antigravity_reads_windows_session_cwd(tmp_path):
    runner = antigravity.AntigravityRunner(lambda _: None, home=tmp_path)
    assert runner._session_project({"cwd": "/" + tmp_path.as_posix()}, tmp_path)
    assert not runner._session_project({"cwd": "/" + (tmp_path / "other").as_posix()}, tmp_path)


async def test_antigravity_session_new_reports_missing_login(tmp_path):
    runner = antigravity.AntigravityRunner(lambda _: None, home=tmp_path)

    class Unauthenticated:
        async def request(self, method, params):
            raise acp.RpcError.of(method, {"code": -32000, "message": "Authentication required"})

    with pytest.raises(Refused) as failure:
        await runner._new(Unauthenticated(), tmp_path)
    assert failure.value.code == "unsupported" and "agy acp --login" in failure.value.message


async def test_pi_prompt_waits_for_settled_after_retry_and_keeps_images(tmp_path):
    rpc = pi_agent.Client(["pi"], tmp_path, tmp_path)
    sent = asyncio.Event()
    image = {"type": "image", "mimeType": "image/png", "data": "AAAA"}

    async def call(method, **params):
        assert method == "prompt" and params == {"message": "проверка", "images": [image]}
        sent.set()
        return {"disposition": "started"}

    rpc.call = call
    task = asyncio.create_task(rpc.request("session/prompt", {
        "prompt": [{"type": "text", "text": "проверка"}, image]}))
    try:
        await sent.wait()
        rpc._event({"type": "message_end", "message": {"role": "assistant", "stopReason": "error"}})
        rpc._event({"type": "agent_end", "willRetry": True})
        assert not rpc.finished.done()
        assert rpc._event({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "Готово"}}) == {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Готово"}}
        rpc._event({"type": "message_end", "message": {"role": "assistant", "stopReason": "stop"}})
        rpc._event({"type": "agent_settled", "aborted": False})
        assert await task == {"stopReason": "end_turn"}
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_pi_history_uses_active_branch_and_keeps_tool_result():
    data = {"leafId": "tool", "entries": [
        {"id": "user", "parentId": None, "message": {"role": "user", "content": "Проверь"}},
        {"id": "old", "parentId": "user", "message": {"role": "assistant", "content": "Другая ветка"}},
        {"id": "new", "parentId": "user", "message": {"role": "assistant", "content": [
            {"type": "toolCall", "id": "call", "name": "read", "arguments": {"path": "file.txt"}}]}},
        {"id": "tool", "parentId": "new", "message": {"role": "toolResult", "toolCallId": "call", "content": "Прочитано"}},
    ]}
    user, assistant = acp.normalize(pi_agent.history_updates(data))
    assert user["id"] == "msg_user" and user["text"] == "Проверь"
    assert assistant["text"] == "" and assistant["steps"][0]["text"] == "Прочитано"
