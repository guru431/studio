"""Замер вычислений сервера на синтетических данных. Рабочая БД и сеть не нужны."""
import argparse
from contextlib import closing
from csv import field_size_limit
import json
from io import BytesIO
import math
from pathlib import Path
import random
import statistics
import sys
import tempfile
from time import perf_counter
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import db
import documents
import exports
import knowledge
import knowledge_records
import ocr_quality
import table_analysis
from studio_native import core


def measure(name, repeat, operation):
    expected = operation()  # прогрев
    samples = []
    for _ in range(repeat):
        start = perf_counter()
        actual = operation()
        samples.append((perf_counter() - start) * 1000)
        if actual != expected:
            raise AssertionError(name)
    print(f"{name:28} {statistics.median(samples):9.3f}", flush=True)


def vectors(conn, repeat, rng):
    def vector():
        return [rng.uniform(-1, 1) for _ in range(1024)]

    batch = [vector() for _ in range(64)]
    measure("pack 64 x 1024", repeat, lambda: [core.pack(v, math.hypot(*v)) for v in batch])
    # Столбцы и индекс как в kb_chunks. В синтетической базе нет внешних ключей и триггеров FTS.
    conn.executescript("CREATE TABLE kb_chunks(id INTEGER PRIMARY KEY,doc_id TEXT NOT NULL,n INTEGER NOT NULL,"
                       "text TEXT NOT NULL,vector BLOB); CREATE INDEX kb_chunks_doc ON kb_chunks(doc_id,n);")
    conn.execute("BEGIN")
    conn.executemany("INSERT INTO kb_chunks(doc_id,n,text,vector) VALUES(?,?,?,?)",
                     ((f"{i // 100:032x}", i % 100 + 1, "текст документа " * 93, knowledge._pack(vector()))
                      for i in range(10000)))
    conn.execute("COMMIT")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    query = knowledge._pack(vector())
    reader = db.reader(conn)
    sql = "SELECT id,vector FROM kb_chunks WHERE vector IS NOT NULL AND doc_id IN (SELECT value FROM json_each(?))"

    def nearest():
        with reader() as c:
            return core.nearest(query, c.execute(sql, args), knowledge.CANDIDATES)

    for count in (100, 1000, 10000):
        args = (json.dumps([f"{i:032x}" for i in range(count // 100)]),)
        measure(f"SQLite + top 30 / {count}", repeat, nearest)


def content(repeat, text):
    from PIL import Image, ImageDraw

    sample = text[:100000]
    utf16 = sample.encode("utf-16-le")
    measure("UTF-16 100k", repeat, lambda: core.plain_text(utf16, documents.UTF16_ZEROS))
    measure("minutes 100k", repeat, lambda: core.minutes_outline(sample, "meeting"))
    mask = Image.new("L", (640, 480))
    draw = ImageDraw.Draw(mask)
    for y in range(20, 460, 16):
        for x in range(20, 620, 12):
            draw.rectangle((x, y, x + 5, y + 8), 255)
    pixels = mask.rotate(-3).tobytes()
    measure("deskew 640 x 480", repeat, lambda: core.deskew_angle(pixels, 640, 480))
    measure("glyphs 640 x 480", repeat, lambda: core.scan_glyphs(pixels, 640, 480))
    entries = [{"download_name": f"файл-{i % 50}.txt"} for i in range(2000)]
    measure("ZIP names 2000", repeat, lambda: core.media_names(entries))

    def directory():
        writer = core.ZipDirectory(0xFFFFFFFF)
        for row in entries:
            writer.entry(row["download_name"], (0, 33), 333, 3000000)
        return writer.end()

    measure("ZIP64 directory 2000", repeat, directory)
    snapshot = {"title": "Сводка", "messages": [
        {"role": "user", "text": "1. Вопрос\n## Продолжение\n2. Пример"},
        {"role": "assistant", "text": "Ответ", "tools": [{"kind": "page", "url": "https://example.org/1"}]}] * 500}
    measure("Markdown 1000", repeat, lambda: core.chat_markdown(
        core.export_parts(snapshot, "en", exports.ENGLISH, exports.server_word)))

    def compact():
        messages = [{"role": "tool", "content": sample[:2400] + " https://example.org/1"} for _ in range(100)]
        return core.compact_tools(messages, messages, 2.8, 100, 0, 1500, "[…]"), messages

    measure("tool excerpts 100", repeat, compact)


def documents_and_files(repeat):
    original = [f"Строка {n}. Исполнитель отдела, позиция {n % 100}." for n in range(2000)]
    previous = "\n".join(original)
    current = "\n".join(line.replace("отдела", "группы") if n % 15 == 0 else line
                        for n, line in enumerate(original))
    measure("Word revisions 2000", repeat, lambda: core.revision_plan(previous, current))
    nodes = ["Абзац ", "{{Им", "я}}", " "] * 150
    edits = [(14*n + 6, 14*n + 13, f"Автор {n}") for n in range(150)]
    measure("Word fields 150", repeat, lambda: core.run_edits(nodes, edits))
    parts = [{"n": n, "source": line} for n, line in enumerate(original)]
    measure("translation batches 2000", repeat, lambda: core.translation_batches(parts, 3000))
    table = [[line, "текст | ячейки", " 1   234,56 "] for line in original]
    measure("HTML table 2000 x 3", repeat, lambda: core.web_table(table))
    entries = {f"dir/f{n}.txt": ["file", "a" * 64, 1024, 0] for n in range(10000)}
    measure("manifest check 10000", repeat, lambda: core.mirror_entries(entries, 150000, 4096, (), {}, {}))
    measure("mirror exclusions 10000", repeat, lambda: core.preview_exclusions(
        entries, ([], ["**/f1*"]), ([], ["dir/f2*", "dir/*.log"]), False))
    images = [{"data": "YWJj" * 524288, "mime": "image/png"}]
    measure("image base64 2 MiB", repeat, lambda: core.turn_images(images, 10485760, 31457280))


def speech_history(conn, repeat):
    conn.executescript("""
        CREATE TABLE speeches(id, user_id, chat_id, chat_created, created, queued, state, deleted, detail);
        CREATE INDEX speeches_user_chat ON speeches(user_id, chat_id, created, id);
        CREATE INDEX speeches_user_chat_created ON speeches(user_id, chat_created, chat_id);
    """)
    conn.executemany("INSERT INTO speeches VALUES (?, 1, ?, ?, ?, NULL, 'done', NULL, '')",
                     ((str(i), str(i // 5), i // 5, i) for i in range(500)))

    def render(row, position):
        return dict(id=row["id"], text=row["id"], voice_name="v", media_id=None, state=row["state"],
                    detail=position, parts=[], finished=None)

    def page():
        queue = core.AudioDispatch("*", "COALESCE(queued, created)")
        return core.speech_chat_page(conn, queue, 1, (None, None, 60), render, {"done"})

    measure("speech chats 60 x 5", repeat, page)
    conn.execute("UPDATE speeches SET state='queued', queued=created WHERE chat_created >= 95")
    measure("speech chats 5 queued", repeat, page)


def shared_workspace(repeat):
    with closing(db.connect(":memory:")) as conn:
        db.migrate(conn)
        conn.executemany("INSERT INTO users(id, login, name, pw_hash, created) VALUES (?, ?, 'Test', 'x', 1)",
                         [(1, "member"), (2, "owner")])
        conn.execute("INSERT INTO agents(id, user_id, name, key_hash, created) VALUES (1, 2, 'Test', 'x', 1)")
        for start, size in ((1, 1), (2, 100)):
            projects = [(f"{n:016x}", n) for n in range(start, size + 1)]
            conn.executemany("INSERT INTO project_members(agent_id, project, user_id, created) VALUES (1, ?, 1, ?)",
                             projects)
            conn.executemany("INSERT INTO code_member_tabs(user_id, agent_id, project, touched) VALUES (1, 1, ?, ?)",
                             projects)
            measure(f"workspace / {size} shared", repeat, lambda: core.workspace_snapshot(conn, 1, 10))


def server_tasks(repeat):
    import upload_parts

    shared_workspace(repeat)

    fields = b"login=%D0%90%D0%91&password=sample%2Bfield&next=chat%2F123"
    measure("login fields 1000", repeat, lambda: [core.login_fields(fields) for _ in range(1000)])
    modules = {f"js/m{n}.js": (f"import './m{(n + 1) % 150}.js';".encode(),) for n in range(150)}
    modules.update({"js/app.js": (b"",), "js/lock-start.js": (b"",)})
    groups = [f"m{n}" for n in range(10)]
    measure("imports 150 x 10", repeat, lambda: core.snapshot_preloads(modules, groups))
    media = [(n % 20, f"{n:032x}", f"u{n % 20}/images/{n:032x}.png", n % 2) for n in range(5000)]
    measure("backup media 5000", repeat, lambda: core.backup_media(media))
    with closing(db.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE sample(id TEXT PRIMARY KEY, user_id INTEGER, created REAL)")
        conn.execute("CREATE INDEX sample_cursor ON sample(user_id, created, id)")
        conn.executemany("INSERT INTO sample VALUES (?, ?, ?)", ((str(i), 1, i // 10) for i in range(5000)))
        measure("archive 10 x 500", repeat, lambda: list(core.ArchivePages(conn, 1, "sample", "", 500)))
        speech_history(conn, repeat)
    output = BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        stream.writeframes(bytes(60 * 48000 * 2))
    wav = output.getvalue()
    measure("PCM 60 s 48 kHz", repeat, lambda: core.wave_clean(wav, False))
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        expected = {f"u1/photos/{n}.png" for n in range(1000)}
        (root / "u1" / "photos").mkdir(parents=True)
        for name in expected:
            (root / name).touch()
        measure("media tree 1000", repeat, lambda: core.backup_inventory(root, expected, True))
        copies = root / "backup"
        copies.mkdir()
        for index in range(1000):
            (copies / f"studio-{index:08d}.db").touch()
        measure("backup listing 1000", repeat,
                lambda: core.snapshot_directory(copies, "studio-????????.db", False))
    binary = bytes(range(256)) * 12288
    content_type = "multipart/form-data; boundary=----Studio_123"
    upload = (b'------Studio_123\r\nContent-Disposition: form-data; name="file"; filename="input.bin"\r\n'
              b'Content-Type: application/octet-stream\r\n\r\n' + binary + b'\r\n------Studio_123--\r\n')

    def uploaded():
        count, fields = core.multipart_form(upload, content_type, "file", ValueError, upload_parts._mime)
        return count, list(fields)

    measure("multipart 3 MiB", repeat, uploaded)
    encoded = core.base64_text(binary)
    measure("Base64 encode 3 MiB", repeat, lambda: core.base64_text(binary))
    measure("Base64 decode 3 MiB", repeat, lambda: core.base64_data(encoded))
    paths = {"items": [{"path": f"src/mod-{i}.rs", "text": "код " * 120, "line": i + 1} for i in range(100)]}
    measure("file search 100", repeat, lambda: core.path_search(paths, "src", 1024))
    models = [{"id": f"model-{i}", "context_length": 8192} for i in range(500)]
    rules = [(("model-*",), ("chat",))]
    measure("model entries 500", repeat, lambda: core.passport_entries(models, 100, ("context_length",), rules, 500))
    numbers = ",".join(str(70000000000 + i) for i in range(1000))
    measure("phone list 1000", repeat, lambda: core.mts_numbers(numbers, False, 1000))
    chunks = [(i, "Документ " * 200) for i in range(1, 1001)]
    measure("document chunks 1000", repeat, lambda: core.join_chunks(chunks, 200))
    payload = {"messages": [{"role": "user", "content": f"Вопрос {i}"} for i in range(5000)]}
    measure("request size 5000", repeat, lambda: core.request_size(payload))
    measure("JSON 5000", repeat, lambda: core.json_encode(payload))
    data = json.dumps(payload, ensure_ascii=False).encode()
    measure("JSON decode 5000", repeat, lambda: core.json_decode(data))
    measure("JSON bytes 5000", repeat, lambda: core.json_bytes(payload, ensure_ascii=False))
    measure("JSON indent 2 5000", repeat, lambda: core.json_encode(payload, ensure_ascii=False, indent=2))
    measure("archive JSON 5000", repeat, lambda: core.json_encode(payload, ensure_ascii=False, indent=1))
    measure("agent frame 5000", repeat, lambda: core.bridge_json_bytes(payload))
    folders = [str(n) for n in range(100)]
    members = [{"folder": folders[n % 100], "media_id": str(n), "user_id": 1, "size": n} for n in range(10000)]
    measure("project totals 10000", repeat, lambda: core.project_totals(folders, members, set()))
    items = [{"path": f"папка/{i}", "files": i, "size": 20*i, "folders": 0, "complete": True} for i in range(4999)]
    stats = {"items": [dict(items[0], path="папка"), *items], "complete": True}
    measure("folder stats 5000", repeat, lambda: core.folder_stats(stats, "папка", 1024))
    rows = [("Итоги", n, [f"{i}\nячейка {n}" for i in range(10)]) for n in range(1, 2001)]
    measure("sheet text 2000 x 10", repeat, lambda: core.sheet_text(rows, None))
    html = "<pre>строка\r\n\r\nкод</pre>\n\n<p>Текст</p>\n" * 3000
    measure("HTML for PDF 3000", repeat, lambda: core.html_block(html))
    files = {"entries": [{"name": f"файл {n}.txt", "size": n, "mtime": 1000+n, "dir": False} for n in range(10000)]}
    measure("file listing 10000", repeat, lambda: core.storage_listing(files, "", 255, 10000))
    entries = [(n % 10, f"clip {n % 7001}") for n in range(10000)]
    measure("download archive 10000", repeat, lambda: core.download_records(entries))
    log = b"\x1b[32mitem 10\x1b[0m\r\n" * 200
    measure("worker output 200", repeat, lambda: core.worker_lines(log))
    data = {"items": [{"chat": f"00000000-0000-0000-0000-{n:012}", "title": f"Чат {n}", "modified": n % 103}
                      for n in range(2000)]}
    measure("agent chats 2000", repeat, lambda: core.agent_chats(data, {}, "a"*16, True, {"claude"}))
    sample = bytes(15 * 48000 * 2)
    measure("WAV 15 seconds", repeat, lambda: core.clean_wav(48000, 720000, 2, 1, True, lambda _: sample))


def run(repeat):
    print(sys.version.split()[0], "Rust API", core.API, "p50 ms", repeat)
    with tempfile.TemporaryDirectory() as work, closing(db.connect(Path(work) / "bench.db")) as conn:
        vectors(conn, repeat, random.Random(42))
    line = "Выполнена подготовка оборудования для плановой замены приборов измерения температуры."
    text = "\n".join(f"Запись {i:05d}. " + ("Срок 2026-03-10. Совещание с отделом." if i % 100 == 0 else line)
                     for i in range(10000))

    def records():
        return list(core.lookup_rows("План.txt", text, body, knowledge_records.MAX_MATCHES))

    for mode in ("deadlines", "meetings", "mentions"):
        body = knowledge_records.Lookup(mode=mode, query="отделом" if mode == "mentions" else "")
        measure(mode, repeat, records)
    content(repeat, text)
    documents_and_files(repeat)
    server_tasks(repeat)
    pages = {n: (line + "\n") * 32 for n in range(1, 51)}

    def ocr():
        return [ocr_quality.text_warning(t) for t in pages.values()], ocr_quality.reconcile(pages, set(pages))

    measure("OCR 50 pages", repeat, ocr)
    measure("translation 300k", repeat, lambda: core.split_translation(text[:300000].strip(), 3000))
    rows = ["Группа;Дата;" + ";".join(f"Цена{j}" for j in range(8))]
    for i in range(20000):
        rows.append(f"Команда {i % 100};2026-03-{1 + i % 28:02d};" +
                    ";".join(f"{(i * (j + 1)) % 901},{j}1" for j in range(8)))
    data = "\n".join(rows).encode()
    opts = {"delimiter": ";", "filters": [{"column": 2, "op": "date_from", "value": "2026-03-15"}],
            "group": "Группа", "metric": ["Цена0", "Цена3"], "preview": True}

    def csv():
        return table_analysis.analyze(data, ".csv", opts)

    measure("CSV group 20000 x 10", repeat, csv)
    sample = "\n".join(";".join(f"ячейка {i}-{n}" for n in range(10)) for i in range(2500))
    measure("CSV read 2500 x 10", repeat, lambda: core.text_rows(sample, ";", field_size_limit()))
    measure("CSV detect 2500 x 10", repeat, lambda: core.text_rows(sample, "", field_size_limit()))
    messages = [{"role": "user", "content": line}, {"content": [{"type": "text", "text": line * 10}],
                                                   "role": "assistant", "tool_calls": [{"function": {"arguments": "{}"}}]}] * 500
    measure("chat 1000 messages", repeat, lambda: core.message_size(messages))
    pieces = ["пример ", "текста\n", "слово", " 🙂"] * 2500

    def streamed():
        answer = core.TurnText()
        for piece in pieces:
            answer.append(piece)
            if answer.clip(2_000_000, "…"):
                break
        return answer.text

    measure("chat answer 10000 deltas", repeat, streamed)
    result = {"jsonrpc": "2.0", "id": 3, "result": {"structuredContent": [
        {"index": i, "city": "Город", "values": [True, None, i / 3]} for i in range(5000)]}}
    data = json.dumps(result, ensure_ascii=False).encode()
    measure("RPC 5000 rows", repeat, lambda: core.rpc_json(data, 60000))
    measure("RPC 60k prefix", repeat, lambda: core.json_head(result["result"]["structuredContent"], 60000))
    measure("TTS phrases 100k", repeat, lambda: core.speech_phrases(text[:100000], 300))
    turns = [(i * 3.5, (i + 1) * 3.5, "Собеседник 1", line, False, False) for i in range(1000)]
    measure("SRT 1000 turns", repeat, lambda: core.transcript_srt(turns, [], 7, 84))
    markdown = ("## Отчёт\n1. Выполнено\n2. Ожидается\n\n"
                "| Группа | Сумма |\n|---|---|\n| А | 123.45 |\n| Б | 0.30 |\n\n") * 300
    measure("DOCX XML 300 tables", repeat, lambda: core.word_text("Отчёт", markdown, True, False))
    grid = core.table_grid([[(v, 1, 1, False) for v in row.split(";")] for row in rows[:2000]])
    measure("Excel XML 2000 x 10", repeat, lambda: core.worksheet(grid))
    measure("CSV 2000 x 10", repeat, lambda: core.grid_csv(grid))
    source = [[str(i % 30), f"{i}.030"] for i in range(2000)]
    measure("subtotal 2000", repeat, lambda: core.subtotals(
        source, ["key", "n"], "n", ["key"], {}, None))
    entries = {f"dir/f{i}": ["file", "a" * 64, 1024, 0] for i in range(10000)}
    target = dict(entries)
    for i in range(0, len(entries), 10):
        target[f"dir/f{i}"] = ["file", "b" * 64, 8192, 1]
    measure("mirror 10000", repeat, lambda: core.mirror_plan(entries, target, entries, False, {}, set()))
    history = {str(i): {"parentId": str(i - 1), "role": "assistant", "output": [
        {"type": "reasoning", "content": line, "duration": 12}, {"type": "message", "content": line * 3}]}
               for i in range(1000)}
    chat = {"id": "test", "chat": {"history": {"messages": history, "currentId": "999"}}}
    measure("Open WebUI 1000", repeat, lambda: core.owui.branch(chat))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=9)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat >= 1")
    run(args.repeat)
