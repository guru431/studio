"""План PDF, предпросмотр и текстовый слой."""
from .reference_pages import page_indices


def pdf_plan(operation, counts, spec, stem, limit, wide):
    if not counts:
        raise ValueError("pages")
    if not counts[0] or sum(counts) > limit:
        raise ValueError("many")
    selected = list(range(counts[0]))
    excluded, kept, rotated = [], [], []
    if operation == "rotate":
        rotated = page_indices(spec, counts[0]) if spec.strip() else selected
    if operation in ("spread", "png", "text", "tables") and spec.strip():
        selected = page_indices(spec, counts[0])
    if operation == "spread":
        def cut(i):
            w, h, rotation = wide(i)
            return h > 1.15*w if rotation % 180 else w > 1.15*h
        selected = sorted(i for i in selected if cut(i))
        if not selected:
            raise ValueError("Среди выбранных страниц нет широких разворотов")
        kept = [i+1 for i in range(counts[0]) if i not in selected]
    if operation == "merge":
        parts = [("merged.pdf", [(i, n) for i, count in enumerate(counts) for n in range(count)])]
    elif operation == "split":
        groups = [page_indices(s, counts[0]) for s in spec.split(";")] if spec.strip() else [[i] for i in selected]
        parts = [(f"{stem}-{i:02d}.pdf" if len(groups) > 1 else f"{stem}-pages.pdf",
                  [(0, n) for n in group]) for i, group in enumerate(groups, 1)]
    else:
        if operation == "delete":
            excluded = page_indices(spec, counts[0])
            selected = [n for n in selected if n not in excluded]
            if not selected:
                raise ValueError("Оставьте хотя бы одну страницу PDF")
        suffix = {"delete": "edited.pdf", "spread": "single-pages.pdf", "rotate": "rotated.pdf",
                  "compress": "compressed.pdf", "png": "png.zip", "text": "text.txt", "tables": "tables.xlsx"}.get(operation, "info")
        parts = [(f"{stem}-{suffix}", [(0, n) for n in selected])]
    if sum(len(refs) for _, refs in parts) > limit:
        raise ValueError("many")
    return {"excluded": [n + 1 for n in excluded], "kept": kept, "picks": selected, "rotated": rotated, "parts": parts}


def pdf_preview(operation, plan, right_first, angle, thumbnail):
    return {"excluded": plan["excluded"], "right_first": right_first, "kept": plan["kept"],
            **({"rotated": [n + 1 for n in plan["rotated"]], "angle": angle} if operation == "rotate" else {}), "parts": [
        {"name": name, "pages": [f"{i + 1} · {n + 1}" if operation == "merge" else str(n + 1) for i, n in refs],
         "images": [thumbnail(refs[0], side) for side in (right_first, not right_first)]
                   if operation == "spread" else [thumbnail(ref) for ref in dict.fromkeys((refs[0], refs[-1]))]}
        for name, refs in plan["parts"]]}


def pdf_info(pages, size):
    scan = sum(is_scan for _, is_scan in pages)
    text = sum(bool(text) and not is_scan for text, is_scan in pages)
    return {"pages": len(pages), "size": size, "text_pages": text,
            "scan_pages": scan, "other_pages": len(pages) - text - scan}


def layer_text(layer, picks, limit):
    text = "\n\n".join(layer[i][0] for i in picks)
    if not text.strip():
        raise ValueError("Нет текстового слоя. Распознайте страницы в «Сканах».")
    return text[:limit or None].encode("utf-8")
