"""Synthetic functional contracts for the installed model services and document tools."""

import json
import math
import re
import uuid


def translation(adapter, link, cell, directory, record):
    value = adapter.resolve(
        adapter.call(
            "text_translate",
            {
                "text": "The blue box contains 23 pencils. Reference EVAL-74291.",
                "source_lang": "en",
                "target_lang": "ru",
                "wait_seconds": 2,
            },
        )
    )
    text = next(
        (value[k] for k in ("text", "translated_text", "translation") if isinstance(value.get(k), str)), ""
    )
    record("translated-text", text=text, fields=sorted(value))
    text = text.lower()
    return {
        "russian-translation": "карандаш" in text and ("син" in text or "голуб" in text),
        "exact-number": "23" in text,
        "exact-reference": "eval-74291" in text,
    }


def embeddings(adapter, link, cell, directory, record):
    value = adapter.resolve(
        adapter.call(
            "embedding_create",
            {"texts": ["The blue box contains pencils.", "The theatre opens at noon."], "wait_seconds": 2},
        )
    )
    vectors = value.get("embeddings", value.get("data", []))
    vectors = [v.get("embedding") if isinstance(v, dict) else v for v in vectors]
    valid = (
        len(vectors) == 2
        and all(isinstance(v, list) and v for v in vectors)
        and len(vectors[0]) == len(vectors[1])
    )
    record("embedding-shape", dimensions=[len(v) if isinstance(v, list) else None for v in vectors])
    return {
        "two-equal-dimensions": valid,
        "finite-components": valid
        and all(type(n) in (float, int) and math.isfinite(n) for v in vectors for n in v),
        "different-texts": valid and vectors[0] != vectors[1],
    }


def rerank(adapter, link, cell, directory, record):
    value = adapter.resolve(
        adapter.call(
            "search_rerank",
            {
                "query": "Where are the pencils?",
                "documents": ["The museum opens on Friday.", "All the pencils are in the blue box."],
                "top_n": 1,
                "wait_seconds": 2,
            },
        )
    )
    rows = value.get("results", value.get("data", []))
    record("ranked-indices", indices=[row.get("index") for row in rows])
    return {"top-one": len(rows) == 1, "relevant-document-first": bool(rows) and rows[0].get("index") == 1}


def document_roundtrip(adapter, link, cell, directory, record):
    ext = cell["case"].removeprefix("file-")
    stem = "eval-" + uuid.uuid4().hex[:12]
    name = f"{stem}.{ext}"
    marker = "REV-B2-74291"
    markdown = f"# {marker}\n\n| Item | Units |\n|---|---:|\n| Atlas | 23 |"
    tool, args = {
        "txt": ("write_text_file", {"text": f"{marker}\nAtlas 23", "filename": name}),
        "docx": ("create_docx", {"markdown": markdown, "filename": name, "format": "docx"}),
        "pdf": ("create_docx", {"markdown": markdown, "filename": name, "format": "pdf"}),
        "xlsx": (
            "create_xlsx",
            {"data": f"case,item,units\n{marker},Atlas,23", "sheet_name": "Revision", "filename": name},
        ),
        "pptx": ("create_pptx", {"markdown": f"# {stem}\n\n## {marker}\n- Atlas\n- 23", "title": stem}),
    }[ext]
    value = adapter.resolve(adapter.call(tool, args))
    # Read only the unique output created by this invocation in this client's namespace.
    encoded = json.dumps(value, ensure_ascii=False)
    paths = set(
        re.findall(r"(?<![\w/.-])(out/" + re.escape(stem) + r"[-_0-9]*\." + ext + r")(?![\w.-])", encoded)
    )
    checks = {"created-named-file": len(paths) == 1}
    if len(paths) != 1:
        record("unexpected-result", operation=tool, fields=sorted(value) if isinstance(value, dict) else [])
        return checks
    path = paths.pop()
    result = adapter.resolve(adapter.call("read_document", {"path": path}))
    text = json.dumps(result, ensure_ascii=False)
    record(
        "document-readback",
        filename=name,
        case_marker=marker in text,
        item="Atlas" in text,
        quantity="23" in text,
    )
    checks.update({"revision": marker in text, "row": "Atlas" in text and "23" in text})
    if ext == "xlsx":
        overview = adapter.resolve(adapter.call("excel_overview", {"path": path}))
        checks["sheet"] = "Revision" in json.dumps(overview, ensure_ascii=False)
    return checks


CASES = {
    "translate-text": translation,
    "embedding-shape": embeddings,
    "rerank-order": rerank,
    **{"file-" + ext: document_roundtrip for ext in ("txt", "docx", "pdf", "xlsx", "pptx")},
}
