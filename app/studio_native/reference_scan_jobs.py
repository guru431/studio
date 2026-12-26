"""Страницы OCR от приёма до выгрузки."""
import json


def document_integer(text, digits):
    value = text.strip()
    return int(value) if value.isascii() and value.isdigit() and len(value) <= digits else None


def scan_input(files):
    if len(files) == 1 and files[0][1].startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if any(data[:5] == b"%PDF-" or name.lower().endswith(".pdf") for name, data in files):
        return "pdf"
    return "photos"


def scan_waiting(numbers, media):
    if media is not None:
        return [{"n": n, "state": "waiting", "media_id": m, "text": None} for n, m in zip(numbers, media)]
    return [{"n": n, "state": "waiting", "media_id": None, "text": None} for n in numbers]


def scan_rows(sid, uid, pages):
    ready = sum(p["state"] != "waiting" for p in pages)
    return ready, [(sid, uid, p["n"], p.get("media_id"), p["state"], p.get("text")) for p in pages]


def scan_retry(rows):
    return [p["n"] for p in rows], sum(p["state"] == "failed" for p in rows)


def scan_repeat(rows):
    return [{"n": p["n"], "state": "layer", "media_id": None, "text": p["text"]} if p["state"] == "layer"
            else {"n": p["n"], "state": "waiting", "media_id": p["media_id"], "text": None}
            for p in rows]


def scan_text(rows):
    return "\n\n".join(p["text"] for p in rows if p["text"])


def scan_items(rows):
    return [dict(r) | {"edited": bool(r["edited"])} for r in rows]


def scan_short(text, glyphs, minimum):
    from .reference import visible_chars
    return glyphs >= minimum and visible_chars(text) < 0.40 * glyphs


def scan_corrections(pages, fresh, incomplete, warning):
    from .reference import reconcile_ocr, ocr_warning
    texts = {p["n"]: p["text"] for p in pages if p["recognized"] is None or p["n"] in fresh}
    corrected = reconcile_ocr(texts, list(fresh & texts.keys()))
    result = []
    for p in pages:
        if p["n"] in corrected:
            text = corrected[p["n"]]
            detail = p["detail"] if p["detail"] in incomplete else warning if ocr_warning(text) else None
            result.append((text, detail, p["n"]))
    return result


def scan_mcp_text(blocks):
    return "\n".join(b["text"] for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str)).strip()


def scan_layer_lines(page, flow):
    from .reference import pdf_flow, md_plain
    if page["state"] != "done":
        return []
    boxes = json.loads(page["boxes"]) if page["recognized"] is None and page["boxes"] else []
    if boxes:
        return [(text, tuple(box)) for text, *box in boxes]
    return pdf_flow(md_plain(page["text"] or ""), *flow)
