"""Замер на локальной Studio с временной БД, подставным шлюзом и мостом. Только синтетические данные."""
import argparse
import asyncio
import base64
import binascii
import hashlib
import json
import logging
import math
import os
import statistics
import sys
import tempfile
import time
import tracemalloc
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pydantic_core
from fastapi import Request
from fastapi.responses import JSONResponse

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT / "tests"), str(ROOT)]

import auth
import bridge
import code_files
import db
import main
import state
from chat_dialogs import get_chat, list_chats
from fake_bridge import FakeMachine, T0, pid
from live_app import start_live_app
from test_ui_browser import code_online

now = time.perf_counter
lag = []
INSERT = ("INSERT INTO messages(id, chat_id, role, content, status, via, model, created)"
          " VALUES (?, ?, ?, ?, 'done', 'server', 'local-gemma-abl', ?)")


def pair(values):
    return [round(statistics.median(values), 3), round(sorted(values)[math.ceil(len(values) * .95) - 1], 3)]


def seed(conn, start, end, uid=1):
    conn.execute("BEGIN")
    for n in range(start, end):
        size = (12, 100, 600)[n] if n < 3 else 40
        prefix = "" if uid == 1 else f"{uid}-"
        cid = f"{prefix}chat-{n}"
        conn.execute("INSERT INTO chats(id,user_id,title,created,updated,seen) VALUES (?,?,?,?,?,?)",
                     (cid, uid, f"Sample {n}", T0, T0 + n, T0))
        conn.executemany(INSERT, ((f"{prefix}m{n}-{i}", cid, "assistant" if i % 2 else "user",
                                  ("sample " if i % 10 == 0 else "") + ("example " * (100 if n < 3 else 6)),
                                  T0 + n * 1000 + i // 2) for i in range(size)))
    conn.execute("COMMIT")


class Timer:
    """От входа в ASGI до начала ответа, без разбора ответа клиентом."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            task = asyncio.create_task(self.ticker())
            try:
                await self.app(scope, receive, send)
            finally:
                task.cancel()
            return
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = now()

        async def measured(message):
            if message["type"] == "http.response.start":
                message["headers"].append((b"x-time", str(1000 * (now() - started)).encode()))
            await send(message)

        await self.app(scope, receive, measured)

    async def ticker(self):
        while True:
            start = now()
            await asyncio.sleep(.01)
            lag.append(max(0, 1000 * (now() - start) - 10))


def comparison(handler):
    async def direct(request: Request):
        return JSONResponse(await handler(request=request, **request.path_params))
    return direct


def profile_sql(sql, plans):
    # Повторяем только чтения синтетического стенда, не печатаем текст SQL и значения параметров.
    sql = [s for s in sql if s.lstrip().upper().startswith(("SELECT", "WITH"))]
    if plans:
        for query in dict.fromkeys(sql):
            if any(key in query for key in ("ORDER BY d.created", "AS last_message_at", "AS asking",
                                            "d.id AS doc", "snippet(search")):
                print("plan", [r[3] for r in state.DB.execute("EXPLAIN QUERY PLAN " + query)])
    times = []
    for _ in range(10):
        start = now()
        for query in sql:
            state.DB.execute(query).fetchall()
        times.append(1000 * (now() - start))
    return {"reads": len(sql), "replay_ms": pair(times)}


def headers(uid):
    cookie, csrf = auth.create_session(uid)
    return {"Cookie": f"{auth.COOKIE}={cookie}", auth.CSRF_HEADER: csrf}


def serial(live, args):
    with httpx.Client(base_url=live.url, trust_env=False, headers=headers(1)) as client, closing(db.connect(live.db_path)) as conn:
        for start, end in [(0, 64), (64, 500)]:
            seed(conn, start, end)
            print("chats", end, flush=True)
            query = {"q": "sample"}
            page = client.post("/api/search", json=query).raise_for_status().json()["items"]
            cursor = {k: page[-1][k] for k in ("created", "part")}
            cursor["item"] = page[-1]["id"]
            for payload in [query, dict(query, before=cursor)]:
                measure(client, "/api/search", args, payload)
            for suffix in ([""] if start == 0 else ["", "/chat-0", "/chat-1", "/chat-2"]):
                reference = measure(client, "/api/chats" + suffix, args)
                for mode in ("python", "json", "pydantic"):
                    result = measure(client, "/api/bench/" + mode + suffix, args)
                    assert json.dumps(result, sort_keys=True) == json.dumps(reference, sort_keys=True)
            if start:
                short = measure(client, "/api/chats/chat-2?limit=12", args)
                assert short["messages"] == reference["messages"][-len(short["messages"]):]
            writes = []
            for n in range(args.repeat):
                conn.execute("BEGIN")
                start_write = now()
                conn.execute(INSERT, ("write", "chat-1", "assistant", "sample " * 100, T0))
                writes.append(1000 * (now() - start_write))
                conn.rollback()
            print("insert_ms", pair(writes))


def measure(client, path, args, data=None):
    def call():
        result = client.request("POST" if data else "GET", path, json=data)
        return result.raise_for_status()

    sql = []
    state.DB.set_trace_callback(sql.append)
    try:
        sample = call()
    finally:
        state.DB.set_trace_callback(None)
    extra = profile_sql(sql, args.plans) if "/bench/" not in path else {}
    expected = sample.json()
    times = []
    for _ in range(args.repeat):
        response = call()
        times.append(float(response.headers["x-time"]))
        assert response.json() == expected
    digest = hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()[:16]
    print(path, len(sample.content), pair(times), digest, extra, flush=True)
    return expected


class StreamMachine(FakeMachine):
    def _op_watch(self, req, events):
        for event in ({"k": "snapshot", "text": "a" * 140000}, {"k": "text", "text": "tail"}, {"k": "done"}):
            events.append({"t": "ev", "project": req["project"], "chat": req["chat"], "turn": "t-0", "e": event})
        return {"running": True}


def codecs(raw, repeat):
    encoded = base64.b64encode(raw).decode()
    payload = json.dumps({"data": encoded})
    for label, fn in [
        ("encode", lambda: base64.b64encode(raw).decode()),
        ("json", lambda: json.loads(payload)["data"]),
        ("rust", lambda: pydantic_core.from_json(payload, cache_strings=False)["data"]),
        ("base64", lambda: base64.b64decode(encoded, validate=True)),
        ("binascii", lambda: binascii.a2b_base64(encoded, strict_mode=True)),
        ("blocks", lambda: b"".join(binascii.a2b_base64(encoded[i:i + 262144], strict_mode=True)
                                    for i in range(0, len(encoded), 262144))),
    ]:
        expected = raw if label in ("base64", "binascii", "blocks") else encoded
        times = []
        for _ in range(repeat):
            start = now()
            result = fn()
            times.append(1000 * (now() - start))
            assert result == expected
        tracemalloc.start()
        fn()
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        print(label, pair(times), "peak_bytes", peak)


async def parallel(live, aid, files, repeat):
    base = f"/api/code/agents/{aid}"
    project = f"{base}/projects/{pid('sample')}"
    reader = live.add_user("reader")
    with closing(db.connect(live.db_path)) as conn:
        seed(conn, 2, 3, reader)
    owner, chat_reader, searcher = headers(1), headers(reader), headers(1)
    times = defaultdict(list)

    def timer(name, func):
        def timed(*args, **kwargs):
            start = now()
            result = func(*args, **kwargs)
            if name != "frame" or (result and result.get("t") == "res" and len(args[0].get("text", "")) > 65536):
                times[name].append(1000 * (now() - start))
            return result
        return timed

    call = bridge.call

    async def measured(aid, op, *args, **kwargs):
        start = now()
        result = await call(aid, op, *args, **kwargs)
        if op == "raw":
            times["bridge"].append(1000 * (now() - start))
        return result

    async with httpx.AsyncClient(base_url=live.url, trust_env=False, timeout=30) as client:
        (await client.post(base + "/open", json={}, headers=owner)).raise_for_status()

        async def request(name, session, path, body=None):
            start = now()
            result = await client.request("GET" if body is None else "POST", path, json=body, headers=session)
            result.raise_for_status()
            times[name].append(1000 * (now() - start))
            return result.content

        async def batch():
            contents, chat, search, events = await asyncio.gather(
                request("file", owner, project + "/files/download", {"path": filename}),
                request("chat", chat_reader, f"/api/chats/{reader}-chat-2?limit=12"),
                request("search", searcher, "/api/search", {"q": "sample"}),
                request("sse", owner, project + "/chats/11111111-1111-4111-8111-111111111111/live"))
            assert contents == raw and json.loads(chat)["messages"] and json.loads(search)["items"]
            assert b"event: snapshot" in events and b"event: text" in events and b"event: done" in events

        for filename, raw in files.items():
            print("KiB", len(raw) // 1024, flush=True)
            codecs(raw, repeat)
            await batch()
            times.clear()
            lag.clear()
            begin, cpu = now(), time.process_time()
            with patch.object(bridge, "_frame", timer("frame", bridge._frame)), \
                    patch.object(bridge, "call", measured), \
                    patch.object(code_files, "_raw_bytes", timer("decode", code_files._raw_bytes)):
                for _ in range(repeat):
                    await batch()
            elapsed = now() - begin
            print("req/s", round(4 * repeat / elapsed, 2), "CPU cores", round((time.process_time() - cpu) / elapsed, 2),
                  "lag_ms", pair(lag), "MiB/s", round(len(raw) * repeat / sum(times["file"]) * 1000 / 2**20, 2),
                  {key: pair(values) for key, values in times.items()}, flush=True)
            tracemalloc.start()
            await batch()
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            print("batch_peak_MiB", round(peak / 2**20, 2), flush=True)


async def generation(live, repeat):
    """Задержки подставного шлюза и генерации известны. Отдельно измеряем ожидание результата снаружи."""
    from fakes import PNG_REAL

    times = defaultdict(list)
    paths = {"/v1/chat/completions": "chat", "/slot/images/generations": "photo", "/slot/videos": "video"}
    delays = {"chat": .05, "photo": .1, "video": .3}

    async def gateway(request):
        kind = paths[request.url.path]
        start = now()
        await asyncio.sleep(.01)
        times["gateway"].append(1000 * (now() - start))
        start = now()
        await asyncio.sleep(delays[kind])
        times["model_" + kind].append(1000 * (now() - start))
        return await live.gw.builtin(request)

    live.gw.on.update(dict.fromkeys(paths, gateway))
    live.gw.video_status = "completed"
    async with httpx.AsyncClient(base_url=live.url, trust_env=False, headers=headers(1)) as client:
        async def job(kind, path, **kwargs):
            start = now()
            result = (await client.post(path, **kwargs)).raise_for_status()
            if kind == "chat":
                assert "event: done" in result.text
            else:
                status = path + "/" + result.json()["id"]
                async with asyncio.timeout(10):
                    while True:
                        body = (await client.get(status)).raise_for_status().json()
                        if body["state"] == "done":
                            break
                        assert body["state"] not in ("failed", "error", "cancelled")
                        await asyncio.sleep(.02)
            times[kind].append(1000 * (now() - start))

        for i in range(repeat + 1):
            cid = (await client.post("/api/chats", json={})).raise_for_status().json()["id"]
            await asyncio.gather(job("chat", f"/api/chats/{cid}/turns", json={"text": "test"}),
                                 job("photo", "/api/images", json={"prompt": "test", "size": "square"}),
                                 job("video", "/api/videos", data={"prompt": "test"},
                                     files={"image": ("sample.png", PNG_REAL, "image/png")}))
            if i == 0:
                times.clear()
        print("synthetic_generation_ms", {key: pair(values) for key, values in times.items()})


def browser_open(live, repeat):
    from browser import CHROMIUM_ARGS, find_browser, run_playwright
    from playwright import sync_api
    with run_playwright(sync_api) as driver:
        browser = driver.chromium.launch(executable_path=find_browser(), args=CHROMIUM_ARGS)
        page = browser.new_page(extra_http_headers={"Cookie": headers(1)["Cookie"]}, service_workers="block")
        page.goto(live.url + "/#/chat/chat-0")
        page.locator('.msg[data-id="m0-11"]').wait_for()
        values = []
        for i in range(repeat + 1):
            for n in (2, 0):
                ms = page.evaluate("""n => new Promise((resolve, reject) => {
                    const start = performance.now();
                    const timer = setTimeout(() => reject(Error('No text after 15s')), 15000);
                    const observer = new MutationObserver(() => {
                        const el = document.querySelector(n ? '.msg[data-id="m2-599"] .md' : '.msg[data-id="m0-11"] .md');
                        if (!el?.textContent) return;
                        clearTimeout(timer);
                        observer.disconnect();
                        requestAnimationFrame(() => resolve(performance.now() - start));
                    });
                    observer.observe(document.body, {subtree:true, childList:true});
                    location.hash = '#/chat/chat-' + n;
                })""", n)
                if n and i:
                    values.append(ms)
        print("first_text_ms", pair(values))
        browser.close()


def fragmented(socket):
    """Та же строка JSON в нескольких фрагментах одного сообщения WebSocket."""
    send = socket.send
    block = 256 * 1024

    def chunks(text):
        if len(text) <= block:
            return send(text)
        return send(text[i:i + block] for i in range(0, len(text), block))

    return chunks


def run(args):
    print(sys.version.split()[0], "p50/p95", args.repeat, flush=True)
    main.app.add_middleware(Timer)
    for suffix, handler in [("", list_chats), ("/{chat_id}", get_chat)]:
        for name, endpoint, model in [("python", handler, None), ("json", comparison(handler), None),
                                      ("pydantic", handler, dict[str, Any])]:
            main.app.add_api_route("/api/bench/" + name + suffix, endpoint, response_model=model)
    with tempfile.TemporaryDirectory(prefix="studio-benchmark-") as directory:
        live = start_live_app(Path(directory))
        logging.getLogger("studio").setLevel(logging.WARNING)
        try:
            if args.parallel or args.browser or args.generation:
                with closing(db.connect(live.db_path)) as conn:
                    seed(conn, 0, 500)
            else:
                serial(live, args)
            if args.browser:
                browser_open(live, args.repeat)
            if args.parallel:
                files = {f"sample-{k}": os.urandom(k * 1024) for k in (64, 1024, 8192)}
                aid, link = code_online(live, "owner", StreamMachine({"sample": {"files": files}}))
                try:
                    if args.fragments:
                        link._ws.send = fragmented(link._ws)
                    asyncio.run(parallel(live, aid, files, args.repeat))
                finally:
                    link.stop()
            if args.generation:
                asyncio.run(generation(live, args.repeat))
        finally:
            live.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=30)
    parser.add_argument("--plans", action="store_true")
    parser.add_argument("--parallel", action="store_true")
    parser.add_argument("--fragments", action="store_true", help="в --parallel разбить сообщение WebSocket по 256 КиБ")
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--generation", action="store_true")
    run(parser.parse_args())
