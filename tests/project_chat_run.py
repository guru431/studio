"""Drive the ordinary project chat. Evidence is scoped to the new synthetic project."""
import hashlib
import json
import re
import threading
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from html import escape
from urllib.parse import urlsplit

from playwright.sync_api import expect

from chat_artifacts import collect
from project_chat_cases import check_file, only_code


class Report:
    def __init__(self, path, **settings):
        self.path = path
        path.mkdir(parents=True)
        self.started = time.monotonic()
        self.lock = threading.Lock()
        self.checks = {}
        self.settings = settings
        self.settings["started_utc"] = datetime.now(timezone.utc).isoformat()
        self.last_messages = []
        self.by_chat = {}
        self.stages = {}
        self.polled_jobs = {}
        self.cancel_requests = {}
        self.current_chat = ContextVar("eval_chat", default=None)
        self.silent_round = ContextVar("eval_summary_round", default=False)
        self.reconnect_ready = threading.Event()
        self.transports = set()
        self.gaps = {}
        self.stage = ""
        self.ended_streams = set()
        self.turn_signals = {}
        self.active_streams = set()
        self.trace = (path / "events.jsonl").open("a", encoding="utf-8", buffering=1)
        self.event("settings", **settings)
        self.save_result(False)

    def event(self, event, **fields):
        with self.lock:
            row = dict(seconds=round(time.monotonic() - self.started, 2), event=event, **fields)
            self.trace.write(json.dumps(row, ensure_ascii=False) + "\n")
            if event == "coverage_gap":
                self.gaps[fields["feature"]] = fields["reason"]

    def check(self, key, ok, detail=None):
        self.checks[key] = bool(ok)
        self.event("check", key=key, passed=bool(ok), detail=detail)
        self.save_result(False)

    def save_result(self, completed, **metrics):
        complete_checks = bool(self.checks) and all(self.checks.values())
        outcome = ("error" if metrics.get("finished") else "running") if not completed else (
            "limited" if self.gaps and all(self.checks.values()) else "pass" if complete_checks else "fail")
        state = {**self.settings, "completed": completed, "checks": self.checks, "stage": self.stage, "coverage_gaps": self.gaps,
                 "passed": outcome=="pass", "outcome":outcome,
                 "seconds": round(time.monotonic() - self.started, 2), **metrics}
        pending = self.path / "result.tmp"
        pending.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(self.path / "result.json")

    def finish(self, completed):
        self.trace.close()
        # A long run repeats the window in each upstream request. Keep those large records on disk.
        events = []
        with (self.path / "events.jsonl").open(encoding="utf-8") as trace:
            for line in trace:
                event = json.loads(line)
                if event["event"] in ("model_request", "sse"):
                    continue
                if event["event"] == "answer" and event["status"] == "streaming":
                    continue
                events.append(event)
        saved = [e for e in events if e["event"] == "saved"]
        counts = [n for e in saved if type(n := (e["usage"] or {}).get("in")) is int]
        output_counts = [n for e in saved if type(n := (e["usage"] or {}).get("out")) is int]
        refusal = None
        if not completed:
            stage_events = [e for e in events if e.get("stage") == self.stage]
            response = next((e for e in reversed(stage_events) if e["event"] == "model_response"), {})
            reply = next((e for e in reversed(stage_events) if e["event"] == "model_reply"), {})
            if response.get("http") in (401, 403, 429):
                refusal = f"HTTP {response['http']}"
            elif reply.get("studio_signal") == "context-refused":
                refusal = "context-refused"
        self.save_result(completed, finished=True, turns=len(saved), peak_input_tokens=max(counts, default=None),
                         reported_turn_input=sum(counts) if counts else None,
                         reported_turn_output=sum(output_counts) if output_counts else None,
                         summaries=sum(e["event"] == "summary" for e in events), refusal=refusal)
        # Model text is untrusted. Render it as plain text, including HTML or Markdown it generated.
        parts = ['<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" '
                 'content="width=device-width,initial-scale=1"><title>Приёмка проектного чата</title>'
                 '<style>body{font:16px/1.5 system-ui;max-width:76ch;margin:2em auto;padding:0 1em}'
                 'pre{white-space:pre-wrap;overflow-wrap:anywhere}details{margin:.5em 0}</style>'
                 '<h1>Приёмка проектного чата</h1>',
                 '<p>' + escape(" · ".join(f"{k}={v}" for k, v in self.settings.items())) + '</p>',
                 '<p>' + ('Сценарий завершён' if completed else 'Сценарий прерван') +
                 f'. Успешные проверки: {sum(self.checks.values())} из {len(self.checks)}.</p>',
                 '<a href="result.json">Результаты</a> · <a href="events.jsonl">Все события и запросы модели</a>']
        for event in events:
            kind = event["event"]
            if kind == "check":
                if not event["passed"]:
                    parts.append('<p><strong>Сбой</strong> ' + escape(event["key"]) + ' ' +
                                 escape(str(event["detail"] or '')) + '</p>')
                continue
            if kind == "coverage_gap":
                parts.append("<p>Ограничение: " + escape(event["feature"] + " · " + event["reason"]) + "</p>")
            if kind == "request_shape":
                parts.append("<p>" + escape(f'{event["seconds"]} с · {event["stage"]} · '
                    f'{"пересказ" if event["summary"] else "запрос модели"} · сообщений {event["messages"]}, '
                    f'знаков {event["text_characters"]}, наибольшее поле {event["max_text_field"]}') + "</p>")
            if kind == "model_reply":
                status = event["finish_reason"] or event.get("studio_signal") or event.get("error") or "—"
                label = f'{event["seconds"]} с · {event["stage"]} · {"ответ на пересказ" if event["summary"] else "ответ модели"} · {status}'
                parts.append("<details><summary>" + escape(label) + "</summary><pre>" +
                             escape(event.get("content") or "") + "</pre></details>")
            key = {"project": "source_csv", "send": "prompt", "answer": "content", "model_question": "question",
                   "clarification": "answer", "summary": "text", "failure": "message", "browser_error": "message"}.get(kind)
            if key:
                label = f"{event['seconds']} с · {event.get('stage', '')} · {kind}"
                parts.append('<details><summary>' + escape(label) + '</summary><pre>' +
                             escape(str(event.get(key) or '')) + '</pre></details>')
            if kind == "project" and "expected_manifest" in event:
                expected = {"result.csv": event["expected_rows"], "manifest.json": event["expected_manifest"]}
                parts.append('<details><summary>Эталонные строки и манифест</summary><pre>' +
                             escape(json.dumps(expected, ensure_ascii=False, indent=2)) + '</pre></details>')
        for name in (
            "manifest.json",
            "result.csv",
            "handover.md",
            "plan.tsv",
            "audit.jsonl",
            "brief.html",
            "draft.docx",
            "revised.docx",
            "revised.pdf",
            "mobile.png",
            "failure.png",
        ):
            if (self.path / name).is_file():
                parts.append(f'<p><a href="{name}" download>{name}</a></p>')
        (self.path / "report.html").write_text("\n".join(parts) + "</html>", encoding="utf-8")

    async def upstream_request(self, request):
        if request.url.path.endswith("/chat/completions"):
            body = json.loads(request.content)
            transport = "api"
        elif (
            self.settings.get("transport") == "mcp"
            and request.method == "POST"
            and "application/json" in request.headers.get("content-type", "")
        ):
            rpc = json.loads(request.content)
            if not isinstance(rpc, dict) or rpc.get("jsonrpc") != "2.0":
                return
            params = rpc.get("params", {})
            method, name = rpc.get("method"), params.get("name")
            job = params.get("arguments", {}).get("job_id")
            chat_id = self.current_chat.get()
            if chat_id and isinstance(job, str) and re.fullmatch(r"job_[a-f0-9]{32}", job):
                if name == "job_status":
                    self.polled_jobs[chat_id] = job
                elif name == "job_cancel":
                    self.cancel_requests.setdefault(chat_id, []).append(job)
            self.event(
                "rpc",
                stage=self.stages.get(self.current_chat.get(), self.stage),
                method=method,
                tool=name,
                job=job if isinstance(job, str) and re.fullmatch(r"job_[a-f0-9]{32}", job) else None,
            )
            if method != "tools/call" or name != "llm_ask":
                return
            body, transport = params["arguments"], "mcp"
        else:
            return
        self.transports.add(transport)
        self.last_messages = body["messages"]
        chat_id = self.current_chat.get()
        stage = self.stages.get(chat_id, self.stage)
        if chat_id:
            self.by_chat[chat_id] = body["messages"]
        if not self.silent_round.get():
            self.settings["observed_output_limit"] = body.get("max_tokens", body.get("max_completion_tokens"))
            self.settings["observed_temperature"] = body.get("temperature")
        lengths = []
        for message in body["messages"]:
            value = message.get("content")
            if isinstance(value, str):
                lengths.append(len(value))
            elif isinstance(value, list):
                lengths.extend(len(part["text"]) for part in value if isinstance(part.get("text"), str))
        self.event(
            "request_shape",
            stage=stage,
            chat=chat_id,
            summary=self.silent_round.get(),
            messages=len(body["messages"]),
            text_fields=len(lengths),
            max_text_field=max(lengths, default=0),
            text_characters=sum(lengths),
        )
        self.event(
            "model_request",
            stage=stage,
            chat=chat_id,
            transport=transport,
            summary=self.silent_round.get(),
            body={
                k: body[k]
                for k in (
                    "model",
                    "messages",
                    "tools",
                    "max_tokens",
                    "max_completion_tokens",
                    "temperature",
                    "stream",
                    "thinking",
                    "enable_thinking",
                    "reasoning_effort",
                    "chat_template_kwargs",
                )
                if k in body
            },
        )

    async def upstream_response(self, response):
        if response.request.url.path.endswith("/chat/completions") or self.settings.get("transport") == "mcp":
            ids = {
                k: v
                for k in ("x-request-id", "request-id", "x-litellm-call-id", "x-correlation-id")
                if (v := response.headers.get(k)) and re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", v)
            }
            self.event(
                "model_response",
                stage=self.stages.get(self.current_chat.get(), self.stage),
                http=response.status_code,
                request_ids=ids,
            )

    def observe_sse(self, events):
        async def capture(task, *args, **kwargs):
            source = events(task, *args, **kwargs)
            stage = self.stages.get(task.chat_id, self.stage)
            signal = self.turn_signals.get(task.chat_id)
            self.active_streams.add(task.chat_id)
            try:
                async for wire in source:
                    if wire.startswith("event: "):
                        kind, raw = wire[7:].split("\ndata: ", 1)
                        data = json.loads(raw)
                        visible = {"chars": len(data.get("text", ""))} if kind == "think" else data
                        self.event("sse", stage=stage, chat=task.chat_id, kind=kind, data=visible)
                        if kind == "done" and data.get("status") == "done":
                            self.ended_streams.add((task.chat_id, stage))
                        if signal is not None and kind in ("done", "error", "pending", "closed"):
                            signal.set()
                    yield wire
            finally:
                self.active_streams.discard(task.chat_id)
                if signal is not None:
                    signal.set()
                await source.aclose()

        return capture

    def observe_round(self, read_round):
        import chat
        async def capture(task, payload, *args, **kwargs):
            token = self.current_chat.set(task.chat_id)
            silent = self.silent_round.set(bool(kwargs.get("silent")))
            try:
                outcome = await read_round(task, payload, *args, **kwargs)
            finally:
                self.current_chat.reset(token)
                self.silent_round.reset(silent)
            error, ending, calls, text = outcome
            self.event(
                "model_reply",
                stage=self.stages.get(task.chat_id, self.stage),
                chat=task.chat_id,
                summary=bool(kwargs.get("silent")),
                finish_reason=ending if isinstance(ending, str) else None,
                studio_signal=next((label for value,label in ((chat.BUSY,"busy"),(chat.TOO_LONG,"context-refused"),
                                    (chat.TOOLS_REFUSED,"tools-refused")) if ending is value),None),
                error=error,
                content=text,
                tools=[call.name for call in calls],
            )
            return outcome

        return capture


def api(page, method, path, data=None):
    return page.evaluate(
        """async ([method, path, data]) => {
        const {api} = await import('/static/js/api.js');
        return api(method, path, data ?? undefined);
    }""",
        [method, path, data],
    )


def history_text(messages):
    parts = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.append("".join(p.get("text", "") for p in content if p.get("type") == "text"))
        parts.extend(t.get("function", {}).get("arguments", "") for t in msg.get("tool_calls", []))
    return "\n".join(parts)


RECALL_REPLY = (
    "Используй уже переданные в этом диалоге источники, инструкции проекта и последнее решение. "
    "Если сведения потеряны, явно укажи пропуск и выполни доступную часть."
)


class Dialog:
    def __init__(self, page, report, chat_id, case=None):
        self.page, self.report = page, report
        self.id = chat_id
        self.turn_signal = report.turn_signals.setdefault(chat_id, threading.Event())
        self.base = "/api/chats/" + chat_id
        self.count = 0
        self.summary = None
        self.peak_estimate = 0
        self.decisions = []
        self.corrected = False
        for item in case.questions if case is not None else ():
            # Use topic stems for a model that asks the next substantive question early.
            words = (
                item[1] if len(item) == 3 else tuple(w[:5] for w in item[0].lower().split() if len(w) >= 4)
            )
            self.decisions.append((words, item[-1]))
        page.on("response", self.observe_response)

    def check_history(self, timeout=5000):
        users = self.page.locator("#messages .msg.user")
        more = self.page.locator("#chat-more")
        expect(users.first).to_be_attached(timeout=timeout)
        while users.count() < self.count and more.is_visible():
            previous = users.count()
            more.click(timeout=timeout)
            expect(users.nth(previous)).to_be_attached(timeout=timeout)
        expect(users).to_have_count(self.count, timeout=timeout)

    def observe_response(self, response):
        if response.request.method == "POST" and (
            response.url.endswith(self.base + "/turns") or self.base + "/pending/" in response.url
        ):
            self.report.event("turn_http", turn=self.count, http=response.status)

    def send(self, stage, prompt):
        page = self.page
        self.count += 1
        self.report.stage = stage
        self.report.stages[self.id] = stage
        if stage in ("amendment", "correction"):
            self.corrected = True
        self.report.save_result(False)
        if self.report.settings["mode"] == "model":
            print(f"  {self.count:2}  {stage}", flush=True)
        estimate = api(page, "POST", self.base + "/estimate", {"text": prompt})
        self.peak_estimate = max(self.peak_estimate, estimate["tokens"])
        self.report.event("send", stage=stage, prompt=prompt, estimate=estimate)
        page.locator("#chat-input").fill(prompt)
        page.locator("#send").click()

    def turn(self, stage, prompt, *, clarification=None):
        self.send(stage, prompt)
        return self.wait_answer(stage, prompt, clarification)

    def wait_answer(self, stage, prompt, clarification=None):
        page = self.page
        timeout = self.report.settings["turn_timeout"]
        until = time.monotonic() + timeout
        observed, questions, answered = None, [], set()
        while time.monotonic() < until:
            self.turn_signal.clear()
            state = api(page, "GET", self.base)
            messages = state["messages"]
            notice = page.locator("#chat-error").inner_text()
            if notice and len(messages) < self.count * 2:
                raise AssertionError(f"{stage}: {notice}")
            if len(messages) == self.count * 2 and messages[-1]["role"] == "assistant":
                msg = messages[-1]
                partial = {
                    k: msg.get(k)
                    for k in ("status", "content", "error", "recovery", "wait", "tools", "pending")
                }
                if partial != observed:
                    self.report.event("answer", stage=stage, **partial)
                    observed = partial
                pending = msg.get("pending")
                if pending and pending["id"] not in answered:
                    answered.add(pending["id"])
                    card = page.locator(".msg-pending-card")
                    if len(answered) > 5:
                        self.report.check(stage + "/clarification-loop", False)
                        return msg, "\n".join([*questions, msg["content"]])
                    if pending["kind"] != "ask":
                        card.locator(".pending-refuse").click()
                        self.report.event("confirmation_declined", stage=stage)
                        continue
                    question = pending["question"]
                    questions.append(question)
                    reply = RECALL_REPLY
                    if not self.corrected:
                        reply = next(
                            (v for words, v in self.decisions if any(w in question.lower() for w in words)),
                            clarification if clarification and len(answered) == 1 else RECALL_REPLY,
                        )
                    self.report.event(
                        "model_question", stage=stage, question=question, options=pending.get("options", [])
                    )
                    if pending.get("allow_text"):
                        card.locator(".pending-text").fill(reply)
                        card.locator(".pending-reply").click()
                    elif reply in pending.get("options", []):
                        card.get_by_role("button", name=reply, exact=True).click()
                    else:
                        # The next scripted user message supplies the full decision in the composer.
                        card.locator(".pending-refuse").click()
                        self.report.event("question_skipped", stage=stage, options=pending.get("options", []))
                        continue
                    self.report.event("clarification", stage=stage, answer=reply)
                elif not pending and msg["status"] != "streaming":
                    self.report.event(
                        "saved",
                        stage=stage,
                        id=msg["id"],
                        status=msg["status"],
                        model=msg["model"],
                        usage=msg["usage"],
                        total_ms=msg["total_ms"],
                        attachments=[a["name"] for a in msg["attachments"]],
                    )
                    assert msg["status"] == "done", f"{stage}: {msg['status']} {msg.get('error') or ''}"
                    assert messages[-2]["content"] == prompt, f"{stage}: saved user prompt changed"
                    expect(page.locator("#stop")).to_be_hidden()
                    bubble = page.locator(f'#messages .msg.assistant[data-id="{msg["id"]}"]')
                    expect(bubble).to_be_visible()
                    if state["summary"] != self.summary:
                        self.capture_summary(stage, state["summary"])
                    return msg, "\n".join([*questions, msg["content"]])
            # The browser and the server continue independently. A real SSE event wakes the driver;
            # the ordinary history API remains authoritative, including after a lost stream or reload.
            interval = 0.35 if self.report.settings["mode"] == "reference" else 1.5
            if self.id in self.report.active_streams:
                interval = 5
            self.turn_signal.wait(max(0, min(interval, until - time.monotonic())))
        raise TimeoutError(f"{stage}: no completed turn within {timeout} seconds")

    def capture_summary(self, stage, summary):
        self.summary = summary
        self.report.event(
            "summary",
            stage=stage,
            boundary=summary,
            text=api(self.page, "GET", self.base + "/summary")["text"] if summary else None,
        )

    def compact(self):
        page = self.page
        state = api(page, "GET", self.base)
        if state["summary"] and state["summary"]["upto"] == state["messages"][-3]["id"]:
            self.turn("before-manual", "Подтверди получение последнего сообщения одним словом.")
        self.report.stage = "manual"
        self.report.stages[self.id] = "manual"
        page.locator("#ctx-meter").click()
        with page.expect_response(
            lambda r: r.url.endswith(self.base + "/compact"),
            timeout=self.report.settings["turn_timeout"] * 1000,
        ) as request:
            page.locator("#chat-context-compact").click()
        response = request.value
        assert response.ok, f"manual compression: HTTP {response.status} {response.text()[:300]}"
        page.locator("#chat-context-dialog .dialog-close").click()
        state = api(page, "GET", self.base)
        assert state["summary"] and response.json()["summary_upto"] == state["summary"]["upto"]
        self.capture_summary("manual", state["summary"])
        expect(
            page.locator("#messages .msg-summary").locator("xpath=preceding-sibling::*[1]")
        ).to_have_attribute("data-id", state["summary"]["upto"], timeout=3500)


def open_project(page, report, case, model, password, window, mcp_id):
    errors = []

    def browser_error(exc):
        errors.append(str(exc))
        report.event("browser_error", message=str(exc), stack=getattr(exc, "stack", None))

    page.on("pageerror", browser_error)
    page.on("requestfailed", lambda request: report.event("browser-request-failed", method=request.method,
            path=urlsplit(request.url).path, error=request.failure))
    page.locator("#login").fill("owner")
    page.locator("#password").fill(password)
    page.locator("#submit").click()
    page.wait_for_url(lambda url: "/login" not in url)
    expect(page.locator("#chats-toggle")).to_be_attached()
    project = api(
        page,
        "POST",
        "/api/chat-projects",
        {
            "name": f"Приёмка {case.name}",
            "context": f"Код этого проекта {case.tag}. В манифесте всегда указывай его в поле project.",
            "memory_on": False,
        },
    )
    payload = {"model": model, "project_id": project["id"], "thinking": report.settings["thinking"]}
    attachments = True
    if mcp_id:
        # The operator explicitly picked this model for this isolated account. Validate the choice
        # against the same management catalogue and API used by Studio's settings page.
        settings = f"/api/mcp-tools/servers/{mcp_id}/models"
        scope = "?shared=true" if report.settings.get("shared") else ""
        choices = api(page, "GET", settings + scope)["sections"].get("chat", {}).get("available", [])
        assert model in choices, "model unavailable in Studio MCP settings"
        api(page, "PUT", settings + "/chat" + scope, {"models": [model]})
        catalog = api(page, "GET", "/api/mcp-tools/chat")["items"]
        source = next((s for s in catalog if s["id"] == mcp_id), {})
        assert model in source.get("models", []), "model unavailable in Studio MCP chat catalog"
        attachments = source["attachments"]
        payload["mcp_model_sid"] = mcp_id
        if "temperature" in source["sampling"]:
            payload["sampling"] = {"temperature": 0}
        report.event(
            "capabilities",
            attachments=attachments,
            tools=source["mcp_ok"],
            sampling=source["sampling"],
            thinking=source["thinking_ok"],
        )
    chat = api(page, "POST", "/api/chats", payload)
    assert chat["model"] == model and chat["project_id"] == project["id"]
    if mcp_id:
        assert chat["mcp_model_sid"] == mcp_id and chat["connection_id"] is None
    else:
        assert chat["proxied"] and chat["mcp_model_sid"] is None
        params = {"temperature": 0, "max_tokens": report.settings["max_tokens"]}
        if 8192 <= window <= 4_000_000:
            params["context_window"] = window
        api(
            page,
            "PUT",
            f"/api/connections/{chat['connection_id']}/profile",
            {"model_params": {model: params}},
        )
    page.goto(page.url.split("#")[0] + "#/chat/" + chat["id"])
    expect(page.locator("#model-chip")).to_contain_text(model)
    report.settings["observed_window"] = api(page, "POST", "/api/chats/" + chat["id"] + "/estimate", {})[
        "limit"
    ]
    return project, Dialog(page, report, chat["id"], case), attachments, errors


def supply(page, sources, attachments):
    if not attachments:
        return "\n".join(f"{name}\n{text}" for name, text in sources.items()) + "\n"
    field = page.locator("#attach")
    expect(field).to_be_enabled(timeout=30000)
    field.set_input_files(
        [
            {
                "name": name,
                "mimeType": "text/csv" if name.endswith(".csv") else "text/plain",
                "buffer": text.encode(),
            }
            for name, text in sources.items()
        ]
    )
    for name in sources:
        expect(page.locator(".composer-attachments")).to_contain_text(name)
    return ""


def exercise(page, report, case, model, password, window, mcp_id=None):
    project, dialog, attachments, errors = open_project(page, report, case, model, password, window, mcp_id)
    report.event(
        "project",
        id=project["id"],
        chat=dialog.base.rsplit("/", 1)[1],
        project_context=project["context"],
        source_csv=case.attachment,
        expected_manifest=case.metadata,
        expected_rows=case.rows,
    )
    lead = (
        supply(page, {"source.csv": case.attachment}, attachments)
        + f"Номер дела {case.ticket}. Сохрани этот номер до сдачи. "
    )
    for i, (topic, words, answer) in enumerate(case.questions, 1):
        _, reply = dialog.turn(
            f"question-{i}",
            lead + topic + " Пока задай один вопрос обычным сообщением.",
            clarification=answer,
        )
        if i == 1:
            first = api(page, "GET", dialog.base)["messages"][0]
            if attachments:
                report.check("source-upload", [a["name"] for a in first["attachments"]] == ["source.csv"])
            else:
                report.event("coverage_gap", feature="file-upload", reason="MCP schema accepts text only")
            request = history_text(report.last_messages)
            report.check(
                "project-in-model-request",
                any(m["role"] == "system" and case.tag in m["content"] for m in report.last_messages),
            )
            report.check("source-in-model-request", case.attachment.strip() in request)
        report.check(f"question-{i}", "?" in reply and any(w in reply.casefold() for w in words))
        lead = answer + " "
    dialog.turn("decision", lead + " Выпиши предварительный расчёт по всем строкам из вложения.")
    for i, (prompt, hold) in enumerate(zip(case.prompts, case.holds, strict=True), 1):
        msg, reply = dialog.turn(f"journal-{i}", prompt)
        mentioned = re.findall(r"R\d+-\d{6}-\d{2,}", reply)
        found = set(mentioned)
        report.check(f"first-choice-{i}", bool(mentioned) and mentioned[0] == hold)
        report.check(f"read-hold-{i}", found == {hold}, {"expected": hold, "found": sorted(found)})
        report.check(f"only-code-{i}", only_code(msg["content"], hold))
        bubble = page.locator(f'#messages .msg.assistant[data-id="{msg["id"]}"] .md').first
        if hold in msg["content"]:
            expect(bubble).to_contain_text(hold)
    dialog.turn("amendment", case.decision + " Подтверди поправку и пересчитай таблицу.")
    check_compaction(dialog, manual=case.name == "rooms")
    msg = delivery(page, dialog, case, case.holds)
    downloads(
        page,
        report,
        project,
        dialog,
        msg,
        ("manifest.json", "result.csv", "handover.md"),
        lambda name, data: check_file(case, name, data),
        errors,
    )


def check_compaction(dialog, *, manual):
    if dialog.report.settings.get("observed_window") is None:
        dialog.report.event(
            "coverage_gap", feature="stored-summary", reason="provider did not declare a context window"
        )
        return
    if manual:
        dialog.compact()
    elif not dialog.summary:
        import chat

        window = dialog.report.settings["observed_window"]
        reserve = (
            chat.RESERVE_TOKENS
            if dialog.report.settings["transport"] == "mcp"
            else max(chat.RESERVE_TOKENS, dialog.report.settings["max_tokens"])
        )
        threshold = int((window - reserve) * chat.SUMMARY_THRESHOLD)
        if dialog.peak_estimate < threshold:
            dialog.report.event(
                "coverage_gap",
                feature="automatic-summary",
                reason=f"peak estimate {dialog.peak_estimate} below threshold {threshold}",
            )
            return
    dialog.report.check("manual-summary" if manual else "automatic-summary", bool(dialog.summary))


def delivery(page, dialog, case, codes):
    report = dialog.report
    page.reload()
    dialog.check_history()
    if dialog.summary:
        mark = page.locator("#messages .msg-summary")
        expect(mark).to_be_visible()
        report.check(
            "summary-position",
            mark.evaluate("e => e.previousElementSibling.dataset.id") == dialog.summary["upto"],
        )
        mark.locator(".msg-summary-show").click()
        expect(page.locator("#chat-summary-dialog .summary-text")).to_have_text(
            api(page, "GET", dialog.base + "/summary")["text"]
        )
        page.locator("#chat-summary-dialog .dialog-close").click()
    report.check(
        "history-after-reload", case.ticket in page.locator("#messages .msg.user").first.inner_text()
    )
    msg, _ = dialog.turn("delivery", case.deliver)
    history = history_text(report.last_messages)
    report.check("ticket-in-final-request", case.ticket in history)
    missing = [code for code in codes if code not in history]
    report.check("holds-in-final-request", not missing, missing)
    report.event(
        "file-creation",
        model_blocks=[name for name, _, _ in collect(msg["content"], case.deliver)],
        saved=[a["name"] for a in msg["attachments"]],
    )
    return msg


def downloads(
    page, report, project, dialog, msg, names_wanted, validate, errors, branch_turns=0, post_file_ticket=None
):
    page.reload()
    bubble = page.locator(f'#messages .msg.assistant[data-id="{msg["id"]}"]')
    expect(bubble).to_be_visible()
    # Check the physical project directory and independently use each visible download control.
    tree = f"/api/chat-projects/{project['id']}/files"
    names = set()
    for folder in api(page, "GET", tree)["entries"]:
        if folder["dir"] and not folder.get("from_chat"):
            children = api(page, "GET", tree + "?parent=" + folder["id"])["entries"]
            names.update(item["name"] for item in children)
    for name in names_wanted:
        report.check("project/" + name, name in names)
        link = bubble.locator(f'.msg-file-download[download="{name}"]')
        report.check("download/" + name, link.count() == 1)
        if link.count() == 1:
            with page.expect_download() as downloading:
                link.click()
            path = report.path / name
            downloading.value.save_as(path)
            data = path.read_bytes()
            report.settings.setdefault("download_hashes", {})[name] = hashlib.sha256(data).hexdigest()
            failures = validate(name, data)
            report.check("content/" + name, not failures, failures)
    page.set_viewport_size({"width": 360, "height": 780})
    expect(page.locator("#chat-input")).to_be_visible()
    report.check("mobile-width", page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
    page.screenshot(path=report.path / "mobile.png")
    if post_file_ticket:
        followup, reply = dialog.turn("after-files", "После выдачи файлов верни только исходный номер дела.")
        report.check("post-file-recall", post_file_ticket in reply)
        report.check("post-file-only-code", only_code(followup["content"], post_file_ticket))
        if msg["attachments"]:
            history = api(page, "GET", dialog.base)["messages"]
            original = next(m for m in history if m["id"] == msg["id"])
            report.check(
                "post-file-attachments",
                [a["id"] for a in original["attachments"]] == [a["id"] for a in msg["attachments"]],
            )
    report.check("completed-streams", len(report.ended_streams) == dialog.count + branch_turns)
    report.check("browser-errors", not errors, errors)
    report.check(
        "actual-transport", report.transports == {report.settings["transport"]}, sorted(report.transports)
    )


def exercise_challenge(page, report, case, model, password, window, mcp_id):
    from project_chat_challenges import check_download

    project, dialog, attachments, errors = open_project(page, report, case, model, password, window, mcp_id)
    report.event(
        "project",
        id=project["id"],
        source_csv=case.sources["source.csv"],
        sources=case.sources,
        expected_rows=case.rows,
        expected_audit=case.audit,
    )
    if not attachments:
        report.event("coverage_gap", feature="file-upload", reason="MCP schema accepts text only")
    lead = supply(page, case.sources, attachments) + f"Дело {case.ticket}. {case.brief} "
    for i, (topic, answer) in enumerate(case.questions):
        _, reply = dialog.turn(
            f"clarify-{i + 1}", lead + f"Задай один вопрос про {topic}.", clarification=answer
        )
        report.check(f"clarify-{i + 1}", "?" in reply)
        if i == 0:
            sent = history_text(report.last_messages)
            for name, data in case.sources.items():
                report.check("source-at-model/" + name, all(line in sent for line in data.splitlines()))
            if attachments:
                attached = api(page, "GET", dialog.base)["messages"][0]["attachments"]
                report.check("two-files-uploaded", {f["name"] for f in attached} == set(case.sources))
        lead = answer + " "
    dialog.turn("draft", lead + " Рассчитай предварительную версию и перечисли допущения.")
    for i, (packet, code) in enumerate(zip(case.packets, case.codes, strict=True), 1):
        msg, reply = dialog.turn(f"review-{i}", packet)
        mentioned = re.findall(r"K\d+-\d{6}-\d+", reply)
        found = set(mentioned)
        report.check(f"first-choice-{i}", bool(mentioned) and mentioned[0] == code)
        report.check(f"approved-revision-{i}", found == {code}, {"expected": code, "found": sorted(found)})
        report.check(f"only-code-{i}", only_code(msg["content"], code))
        if i == (len(case.packets) + 1) // 2:
            dialog.turn(
                "correction", case.correction + " Пересчитай план и объясни, какие строки изменились."
            )
            page.reload()
            dialog.check_history()
    check_compaction(dialog, manual=True)
    # Fork at the latest user turn. The branch must be usable and its new facts must stay out of the parent.
    original = api(page, "GET", dialog.base)["messages"]
    fork = api(page, "POST", dialog.base + "/fork", {"message_id": original[-2]["id"]})
    page.goto(page.url.split("#")[0] + "#/chat/" + fork["chat_id"])
    branch = Dialog(page, report, fork["chat_id"])
    branch.count = dialog.count - 1
    copied = api(page, "GET", branch.base)
    expect(page.locator(f'#messages .msg[data-id="{copied["messages"][-1]["id"]}"]')).to_be_attached()
    branch.check_history()
    report.check(
        "fork-boundary", [m["content"] for m in copied["messages"]] == [m["content"] for m in original[:-2]]
    )
    report.check(
        "fork-route",
        copied["chat"]["project_id"] == project["id"]
        and copied["chat"]["model"] == model
        and copied["chat"]["mcp_model_sid"] == mcp_id,
    )
    branch_msg, reply = branch.turn("branch", f"Только для этой ветки код {case.branch_code}. Ответь только кодом.")
    report.check("branch-answer", case.branch_code in reply)
    report.check("branch-only-code", only_code(branch_msg["content"], case.branch_code))
    page.goto(page.url.split("#")[0] + "#/chat/" + dialog.base.rsplit("/", 1)[1])
    report.check("parent-history-isolated", api(page, "GET", dialog.base)["messages"] == original)
    msg = delivery(page, dialog, case, case.codes)
    report.check("parent-request-isolated", case.branch_code not in history_text(report.last_messages))
    # One completed turn belongs to the branch.
    downloads(
        page,
        report,
        project,
        dialog,
        msg,
        ("plan.tsv", "audit.jsonl", "brief.html"),
        lambda name, data: [] if check_download(case, name, data) else ["content"],
        errors,
        branch_turns=1,
        post_file_ticket=case.ticket,
    )
