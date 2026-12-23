"""Замер вычислений сервера на синтетических данных. Рабочая БД и сеть не нужны."""
import argparse
from contextlib import closing
import json
import math
from pathlib import Path
import random
import statistics
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import db
import knowledge
import knowledge_records
import ocr_quality
import table_analysis
from studio_native import core, reference


def compare(name, repeat, operation):
    samples = [[], []]
    for i in range(repeat + 1):
        results = []
        for j in (i % 2, 1 - i % 2):
            engine = (reference, core)[j]
            start = perf_counter()
            results.append(operation(engine))
            if i:
                samples[j].append((perf_counter() - start) * 1000)
        if results[0] != results[1]:
            raise AssertionError(name)
    a, b = map(statistics.median, samples)
    print(f"{name:28} {a:9.3f} {b:9.3f} {a / b:6.2f}x", flush=True)


def vectors(conn, repeat, rng):
    def vector():
        return [rng.uniform(-1, 1) for _ in range(1024)]

    batch = [vector() for _ in range(64)]
    compare("pack 64 x 1024", repeat, lambda engine: [engine.pack(v, math.hypot(*v)) for v in batch])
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

    def nearest(engine):
        with reader() as c:
            return engine.nearest(query, c.execute(sql, args), knowledge.CANDIDATES)

    for count in (100, 1000, 10000):
        args = (json.dumps([f"{i:032x}" for i in range(count // 100)]),)
        compare(f"SQLite + top 30 / {count}", repeat, nearest)


def run(repeat):
    if core is reference:
        raise SystemExit("Сначала соберите ядро через app/studio_native/build.py")
    print(sys.version.split()[0], "p50 ms", repeat, "Python / Rust / speedup")
    with tempfile.TemporaryDirectory() as work, closing(db.connect(Path(work) / "bench.db")) as conn:
        vectors(conn, repeat, random.Random(42))
    line = "Выполнена подготовка оборудования для плановой замены приборов измерения температуры."
    text = "\n".join(f"Запись {i:05d}. " + ("Срок 2026-03-10. Совещание с отделом." if i % 100 == 0 else line)
                     for i in range(10000))

    def records(engine):
        with patch.object(knowledge_records, "core", engine):
            return list(knowledge_records.records({"name": "План.txt"}, text, body))

    for mode in ("deadlines", "meetings", "mentions"):
        body = knowledge_records.Lookup(mode=mode, query="отделом" if mode == "mentions" else "")
        compare(mode, repeat, records)
    pages = {n: (line + "\n") * 32 for n in range(1, 51)}

    def ocr(engine):
        with patch.object(ocr_quality, "core", engine):
            return [ocr_quality.text_warning(t) for t in pages.values()], ocr_quality.reconcile(pages, set(pages))

    compare("OCR 50 pages", repeat, ocr)
    compare("translation 300k", repeat, lambda engine: engine.split_translation(text[:300000].strip(), 3000))
    rows = ["Группа;Дата;" + ";".join(f"Цена{j}" for j in range(8))]
    for i in range(20000):
        rows.append(f"Команда {i % 100};2026-03-{1 + i % 28:02d};" +
                    ";".join(f"{(i * (j + 1)) % 901},{j}1" for j in range(8)))
    data = "\n".join(rows).encode()
    opts = {"delimiter": ";", "filters": [{"column": 2, "op": "date_from", "value": "2026-03-15"}],
            "group": "Группа", "metric": ["Цена0", "Цена3"], "preview": True}

    def csv(engine):
        with patch.object(table_analysis, "core", engine):
            return table_analysis.analyze(data, ".csv", opts)

    compare("CSV group 20000 x 10", repeat, csv)
    messages = [{"role": "user", "content": line}, {"content": [{"type": "text", "text": line * 10}],
                                                   "role": "assistant", "tool_calls": [{"function": {"arguments": "{}"}}]}] * 500
    compare("chat 1000 messages", repeat, lambda engine: engine.message_size(messages))
    result = {"jsonrpc": "2.0", "id": 3, "result": {"structuredContent": [
        {"index": i, "city": "Город", "values": [True, None, i / 3]} for i in range(5000)]}}
    data = json.dumps(result, ensure_ascii=False).encode()
    compare("RPC 5000 rows", repeat, lambda engine: engine.rpc_json(data, 60000))
    compare("RPC 60k prefix", repeat, lambda engine: engine.json_head(result["result"]["structuredContent"], 60000))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=9)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat >= 1")
    run(args.repeat)
