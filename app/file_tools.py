"""Short, stateless operations for the Studio file tools dialog."""
import asyncio
from base64 import b64encode
from io import BytesIO
from pathlib import PurePosixPath
import json
import re

from fastapi import APIRouter, HTTPException, Request, Response

import auth
import document_layout
import document_worker
import documents
import exports
import media
import office_preview
import office_tools as office
import table_analysis

router = APIRouter(prefix="/api/my-files/tools")
SLOTS = asyncio.Semaphore(2)


def download(name, body):
    return Response(body, media_type="application/octet-stream", headers={"Content-Disposition": media.disposition(name),
                    "X-Studio-Extension": PurePosixPath(name).suffix[1:], "Cache-Control": "no-store"})


def collection(files, text=""):
    # Validate all paths and limits before offering files to the project uploader.
    office.packed(files)
    if sum(len(raw) for _, raw in files) > documents.DOC_MAX:
        raise documents.DocumentError("распакованные файлы занимают больше 20 МиБ")
    return {"text": text, "files": [{"name": name, "data": b64encode(raw).decode()} for name, raw in files]}


def merge(template, source, sheet, pattern=""):
    name, data = source
    if name.lower().endswith((".csv", ".tsv")):
        header, *values = office.text_rows(documents._plain(data))
        if not all(header) or len(set(header)) != len(header) or len(values) > 200:
            raise documents.DocumentError("проверьте заголовки и число строк (до 200)")
        rows = [dict(zip(header, row)) for row in values]
    else:
        _, rows = office.table(data, sheet)
    if len(rows) > 200 or len(rows) * len(template) > office.MAX_EXPANDED:
        raise documents.DocumentError("разделите таблицу на части")

    def filename(i, row):
        if not pattern:
            return f"{i:03}.docx"
        stem = office.FIELD.sub(lambda m: row[m[1].strip()], pattern)
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(". ")
        return (stem[:120] or f"{i:03}") + ".docx"

    return office.packed((filename(i, row), document_layout.fill(template, row)) for i, row in enumerate(rows, 1))


def operation(action, files, opts):
    (name, data), *other = files
    sheet = str(opts.get("sheet", ""))
    suffix = PurePosixPath(name.lower()).suffix
    if action == "pack":
        return download("files.zip", office.packed(files))
    if action == "write":
        if any(not n.lower().endswith(".txt") for n, _ in files):
            raise documents.DocumentError("выберите файл TXT")
        return download("text.txt", "".join(documents._plain(raw) for _, raw in files).encode("utf-8"))
    if action == "document":
        import chat_documents
        text = documents._plain(data)
        if not text.strip() or len(text) > chat_documents.MAX_MARKDOWN:
            raise documents.DocumentError("введите текст до 80 000 знаков")
        if opts.get("format") == "pdf":
            return {"markdown": text}
        return download("document.docx", chat_documents.docx_bytes(text, opts.get("title", "")))
    if action == "unpack":
        return collection(office.unpack(name, data))
    if action == "mail":
        text, attachments = office.mail(name, data)
        return collection(attachments, text) if attachments else {"text": text}
    if action == "sheets":
        if suffix in (".csv", ".tsv"):
            return {"sheets": [suffix[1:].upper()]}
        from openpyxl import load_workbook
        data = office.workbook_data(data)
        book = load_workbook(BytesIO(data), read_only=True, keep_links=False)
        try:
            return {"sheets": [tab.title for tab in book.worksheets]}
        finally:
            book.close()
    if action in ("report", "inspect"):
        report = table_analysis.analyze(data, suffix, opts, inspect=action == "inspect")
        return report if isinstance(report, dict) else download("report.xlsx", report)
    if action == "merge":
        return download("documents.zip", merge(data, other[0], sheet, opts.get("pattern")))
    if action == "fill":
        text = documents.extract(*other[0]) if other else ""
        fields = {}
        duplicates = set()
        for line in re.split(r"\r?\n|;\s*(?=[^;:=\n]+=)", text):
            entry = re.match(r"^([^:=]+)[:=](.*)$", line)
            if entry:
                field, value = entry.groups()
                key = field.strip()
                if key in fields:
                    duplicates.add(key)
                fields[key] = value.strip()
        required = document_layout.fill(data, {}, preview=True)
        missing = [key for key in required if not fields.get(key)]
        if opts.get("preview"):
            return {"fields": required, "missing": missing, "duplicates": sorted(duplicates)}
        if duplicates:
            raise documents.DocumentError("повторяются поля: " + ", ".join(sorted(duplicates)))
        if missing:
            raise documents.DocumentError("заполните поля: " + ", ".join(missing))
        return download("minutes.docx", document_layout.fill(data, fields))
    if action == "subtitles":
        return download("subtitles.srt", document_layout.subtitles(documents._plain(data), int(opts.get("width", 42))).encode())
    target = opts.get("target")
    if action == "convert" and (suffix, "." + target) in office_preview.PAIRS:
        return None
    text = documents.extract(name, data)
    if action == "compare":
        return download("changes.docx", office.redline(text, documents.extract(*other[0])))
    if action == "slides" or (action == "convert" and target == "pptx"):
        return download("presentation.pptx", office.slides(text, opts.get("title", ""), other))
    if action == "table" or (action == "convert" and target == "xlsx"):
        rows = table_analysis.input_rows(text, opts.get("delimiter"))
        if opts.get("preview"):
            return {"columns": rows[0], "rows": len(rows) - 1, "preview": rows[1:11]}
        return download("table.xlsx", office.spreadsheet(rows, title=sheet))
    if action == "convert" and target == "docx":
        return download("document.docx", exports.text_docx(text, "", markdown=False))
    if action == "convert" and target == "txt":
        return download("document.txt", text.encode())
    if action == "extract":
        return {"text": text}
    raise documents.DocumentError("эта пара форматов недоступна")


@router.post("/files/{action}")
async def process(action: str, request: Request):
    try:
        # Last multipart part is the settings object. Keep user text and filenames out of URLs.
        data = await documents.read_uploads(request, 51 if action in ("pack", "slides") else 3)
        opts = json.loads(data.pop()[1])
        if not data or not isinstance(opts, dict):
            raise ValueError()
        async with SLOTS:
            auth.recheck(request)
            suffix = PurePosixPath(data[0][0].lower()).suffix
            if action in ("extract", "compare", "slides", "merge", "inspect", "report", "sheets", "convert"):
                for i, (name, raw) in enumerate(data):
                    if i and action not in ("compare", "merge"):
                        continue
                    ext = PurePosixPath(name.lower()).suffix
                    if action == "convert" and (ext, "." + opts["target"]) in office_preview.PAIRS:
                        continue
                    if name.lower().endswith(".fb2.zip"):
                        if document_worker.enabled():
                            raw = await asyncio.to_thread(document_worker.run, "fb2", [(name, raw)])
                        else:
                            raw = await asyncio.to_thread(office.fb2_book, raw)
                        data[i] = ("source.fb2", raw)
                    elif ext in office_preview.READ_AS:
                        target = office_preview.READ_AS[ext]
                        data[i] = ("source" + target, await office_preview.convert(raw, ext, target))
                suffix = PurePosixPath(data[0][0].lower()).suffix
            if action == "unpack" and suffix == ".7z":
                data[0] = ("files.tar", await office_preview.convert(data[0][1], suffix, ".tar"))
            if document_worker.enabled():
                result = await asyncio.to_thread(document_worker.run, "files", data, action, opts)
            else:
                result = await asyncio.to_thread(operation, action, data, opts)
            if action == "document" and isinstance(result, dict):
                import chat_exports
                async with chat_exports.pdf_slot(request.state.user.id):
                    html = await asyncio.to_thread(chat_exports._safe_html, result["markdown"])
                    result = download("document.pdf", await chat_exports.render_pdf_async(html))
            if result is None:
                target = "." + opts["target"]
                result = download("document" + target, await office_preview.convert(data[0][1], suffix, target))
            auth.recheck(request)
            return result
    except HTTPException:
        raise
    except office_preview.PreviewError:
        raise HTTPException(422, {"code": "convert", "message": "конвертер недоступен или файл не удалось обработать"}) from None
    except documents.DocumentError as e:
        raise HTTPException(e.status, {"code": "document", "message": str(e)}) from None
    except Exception:
        raise HTTPException(422, {"code": "format", "message": "проверьте файлы, лист и параметры обработки"}) from None
