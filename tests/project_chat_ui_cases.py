"""Browser interactions that have no equivalent in a direct model API."""

import re
import time
from playwright.sync_api import expect

from project_chat_cases import only_code
from project_chat_run import Dialog, api, history_text, open_project


def exercise_stop(page, report, case, model, password, window, mcp_id):
    _, dialog, _, errors = open_project(page, report, case, model, password, window, mcp_id)
    offered = False
    if mcp_id:
        root = "/api/admin/shared/mcp" if report.settings["shared"] else "/api/mcp"
        offered = "job_cancel" in api(page, "POST", f"{root}/{mcp_id}/check", {})["tools"]
    text = (
        "Проверка остановки. Подготовь подробный нумерованный план из 100 пунктов для синтетической выставки."
    )
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith(dialog.base + "/turns")
    ):
        dialog.send("stop", text)
    wait_until = time.monotonic() + 30
    while mcp_id and dialog.id not in report.polled_jobs and time.monotonic() < wait_until:
        current = api(page, "GET", dialog.base)["messages"]
        if current and current[-1]["status"] != "streaming":
            break
        page.wait_for_timeout(100)
    messages = api(page, "GET", dialog.base)["messages"]
    if not messages or messages[-1]["status"] != "streaming":
        report.event("coverage_gap", feature="user-stop", reason="response ended before a stop was possible")
        return
    job = report.polled_jobs.get(dialog.id)
    with page.expect_response(lambda r: r.url.split("?")[0].endswith(dialog.base + "/stop"), timeout=30000):
        page.locator("#stop").click()
    page.reload()
    saved = api(page, "GET", dialog.base)["messages"]
    report.check(
        "stopped-only-this-answer",
        len(saved) == 2 and saved[-1]["id"] == messages[-1]["id"] and saved[-1]["status"] == "stopped",
    )
    if job and offered:
        report.check("cancel-accepted-job-id", report.cancel_requests.get(dialog.id) == [job])
    else:
        report.check("no-unowned-cancel", not report.cancel_requests.get(dialog.id))
    msg, reply = dialog.turn("after-stop", "После остановки ответь только READY-408.")
    report.check("new-turn-after-stop", "READY-408" in reply)
    report.check("after-stop-only-code", only_code(msg["content"], "READY-408"))
    report.check("actual-transport", report.transports == {report.settings["transport"]})
    report.check("browser-errors", not errors, errors)


def exercise_dialog(page, report, case, model, password, window, mcp_id):
    _, dialog, _, errors = open_project(page, report, case, model, password, window, mcp_id)
    dialog.turn("first", f"Номер текущего дела {case.ticket}. Подтверди, что записал его.")
    page.reload()
    expect(page.locator("#messages .msg.user")).to_have_count(1)
    _, text = dialog.turn(
        "recall", "Верни номер дела из первого хода и код из инструкций проекта. Только эти два значения."
    )
    history = history_text(report.last_messages)
    report.check("input-history", case.tag in history and case.ticket in history)
    report.check("answer-history", case.ticket in text and case.tag in text)
    report.check("actual-transport", report.transports == {report.settings["transport"]})
    report.check("completed-streams", len(report.ended_streams) == 2)
    report.check("browser-errors", not errors, errors)


def exercise_reconnect(page, report, case, model, password, window, mcp_id):
    _, dialog, _, errors = open_project(page, report, case, model, password, window, mcp_id)
    prompt = "Проверка восстановления. Верни код BACK-88304 отдельной строкой."
    try:
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith(dialog.base + "/turns")
        ):
            dialog.send("disconnect", prompt)
        before = api(page, "GET", dialog.base)["messages"]
        report.check("interrupted-while-generating", len(before) == 2 and before[-1]["status"] == "streaming")
        page.reload()
    finally:
        report.reconnect_ready.set()
    _, reply = dialog.wait_answer("disconnect", prompt)
    after = api(page, "GET", dialog.base)["messages"]
    report.check(
        "no-duplicate-turn", len(after) == 2 and [m["id"] for m in before] == [m["id"] for m in after]
    )
    report.check("recovered-answer", "BACK-88304" in reply)
    _, next_reply = dialog.turn("after-reload", "Какой код был в предыдущем ходе? Верни его ещё раз.")
    report.check("followup-after-reload", "BACK-88304" in next_reply)
    report.check("actual-transport", report.transports == {report.settings["transport"]})
    report.check("browser-errors", not errors, errors)


def exercise_isolation(page, report, case, model, password, window, mcp_id):
    _, first, _, errors = open_project(page, report, case, model, password, window, mcp_id)
    other_tag = "TEAM-OTHER-69231"
    second_project = api(
        page,
        "POST",
        "/api/chat-projects",
        {"name": "Другой проект", "context": f"Код этого проекта {other_tag}.", "memory_on": False},
    )
    options = {"project_id": second_project["id"], "model": model, "thinking": report.settings["thinking"]}
    if mcp_id:
        options["mcp_model_sid"] = mcp_id
    second_chat = api(page, "POST", "/api/chats", options)
    with page.context.new_page() as tab:
        tab.on("pageerror", lambda e: errors.append(str(e)))
        tab.goto(page.url.split("#")[0] + "#/chat/" + second_chat["id"])
        expect(tab.locator("#model-chip")).to_contain_text(model)
        second = Dialog(tab, report, second_chat["id"])
        dialogs = [first, second]
        tags = [case.tag, other_tag]
        tickets = ["CASE-LEFT-194", "CASE-RIGHT-603"]
        prompts = [
            f"Проверка изоляции. Дело {t}. Верни номер дела и код из инструкций этого проекта."
            for t in tickets
        ]
        for i, d in enumerate(dialogs):
            d.send(f"tab-{i}", prompts[i])
        for i, d in enumerate(dialogs):
            _, reply = d.wait_answer(f"tab-{i}", prompts[i])
            sent = history_text(report.by_chat[d.id])
            report.check(
                f"tab-{i}-request",
                tags[i] in sent
                and tickets[i] in sent
                and tags[1 - i] not in sent
                and tickets[1 - i] not in sent,
            )
            report.check(
                f"tab-{i}-answer", tags[i] in reply and tickets[i] in reply and tags[1 - i] not in reply
            )
            stored = api(d.page, "GET", d.base)["messages"]
            report.check(f"tab-{i}-saved", len(stored) == 2 and stored[0]["content"] == prompts[i])
    report.check("actual-transport", report.transports == {report.settings["transport"]})
    report.check("browser-errors", not errors, errors)


def exercise_office(page, report, case, model, password, window, mcp_id):
    import io
    import zipfile
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    _, dialog, _, errors = open_project(page, report, case, model, password, window, mcp_id)
    if mcp_id and not api(page, "GET", dialog.base)["chat"]["mcp_ok"]:
        report.event("coverage_gap", feature="office-tool", reason="model schema does not accept tools")
        dialog.turn("text-only", "Подтверди получение задания обычным текстом.")
        report.check("actual-transport", report.transports == {"mcp"})
        return
    renderer = page.evaluate(
        """async path => {
        const {api} = await import('/static/js/api.js');
        try {
            const response = await api('POST', path + '/export', {
                format:'pdf', selection:'<p>Studio PDF renderer check</p>'
            });
            const data = new Uint8Array(await response.arrayBuffer());
            return {ok:new TextDecoder().decode(data.slice(0,5)) === '%PDF-', bytes:data.length};
        } catch (e) { return {ok:false,status:e.status,code:e.code}; }
    }""",
        dialog.base,
    )
    report.event("pdf-renderer", **renderer)
    if not renderer["ok"]:
        report.event("coverage_gap", feature="pdf-renderer", reason=f"independent PDF export: {renderer}")
    draft, _ = dialog.turn(
        "word-draft",
        f"Дело {case.ticket}, документ packet. Сделай Word DOCX инструментом "
        "create_document. В заголовке номер дела, код проекта из инструкций и REV-A1. "
        "В документе таблица с колонками Item и Units и одной строкой Atlas, 17.",
    )
    formats = "Word DOCX и PDF" if renderer["ok"] else "только Word DOCX"
    revised, _ = dialog.turn(
        "office-revision",
        f"Поправка для того же дела. Сделай {formats} инструментом "
        "create_document. Имя packet. Замени REV-A1 на REV-B2 и 17 на 23. "
        "Сохрани номер дела, код проекта, заголовок и структуру таблицы.",
    )
    page.reload()
    expect(page.locator("#messages .msg.assistant")).to_have_count(2)
    for msg, target, marker, amount in (
        (draft, "draft.docx", "REV-A1", "17"),
        (revised, "revised.docx", "REV-B2", "23"),
        (revised, "revised.pdf", "REV-B2", "23"),
    ):
        ext = target.rsplit(".", 1)[-1]
        bubble = page.locator(f'#messages .msg.assistant[data-id="{msg["id"]}"]')
        links = bubble.locator(f'.msg-file-download[download$=".{ext}" i]')
        if ext == "pdf" and not renderer["ok"] and not links.count():
            continue
        report.check("download/" + target, links.count() == 1)
        if links.count() != 1:
            continue
        advertised = links.get_attribute("download")
        with page.expect_download() as downloading:
            links.click()
        filename = downloading.value.suggested_filename
        report.check(
            "filename/" + target,
            bool(advertised and re.fullmatch(r"packet(?: \([0-9]+\))?\." + ext, advertised)),
            advertised,
        )
        # WebKitGTK substitutes underscores for spaces in a native download's suggested filename.
        candidates = [advertised]
        if advertised and report.settings["engine"] == "webkit":
            candidates.append(advertised.replace(" ", "_"))
        report.check(
            "browser-filename/" + target,
            filename in candidates,
            {"download_attribute": advertised, "suggested_filename": filename},
        )
        output = report.path / target
        downloading.value.save_as(output)
        try:
            data = io.BytesIO(output.read_bytes())
            if ext == "docx":
                doc = Document(data)
                text = "\n".join(p.text for p in doc.paragraphs)
                rows = [[c.text.strip() for c in row.cells] for t in doc.tables for row in t.rows]
                report.check("table/" + target, rows == [["Item", "Units"], ["Atlas", amount]], rows)
            else:
                pages = PdfReader(data).pages
                text = " ".join(p.extract_text() or "" for p in pages)
                report.check(
                    "table/" + target,
                    bool(pages) and all(t in text for t in ("Item", "Units", "Atlas", amount)),
                )
            report.check(
                "content/" + target,
                all(v in text for v in (case.ticket, case.tag, marker))
                and ("REV-B2" if marker == "REV-A1" else "REV-A1") not in text,
            )
        except (ValueError, OSError, KeyError, zipfile.BadZipFile, PackageNotFoundError, PdfReadError) as exc:
            report.check("content/" + target, False, type(exc).__name__)
    report.check("actual-transport", report.transports == {report.settings["transport"]})
    report.check("browser-errors", not errors, errors)
