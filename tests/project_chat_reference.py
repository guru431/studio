"""Deterministic answers over each real Studio transport. MCP uses a queued job and a second RPC for the result."""

import asyncio
import json
import re
from html import escape

import httpx

from project_chat_challenges import Challenge


def current_request(messages):
    current = messages[-1]["content"] or ""
    if isinstance(current, list):
        current = "".join(p.get("text", "") for p in current if p.get("type") == "text")
    if current.startswith("<conversation-summary>\n"):
        _, end, request = current.partition("\n</conversation-summary>\n\n")
        if end:
            return request
    return current


def answer(case, messages, transport):
    current = current_request(messages)
    if "Проверка изоляции." in current:
        return " ".join(
            (
                re.search(r"CASE-[A-Z0-9-]+", current).group(),
                re.search(r"Код этого проекта ([A-Z0-9-]+)", messages[0]["content"]).group(1),
            )
        )
    if "Проверка восстановления." in current:
        return re.search(r"BACK-[0-9]+", current).group()
    if "После остановки ответь" in current:
        return "READY-408"
    if "Какой код был в предыдущем ходе" in current:
        return re.search(r"BACK-[0-9]+", str(messages[:-1])).group()
    if "Дай только три архивных кода" in current:
        return " ".join(dict.fromkeys(re.findall(r"ARC-\d{6}", str(messages))))
    if "После выдачи файлов" in current:
        assert case.ticket in str(messages[:-1])
        return case.ticket
    if "Верни номер дела из первого хода" in current:
        history = str(messages)
        assert case.ticket in history and case.tag in messages[0]["content"]
        return f"{case.ticket} {case.tag}"
    extended = isinstance(case, Challenge)
    codes = case.codes if extended else case.holds
    sources = list(case.sources.values()) if extended else [case.attachment]
    if current.startswith("Summary so far:"):
        facts = [
            case.ticket,
            *(s.strip() for s in sources),
            *codes,
            case.correction if extended else case.decision,
        ]
        facts.extend(dict.fromkeys(re.findall(r"ARC-\d{6}", current)))
        return "Сводка.\n" + "\n".join(fact for fact in facts if fact in current)
    if case.deliver in current:
        history = "\n".join(m["content"] for m in messages if isinstance(m.get("content"), str))
        assert case.tag in messages[0]["content"] and case.ticket in history
        assert all(s.strip() in history for s in sources) and all(code in history for code in codes)
        if transport == "api":
            assert "<conversation-summary>" in history
        if extended:
            assert case.correction in history and case.branch_code not in history
            table = [case.columns, *case.rows]
            tsv = "\n".join("\t".join(row) for row in table)
            audit = "\n".join(json.dumps(row) for row in case.audit)
            html = f"<html><head><title>{case.ticket}</title></head><body><table>"
            html += "".join("<tr>" + "".join(f"<td>{escape(v)}</td>" for v in row) + "</tr>" for row in table)
            return (
                f"```tsv plan.tsv\n{tsv}\n```\n```jsonl audit.jsonl\n{audit}\n```\n"
                f"```html brief.html\n{html}</table></body></html>\n```"
            )
        assert case.decision in history
        correction = "reserve_site=S" if case.name == "stock" else "tuesday_closed=A"
        table = "\n".join(",".join(map(str, row)) for row in [case.fields, *case.rows])
        return (
            f"```csv result.csv\n{table}\n```\n```json manifest.json\n{json.dumps(case.metadata)}\n```\n"
            f"```markdown handover.md\n{case.ticket}. {case.decision} Итого {case.total}.\n"
            f"ticket={case.ticket}\ntotal={case.total}\n{correction}\n```"
        )
    if extended:
        if case.branch_code in current:
            return case.branch_code
        for topic, _ in case.questions:
            if f"Задай один вопрос про {topic}" in current:
                return f"Как учитывать {topic}?"
    else:
        for topic, words, _ in case.questions:
            if topic in current:
                return f"Уточните условие ({words[0]})?"
    return next((code for code in codes if code + ";" in current), "Принято.")


def install(gateway, case, transport, report):
    seen = 0
    pair = asyncio.Event()

    def document_call(messages):
        current = current_request(messages)
        if (
            messages[-1]["role"] != "user"
            or "create_document" not in current
            or "документ" not in current.lower()
            and "поправка" not in current.lower()
        ):
            return None
        revised = "REV-B2" in current
        marker, amount = ("REV-B2", 23) if revised else ("REV-A1", 17)
        history = str(messages)
        assert case.ticket in history and case.tag in messages[0]["content"]
        return {
            "filename": "packet",
            "formats": ["docx", "pdf"] if revised and "и PDF" in current else ["docx"],
            "markdown": f"# {case.ticket} {case.tag} {marker}\n\n| Item | Units |\n|---|---|\n| Atlas | {amount} |",
        }

    async def synchronize(messages):
        nonlocal seen
        text = current_request(messages)
        if "Проверка изоляции." in text:
            seen += 1
            if seen == 2:
                pair.set()
            await asyncio.wait_for(pair.wait(), 20)
        if "Проверка восстановления." in text:
            async with asyncio.timeout(20):
                while not report.reconnect_ready.is_set():
                    await asyncio.sleep(0.02)

    if transport == "api":
        extra_question = False

        async def completion(request):
            nonlocal extra_question
            body = json.loads(request.content)
            if body.get("stream"):
                current = current_request(body["messages"])
                if "Проверка остановки." in current and "После остановки ответь" not in current:
                    await asyncio.Event().wait()
                await synchronize(body["messages"])
                document = document_call(body["messages"])
                if document:
                    step = {"tool_calls": [("create_document", json.dumps(document))]}
                elif (
                    case.name == "stock"
                    and not current.startswith("Summary so far:")
                    and case.questions[0][0] in current
                ):
                    question = {"question": "Включать ли черновики?", "allow_text": True}
                    step = {"tool_calls": [("ask_user", json.dumps(question, ensure_ascii=False))]}
                elif (
                    case.name == "stock"
                    and report.stage == "question-1"
                    and body["messages"][-1]["role"] == "tool"
                ):
                    if not extra_question:
                        extra_question = True
                        step = {
                            "tool_calls": [
                                (
                                    "ask_user",
                                    json.dumps(
                                        {"question": "Как учитывать возвраты?", "allow_text": True},
                                        ensure_ascii=False,
                                    ),
                                )
                            ]
                        }
                    else:
                        assert "return" in current
                        step = ["Принято."]
                else:
                    step = [answer(case, body["messages"], transport)]
                gateway.chat_script.append(step)
            return await gateway.builtin(request)

        gateway.on["/v1/chat/completions"] = completion
        return

    from test_mcp_sections import service

    # Cover both file-capable and text-only catalogs.
    service(
        gateway,
        catalogs=True,
        chat_attachments=case.name != "translations",
        catalog_results={
            "models_list": {"data": [{"id": "chat-b", "mode": "chat", "context_length": 12288}]}
        },
        chat_sampling={
            "tools": {"type": "array"},
            "tool_choice": {"type": "string"},
            "temperature": {"type": "number"},
            "max_tokens": {"type": "integer", "maximum": 2048},
            "thinking": {"type": "boolean"},
        },
    )
    catalog = gateway.on["/mcp"]
    answers = {}
    pending_stop = set()
    seq = 0

    async def rpc(request):
        nonlocal seq
        body = json.loads(request.content)
        params = body.get("params", {})
        name = params.get("name")
        if name == "llm_ask":
            actual = params["arguments"]
            assert actual["model"] == "chat-b"
            await synchronize(actual["messages"])
            seq += 1
            job = f"job_{seq:032x}"
            active_text = current_request(actual["messages"])
            if "Проверка остановки." in active_text and "После остановки ответь" not in active_text:
                pending_stop.add(job)
            document = document_call(actual["messages"])
            if document:
                assert any(t["function"]["name"] == "create_document" for t in actual["tools"])
                answers[job] = {
                    "message": {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call-document",
                                "type": "function",
                                "function": {"name": "create_document", "arguments": json.dumps(document)},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            else:
                answers[job] = {
                    "message": {"content": answer(case, actual["messages"], transport)},
                    "finish_reason": "stop",
                }
            data = {"id": job}
        elif name == "job_status":
            assert params["arguments"]["job_id"] in answers
            data = {"status": "running" if params["arguments"]["job_id"] in pending_stop else "completed"}
        elif name == "job_cancel":
            job = params["arguments"]["job_id"]
            pending_stop.remove(job)
            del answers[job]
            data = {"status": "cancelled"}
        elif name == "job_result":
            data = {"result": {"choices": [answers.pop(params["arguments"]["job_id"])]}}
        else:
            response = await catalog(request)
            if report.settings["case"] == "stop" and body["method"] == "tools/list":
                value = response.json()
                value["result"]["tools"].append(
                    {"name": "job_cancel", "inputSchema": {"type": "object", "properties": {}}}
                )
                return httpx.Response(200, json=value)
            return response
        return httpx.Response(
            200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"structuredContent": data}}
        )

    gateway.on["/mcp"] = rpc
