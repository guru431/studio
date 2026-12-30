"""Граница очереди asyncio и состояния ответа в Rust."""
import asyncio

from fastapi import HTTPException
import pytest

import chat_context
import chat_limits
import chat_records
from chat_stream import StreamTask
import clock
from studio_native import core


def test_streams_do_not_share_mutable_state_or_publish_after_disconnect(monkeypatch):
    monkeypatch.setattr(clock, "NOW", lambda: 10.)
    first = StreamTask(1, "c1", "m1", None, "model", [], deadline=30., part_deadline=20.)
    second = StreamTask(2, "c2", "m2", None, "model", [])
    assert isinstance(first, core.ChatTask)
    first.answer.append("текст")
    first.seen.add("tool")
    first.photos["data"] = "photo"
    first.put("delta", "текст")
    first._after_card_wait(6.)
    assert (first.deadline, first.part_deadline) == (34., 24.)
    assert first.content == "текст" and first.queue.qsize() == 1
    assert (second.content, second.seen, second.photos, second.queue.qsize()) == ("", set(), {}, 0)
    first.disconnect()
    first.put("done", {})
    assert not first.listening and first.queue.empty() and second.listening
    with pytest.raises(TypeError):
        StreamTask(3, "c", "m", None, "model", [], unknown=True)


def test_save_failure_keeps_original_text_and_replacement_task(monkeypatch):
    monkeypatch.setattr(clock, "NOW", lambda: 12.)
    task = StreamTask(1, "chat", "message", None, "model", [], began=10., spent_ms=150)
    active = {task.message_id: task}
    monkeypatch.setattr(chat_limits, "STREAMS", active)
    replacement = object()
    recorded = []

    async def read():
        task.content = "ответ"

    async def store(*args, **kwargs):
        active[task.message_id] = replacement
        raise HTTPException(503, {"message": "нет места"})

    def finish(mid, chat, content, status, *args, **kwargs):
        recorded.append((mid, chat, content, status, kwargs["error"], kwargs["total_ms"]))
        return True

    events = []
    monkeypatch.setattr(task, "_read", read)
    monkeypatch.setattr(chat_records, "_finish_answer", store)
    monkeypatch.setattr(chat_records, "_finish", finish)
    monkeypatch.setattr(chat_context, "_answered", lambda current, status: events.append((current, status)))
    asyncio.run(task.run())
    assert recorded == [("message", "chat", "ответ", "error", "нет места", 2150)]
    assert events == [(task, "error")] and active == {task.message_id: replacement}
    assert task.queue.get_nowait() == ("error", "нет места")
