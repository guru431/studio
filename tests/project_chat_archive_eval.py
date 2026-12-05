"""Replay a synthetic saved archive through a real project window and model."""

import hashlib
import random
import re
import time
from contextlib import closing

from playwright.sync_api import expect

import db
from project_chat_run import api, history_text, open_project


def exercise_archive(page, report, case, model, password, window, mcp_id, live):
    _, dialog, _, errors = open_project(page, report, case, model, password, window, mcp_id)
    limit = report.settings["observed_window"]
    if not limit:
        report.event("coverage_gap", feature="native-history", reason="model window unknown")
        return
    rng = random.Random(f"project-archive/{report.settings['seed']}")
    codes = [f"ARC-{n}" for n in rng.sample(range(100000, 1000000), 3)]
    turns = max(52, (limit * 4 + 99999) // 100000)
    rows_per_turn = max(1, (limit * 4 // turns) // 64)
    positions = (0, turns // 2, turns - 1)
    digest = hashlib.sha256()
    # Only the fresh isolated DB. The source turns are fixtures; summary and recall are real model calls.
    with closing(db.connect(live.db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id=?", (dialog.id,)).fetchone()[0] == 0
        stamp = conn.execute("SELECT created FROM chats WHERE id=?", (dialog.id,)).fetchone()[0]
        for i in range(turns):
            records = [
                f"entry {i:04}/{j:04} state=closed checksum={rng.getrandbits(96):024x}"
                for j in range(rows_per_turn)
            ]
            if i in positions:
                records.insert(
                    len(records) // 2, f"Для сдачи сохранить точный код {codes[positions.index(i)]}."
                )
            text = "\n".join(records)
            digest.update(text.encode())
            for role, content in (("user", text), ("assistant", "Пакет принят.")):
                conn.execute(
                    "INSERT INTO messages(id,chat_id,role,content,status,via,created,model)"
                    " VALUES(?,?,?,?,'done','server',?,?)",
                    (f"{i * 2 + (role == 'assistant'):032x}", dialog.id, role, content, stamp, model),
                )
        conn.commit()
    report.settings.update(
        archive_pairs=turns, archive_rows_per_turn=rows_per_turn, archive_digest=digest.hexdigest()
    )
    report.event(
        "synthetic-history",
        turns=turns,
        rows_per_turn=rows_per_turn,
        source_digest=digest.hexdigest(),
        expected=codes,
        declared_window=limit,
    )
    before_reload = time.monotonic()
    page.reload()
    expect(page.locator("#messages .msg.user")).to_have_count(turns, timeout=60000)
    report.event(
        "history-render", messages=turns * 2, seconds_from_reload=round(time.monotonic() - before_reload, 3)
    )
    dialog.count = turns
    _, reply = dialog.turn("archive-recall", "Дай только три архивных кода для сдачи в порядке поступления.")
    report.check("archive-compacted", bool(dialog.summary))
    report.check("archive-answer", re.findall(r"ARC-\d{6}", reply) == codes)
    sent = history_text(report.by_chat.get(dialog.id, []))
    report.check("archive-codes-at-model", all(code in sent for code in codes))
    page.reload()
    expect(page.locator("#messages .msg.user")).to_have_count(turns + 1, timeout=60000)
    if dialog.summary:
        mark = page.locator("#messages .msg-summary")
        expect(mark).to_be_visible(timeout=60000)
        report.check(
            "archive-marker",
            mark.evaluate("e=>e.previousElementSibling.dataset.id") == dialog.summary["upto"],
        )
    stored = api(page, "GET", dialog.base)
    report.check(
        "archive-history-intact",
        len(stored["messages"]) == turns * 2 + 2
        and all(codes[n] in stored["messages"][2 * i]["content"] for n, i in enumerate(positions)),
    )
    report.check("actual-transport", report.transports == {report.settings["transport"]})
    report.check("browser-errors", not errors, errors)
