"""Synthetic functional contracts for the installed model services and document tools."""

import base64
import hashlib
import io
import json
import math
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile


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
        "exact-number": re.search(r"(?<![\w-])23(?![\w-]|[.,]\d)", text) is not None,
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


def downloaded_content(ext, data, marker):
    if ext == "pdf":
        return data.startswith(b"%PDF-") and data.rstrip().endswith(b"%%EOF")
    if ext == "txt":
        return data.decode("utf-8-sig").strip().splitlines() == [marker, "Atlas 23"]
    with zipfile.ZipFile(io.BytesIO(data)) as archive:

        def xml(path):
            if archive.getinfo(path).file_size > 4_000_000:
                raise ValueError("unexpected Office member size")
            return ET.fromstring(archive.read(path))

        if ext == "docx":
            document = xml("word/document.xml")
            rows = [["".join(c.itertext()) for c in r.findall("{*}tc")] for r in document.findall(".//{*}tr")]
            return marker in "".join(document.itertext()) and rows == [["Item", "Units"], ["Atlas", "23"]]
        if ext == "pptx":
            slides = [p for p in archive.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", p)]
            return len(slides) == 2 and any(
                [e.text for e in xml(p).findall(".//{*}t")] == [marker, "Atlas", "23"] for p in slides
            )
        sheet = xml("xl/workbook.xml").find(".//{*}sheet")
        rows = xml("xl/worksheets/sheet1.xml").findall(".//{*}row")
        shared = (
            ["".join(si.itertext()) for si in xml("xl/sharedStrings.xml").findall("{*}si")]
            if "xl/sharedStrings.xml" in archive.namelist()
            else []
        )
        values = []
        for r in rows:
            row = []
            for c in r.findall("{*}c"):
                raw = "".join(c.itertext())
                row.append(shared[int(raw)] if c.get("t") == "s" else raw)
            values.append(row)
        return (
            sheet is not None
            and sheet.get("name") == "Revision"
            and values == [["case", "item", "units"], [marker, "Atlas", "23"]]
            and rows[-1].findall("{*}c")[-1].get("t", "n") == "n"
        )


def document_roundtrip(adapter, link, cell, directory, record):
    ext = cell["case"].rsplit("-", 1)[-1]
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
    text = result.get("text", "") if isinstance(result, dict) else ""
    if not isinstance(text, str):
        text = ""
    _, separator, body = text.partition("\n\n")
    if separator and text.startswith("Файл:"):
        text = body
    lines = [line.strip().strip("#|- ") for line in text.splitlines()]
    rows = [[cell.strip() for cell in line.split("|")] for line in lines if "|" in line]
    labelled_row = [marker, "Atlas", "23"] in rows
    revision = marker in lines or labelled_row
    row = "Atlas 23" in lines or ["Atlas", "23"] in rows or labelled_row
    if ext in ("pdf", "pptx"):
        text_lines = [line for line in lines if line]
        row |= any(pair == ("Atlas", "23") for pair in zip(text_lines, text_lines[1:]))
    record(
        "document-readback",
        filename=name,
        case_marker=revision,
        row=row,
    )
    checks.update({"revision": revision, "row": row})
    if ext == "xlsx":
        overview = adapter.resolve(adapter.call("excel_overview", {"path": path}))
        checks["sheet"] = "Revision" in json.dumps(overview, ensure_ascii=False)
    if cell["case"].startswith("bytes-"):
        declared = adapter.capabilities.get("experimental", {}).get("studio/files")
        checks["http-file-contract"] = isinstance(declared, dict) and hasattr(link, "open")
        if checks["http-file-contract"]:
            headers = {
                "X-Studio-Path": base64.urlsafe_b64encode(path.encode()).decode().rstrip("="),
                "Accept": "application/octet-stream",
                "Accept-Encoding": "identity",
            }
            with link.open("GET", "/files/content", origin_path=True, headers=headers) as response:
                data = response.read(8_000_001)
            checks["download-size"] = 0 < len(data) <= 8_000_000
            if checks["download-size"]:
                (directory / ("sample." + ext)).write_bytes(data)
                record("file-bytes", format=ext, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
                checks["valid-download"] = downloaded_content(ext, data, marker)
    return checks


CASES = {
    "translate-text": translation,
    "embedding-shape": embeddings,
    "rerank-order": rerank,
    **{"file-" + ext: document_roundtrip for ext in ("txt", "docx", "pdf", "xlsx", "pptx")},
    **{"bytes-" + ext: document_roundtrip for ext in ("txt", "docx", "pdf", "xlsx", "pptx")},
}
