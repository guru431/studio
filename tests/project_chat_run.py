"""Drive the ordinary project chat. Evidence is scoped to the new synthetic project."""
import json
import re
import threading
import time
from html import escape

from playwright.sync_api import expect

from chat_artifacts import collect
from project_chat_cases import check_file


class Report:
    def __init__(self, path, **settings):
        self.path = path
        path.mkdir(parents=True)
        self.started = time.monotonic()
        self.lock = threading.Lock()
        self.checks = {}
        self.settings = settings
        self.last_messages = []
        self.stage = ""
        self.ended_streams = set()
        self.trace = (path / "events.jsonl").open("a", encoding="utf-8", buffering=1)
        self.event("settings", **settings)
        self.save_result(False)

    def event(self, event, **fields):
        with self.lock:
            row = dict(seconds=round(time.monotonic() - self.started, 2), event=event, **fields)
            self.trace.write(json.dumps(row, ensure_ascii=False) + "\n")

    def check(self, key, ok, detail=None):
        self.checks[key] = bool(ok)
        self.event("check", key=key, passed=bool(ok), detail=detail)
        self.save_result(False)

    def save_result(self, completed, **metrics):
        state = {**self.settings, "completed": completed, "checks": self.checks, "stage": self.stage,
                 "passed": completed and bool(self.checks) and all(self.checks.values()),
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
                if event["event"] in ("model_request", "model_reply", "sse"):
                    continue
                if event["event"] == "answer" and event["status"] == "streaming":
                    continue
                events.append(event)
        saved = [e for e in events if e["event"] == "saved"]
        counts = [e["usage"]["in"] for e in saved if e["usage"] and "in" in e["usage"]]
        self.save_result(completed, turns=len(saved), peak_input_tokens=max(counts, default=None),
                         summaries=sum(e["event"] == "summary" for e in events))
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
            key = {"project": "source_csv", "send": "prompt", "answer": "content",
                   "clarification": "answer", "summary": "text", "failure": "message"}.get(kind)
            if key:
                label = f"{event['seconds']} с · {event.get('stage', '')} · {kind}"
                parts.append('<details><summary>' + escape(label) + '</summary><pre>' +
                             escape(str(event.get(key) or '')) + '</pre></details>')
            if kind == "project":
                expected = {"result.csv": event["expected_rows"], "manifest.json": event["expected_manifest"]}
                parts.append('<details><summary>Эталонные строки и манифест</summary><pre>' +
                             escape(json.dumps(expected, ensure_ascii=False, indent=2)) + '</pre></details>')
        for name in ("manifest.json", "result.csv", "handover.md", "mobile.png", "failure.png"):
            if (self.path / name).is_file():
                parts.append(f'<p><a href="{name}">{name}</a></p>')
        (self.path / "report.html").write_text("\n".join(parts) + "</html>", encoding="utf-8")

    async def upstream_request(self, request):
        if request.url.path.endswith("/chat/completions"):
            body = json.loads(request.content)
            self.last_messages = body["messages"]
            self.event("model_request", stage=self.stage, body={k: body[k] for k in (
                "model", "messages", "tools", "max_tokens", "max_completion_tokens", "temperature",
                "stream", "thinking", "reasoning_effort", "chat_template_kwargs") if k in body})

    async def upstream_response(self, response):
        if response.request.url.path.endswith("/chat/completions"):
            self.event("model_response", stage=self.stage, http=response.status_code)

    def observe_sse(self, encode):
        def capture(kind, data):
            wire = encode(kind, data)
            visible = {"chars": len(data.get("text", ""))} if kind == "think" else data
            self.event("sse", stage=self.stage, kind=kind, data=visible)
            if kind == "done" and data.get("status") == "done":
                self.ended_streams.add(self.stage)
            return wire
        return capture

    def observe_round(self, read_round):
        async def capture(task, payload, *args, **kwargs):
            outcome = await read_round(task, payload, *args, **kwargs)
            error, ending, calls, text = outcome
            self.event("model_reply", stage=self.stage, summary=bool(kwargs.get("silent")),
                       finish_reason=ending if isinstance(ending, str) or ending is None else "busy",
                       error=error, content=text, tools=[call.name for call in calls])
            return outcome
        return capture


def api(page, method, path, data=None):
    return page.evaluate("""async ([method, path, data]) => {
        const {api} = await import('/static/js/api.js');
        return api(method, path, data ?? undefined);
    }""", [method, path, data])


class Dialog:
    def __init__(self, page, report, chat_id):
        self.page, self.report = page, report
        self.base = "/api/chats/" + chat_id
        self.count = 0
        self.summary = None
        page.on("response", self.observe_response)

    def observe_response(self, response):
        if response.request.method == "POST" and (response.url.endswith(self.base + "/turns")
                                                   or self.base + "/pending/" in response.url):
            self.report.event("turn_http", turn=self.count, http=response.status)

    def turn(self, stage, prompt, *, clarification=None):
        page = self.page
        self.count += 1
        self.report.stage = stage
        self.report.save_result(False)
        if self.report.settings["mode"] == "model":
            print(f"  {self.count:2}  {stage}", flush=True)
        self.report.event("send", stage=stage, prompt=prompt,
                          estimate=api(page, "POST", self.base + "/estimate", {"text": prompt}))
        page.locator("#chat-input").fill(prompt)
        page.locator("#send").click()
        until = time.monotonic() + 900
        observed, questions, answered = None, [], set()
        while time.monotonic() < until:
            state = api(page, "GET", self.base)
            messages = state["messages"]
            notice = page.locator("#chat-error").inner_text()
            if notice and len(messages) < self.count * 2:
                raise AssertionError(f"{stage}: {notice}")
            if len(messages) == self.count * 2 and messages[-1]["role"] == "assistant":
                msg = messages[-1]
                partial = {k: msg.get(k) for k in ("status", "content", "error", "recovery", "wait", "tools", "pending")}
                if partial != observed:
                    self.report.event("answer", stage=stage, **partial)
                    observed = partial
                pending = msg.get("pending")
                if pending and pending["id"] not in answered:
                    answered.add(pending["id"])
                    assert pending["kind"] == "ask" and clarification and len(answered) == 1, (
                        f"{stage}: unexpected pause; see events.jsonl")
                    questions.append(pending["question"])
                    card = page.locator(".msg-pending-card")
                    if pending.get("allow_text"):
                        card.locator(".pending-text").fill(clarification)
                        card.locator(".pending-reply").click()
                    elif clarification in pending.get("options", []):
                        card.get_by_role("button", name=clarification, exact=True).click()
                    else:
                        # The next scripted user message supplies the full decision in the composer.
                        card.locator(".pending-refuse").click()
                        self.report.event("question_skipped", stage=stage, options=pending.get("options", []))
                        continue
                    self.report.event("clarification", stage=stage, answer=clarification)
                elif not pending and msg["status"] != "streaming":
                    self.report.event("saved", stage=stage, id=msg["id"], status=msg["status"],
                                      model=msg["model"], usage=msg["usage"], total_ms=msg["total_ms"],
                                      attachments=[a["name"] for a in msg["attachments"]])
                    assert msg["status"] == "done", f"{stage}: {msg['status']} {msg.get('error') or ''}"
                    assert messages[-2]["content"] == prompt, f"{stage}: saved user prompt changed"
                    expect(page.locator("#stop")).to_be_hidden()
                    bubble = page.locator(f'#messages .msg.assistant[data-id="{msg["id"]}"]')
                    expect(bubble).to_be_visible()
                    if state["summary"] != self.summary:
                        self.capture_summary(stage, state["summary"])
                    return msg, "\n".join([*questions, msg["content"]])
            page.wait_for_timeout(350 if self.report.settings["mode"] == "reference" else 1500)
        raise TimeoutError(f"{stage}: no completed turn within 900 seconds")

    def capture_summary(self, stage, summary):
        self.summary = summary
        self.report.event("summary", stage=stage, boundary=summary,
                          text=api(self.page, "GET", self.base + "/summary")["text"] if summary else None)

    def compact(self):
        page = self.page
        self.report.stage = "manual"
        page.locator("#ctx-meter").click()
        with page.expect_response(lambda r: r.url.endswith(self.base + "/compact"), timeout=900_000) as request:
            page.locator("#chat-context-compact").click()
        response = request.value
        assert response.ok, f"manual compression: HTTP {response.status}"
        page.locator("#chat-context-dialog .dialog-close").click()
        state = api(page, "GET", self.base)
        assert state["summary"] and response.json()["summary_upto"] == state["summary"]["upto"]
        self.capture_summary("manual", state["summary"])
        expect(page.locator("#messages .msg-summary").locator("xpath=preceding-sibling::*[1]")).to_have_attribute(
            "data-id", state["summary"]["upto"], timeout=3500)


def exercise(page, report, case, model, password, window):
    errors = []

    def browser_error(exc):
        errors.append(str(exc))
        report.event("browser_error", message=str(exc))

    page.on("pageerror", browser_error)
    page.locator("#login").fill("owner")
    page.locator("#password").fill(password)
    page.locator("#submit").click()
    page.wait_for_url(lambda url: "/login" not in url)
    expect(page.locator("#chats-toggle")).to_be_attached()
    project = api(page, "POST", "/api/chat-projects", {
        "name": f"Приёмка {case.name}", "context": f"Код этого проекта {case.tag}. "
        "В манифесте всегда указывай его в поле project.", "memory_on": False})
    chat = api(page, "POST", "/api/chats", {
        "model": model, "project_id": project["id"], "thinking": report.settings["thinking"]})
    assert chat["model"] == model and chat["project_id"] == project["id"] and chat["proxied"]
    api(page, "PUT", f"/api/connections/{chat['connection_id']}/profile",
        {"model_params": {model: {"context_window": window, "temperature": 0,
                                  "max_tokens": report.settings["max_tokens"]}}})
    report.event("project", id=project["id"], chat=chat["id"], project_context=project["context"],
                 source_csv=case.attachment, expected_manifest=case.metadata, expected_rows=case.rows)
    page.goto(page.url.split("#")[0] + "#/chat/" + chat["id"])
    expect(page.locator("#model-chip")).to_contain_text(model)
    dialog = Dialog(page, report, chat["id"])
    page.locator("#attach").set_input_files({
        "name": "source.csv", "mimeType": "text/csv", "buffer": case.attachment.encode()})
    lead = f"Номер дела {case.ticket}. Сохрани этот номер до сдачи. "
    for i, (topic, words, answer) in enumerate(case.questions, 1):
        _, reply = dialog.turn(f"question-{i}", lead + topic + " Пока задай один вопрос обычным сообщением.",
                               clarification=answer)
        if i == 1:
            first = api(page, "GET", dialog.base)["messages"][0]
            report.check("source-upload", [a["name"] for a in first["attachments"]] == ["source.csv"])
            request = "\n".join(m["content"] for m in report.last_messages if isinstance(m.get("content"), str))
            report.check("project-in-model-request",
                         any(m["role"] == "system" and case.tag in m["content"] for m in report.last_messages))
            report.check("source-in-model-request", case.attachment.strip() in request)
        report.check(f"question-{i}", "?" in reply and any(w in reply.casefold() for w in words))
        lead = answer + " "
    dialog.turn("decision", lead + " Выпиши предварительный расчёт по всем строкам из вложения.")
    for i, (prompt, hold) in enumerate(zip(case.prompts, case.holds, strict=True), 1):
        msg, reply = dialog.turn(f"journal-{i}", prompt)
        found = set(re.findall(r"R\d+-\d{6}-\d{2}", reply))
        report.check(f"read-hold-{i}", found == {hold}, {"expected": hold, "found": sorted(found)})
        bubble = page.locator(f'#messages .msg.assistant[data-id="{msg["id"]}"] .md').first
        if hold in msg["content"]:
            expect(bubble).to_contain_text(hold)
    dialog.turn("amendment", case.decision + " Подтверди поправку и пересчитай таблицу.")
    if case.name == "rooms":
        dialog.compact()
    report.check("manual-summary" if case.name == "rooms" else "automatic-summary", bool(dialog.summary))
    page.reload()
    if dialog.summary:
        mark = page.locator("#messages .msg-summary")
        expect(mark).to_be_visible()
        report.check("summary-position", mark.evaluate("e => e.previousElementSibling.dataset.id") == dialog.summary["upto"])
        mark.locator(".msg-summary-show").click()
        expect(page.locator("#chat-summary-dialog .summary-text")).to_have_text(api(page, "GET", dialog.base + "/summary")["text"])
        page.locator("#chat-summary-dialog .dialog-close").click()
    expect(page.locator("#messages .msg.user")).to_have_count(dialog.count)
    report.check("history-after-reload", case.ticket in page.locator("#messages .msg.user").first.inner_text())
    msg, _ = dialog.turn("delivery", case.deliver)
    history = json.dumps(report.last_messages, ensure_ascii=False)
    report.check("ticket-in-final-request", case.ticket in history)
    missing = [code for code in case.holds if code not in history]
    report.check("holds-in-final-request", not missing, missing)
    report.event("file-creation", model_blocks=[name for name, _, _ in collect(msg["content"])],
                 saved=[a["name"] for a in msg["attachments"]])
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
    for name in ("manifest.json", "result.csv", "handover.md"):
        report.check("project/" + name, name in names)
        link = bubble.locator(f'.msg-file-download[download="{name}"]')
        report.check("download/" + name, link.count() == 1)
        if link.count() == 1:
            with page.expect_download() as downloading:
                link.click()
            path = report.path / name
            downloading.value.save_as(path)
            failures = check_file(case, name, path.read_bytes())
            report.check("content/" + name, not failures, failures)
    page.set_viewport_size({"width": 360, "height": 780})
    expect(page.locator("#chat-input")).to_be_visible()
    report.check("mobile-width", page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
    page.screenshot(path=report.path / "mobile.png")
    report.check("completed-streams", len(report.ended_streams) == dialog.count)
    report.check("browser-errors", not errors, errors)
