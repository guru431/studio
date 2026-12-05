"""Replay the same browser workload against a reference gateway or an installed local model."""
import json
import os
import secrets
import uuid
from contextlib import suppress
from pathlib import Path

import pytest

from browser import CHROMIUM_ARGS, find_browser, run_playwright
from live_app import start_live_app
from project_chat_cases import BATCHES, CASES, VERSION, build, check_file


def reference_gateway(gateway, case, report):
    async def reply(request):
        await report.upstream_request(request)
        body = json.loads(request.content)
        if not body.get("stream"):
            return await gateway.builtin(request)
        messages = body["messages"]
        current = messages[-1]["content"]
        if current.startswith("Summary so far:"):
            facts = [case.ticket, case.attachment.strip(), *case.holds]
            text = "Сводка.\n" + "\n".join(fact for fact in facts if fact in current)
        elif case.deliver in current:
            history = "\n".join(m["content"] for m in messages if isinstance(m.get("content"), str))
            assert case.tag in messages[0]["content"] and "<conversation-summary>" in history
            assert all(fact in history for fact in [case.ticket, case.attachment.strip(), *case.holds, case.decision])
            table = "\n".join(",".join(map(str, row)) for row in [case.fields, *case.rows])
            text = (f"```csv result.csv\n{table}\n```\n```json manifest.json\n{json.dumps(case.metadata)}\n```\n"
                    f"```markdown handover.md\n{case.ticket}. {case.decision} Итого {case.total}.\n```")
        elif case.name == "stock" and case.questions[0][0] in current:
            question = {"question": "Включать ли черновики?", "allow_text": True}
            gateway.chat_script.append({"tool_calls": [("ask_user", json.dumps(question, ensure_ascii=False))]})
            return await gateway.builtin(request)
        else:
            text = "Принято."
            for topic, words, _ in case.questions:
                if topic in current:
                    text = f"Уточните условие ({words[0]})?"
            for hold in case.holds:
                if hold + ";HOLD;" in current:
                    text = hold
        gateway.chat_script.append([text])
        return await gateway.builtin(request)
    gateway.on["/v1/chat/completions"] = reply


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("mode", [
    pytest.param("reference", marks=[pytest.mark.integration, pytest.mark.timeout(180)]),
    pytest.param("model", marks=[pytest.mark.manual, pytest.mark.timeout(18_000)]),
])
def test_project_chat_workload(tmp_path, monkeypatch, name, mode):
    from project_chat_run import Report, exercise
    import chat
    import connections
    import release
    import playwright.sync_api as pw

    seed = int(os.environ.get("STUDIO_EVAL_SEED", "41"))
    window = int(os.environ.get("STUDIO_EVAL_WINDOW", "12288"))
    max_tokens = int(os.environ.get("STUDIO_EVAL_MAX_OUTPUT", "2048"))
    batches = int(os.environ.get("STUDIO_EVAL_BATCHES", str(BATCHES)))
    thinking = os.environ.get("STUDIO_EVAL_THINKING", "1")
    assert thinking in ("0", "1"), "STUDIO_EVAL_THINKING must be 0 or 1"
    assert batches > 0 and max_tokens > 0
    case = build(name, seed, batches)
    assert 8192 <= window <= 4_000_000
    model, conn = "local-gemma-abl", None
    if mode == "model":
        model = os.environ.get("STUDIO_EVAL_MODEL")
        url, token = os.environ.get("STUDIO_EVAL_GATEWAY"), os.environ.get("STUDIO_EVAL_TOKEN")
        if not (model and url and token):
            pytest.skip("set STUDIO_EVAL_MODEL, STUDIO_EVAL_GATEWAY and STUDIO_EVAL_TOKEN")
        conn = connections.ConnIn(name="Приёмка", kind=os.environ.get("STUDIO_EVAL_KIND", "srvllm"),
                                  base_url=url, token=token, local_models=True, sections=["chat"])
    executable = find_browser()
    if not executable:
        pytest.skip("Chromium, Edge or Chrome required")
    root = Path(__file__).resolve().parents[1]
    directory = root / ".tmp" / "project-chat-eval" / f"{mode}-{name}-{uuid.uuid4().hex[:10]}"
    report = Report(directory, mode=mode, case=name, model=model, studio=release.VERSION,
                    version=VERSION, seed=seed, window=window, batches=batches, temperature=0,
                    thinking=thinking == "1", max_tokens=max_tokens)
    print(f"Project chat evidence: {directory}", flush=True)
    password = secrets.token_urlsafe(24)
    completed = False
    try:
        monkeypatch.setattr(chat, "_sse", report.observe_sse(chat._sse))
        monkeypatch.setattr(chat.StreamTask, "_round", report.observe_round(chat.StreamTask._round))
        live = start_live_app(tmp_path, chat_connection=conn, chat_model=model, password=password,
                              http_hooks={"request": [report.upstream_request], "response": [report.upstream_response]})
        try:
            if mode == "reference":
                reference_gateway(live.gw, case, report)
            with run_playwright(pw) as driver, driver.chromium.launch(
                    executable_path=executable, args=CHROMIUM_ARGS) as browser, browser.new_context() as context:
                report.settings["chromium"] = browser.version
                report.event("browser", version=browser.version)
                page = context.new_page()
                page.goto(live.url)
                try:
                    exercise(page, report, case, model, password, window)
                except Exception as exc:
                    if "/login" not in page.url:
                        report.event("failure", message=str(exc))
                        with suppress(pw.Error):
                            page.screenshot(path=directory / "failure.png", timeout=5000)
                    raise
        finally:
            live.stop()
        completed = True
    finally:
        report.finish(completed)
    assert all(report.checks.values()), f"{[k for k, ok in report.checks.items() if not ok]} — {directory}"


def test_oracle_rejects_stale_decisions_and_lost_context():
    case = build("stock")
    wrong = dict(case.metadata, holds=case.holds[1:], total=case.total + 1)
    assert check_file(case, "manifest.json", json.dumps(wrong).encode()) == ["holds", "total"]
    assert check_file(case, "result.csv", b"site,qty\nW,0\n") == ["rows"]
    assert check_file(case, "manifest.json", b"{}{}") == ["JSONDecodeError"]
