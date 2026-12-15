"""Short, stateless operations for the Studio file tools dialog."""
import asyncio
from base64 import b64encode
from io import BytesIO
from pathlib import PurePosixPath
import json

from fastapi import APIRouter, HTTPException, Request, Response

import auth
import document_layout
import documents
import exports
import media
import office_preview
import office_tools as office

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


def merge(template, source, sheet):
    _, rows = office.table(source, sheet)
    if len(rows) > 200 or len(rows) * len(template) > office.MAX_EXPANDED:
        raise documents.DocumentError("разделите таблицу на части")
    return office.packed((f"{i:03}.docx", document_layout.fill(template, row)) for i, row in enumerate(rows, 1))


def operation(action, files, opts):
    (name, data), *other = files
    sheet = str(opts.get("sheet", ""))
    suffix = PurePosixPath(name.lower()).suffix
    if action == "unpack":
        return collection(office.unpack(name, data))
    if action == "mail":
        text, attachments = office.mail(name, data)
        return collection(attachments, text) if attachments else {"text": text}
    if action == "sheets":
        from openpyxl import load_workbook
        data = office.workbook_data(data)
        book = load_workbook(BytesIO(data), read_only=True, keep_links=False)
        try:
            return {"sheets": [tab.title for tab in book.worksheets]}
        finally:
            book.close()
    if action == "report":
        report = office.summary(data, sheet, opts["group"], opts.get("metric"), opts.get("top", 10),
                                preview=opts.get("preview"))
        return report if opts.get("preview") else download("report.xlsx", report)
    if action == "inspect":
        header, rows = office.table(data, sheet)
        return {"columns": header, "rows": len(rows), "preview": rows[:10]}
    if action == "merge":
        return download("documents.zip", merge(data, other[0][1], sheet))
    if action == "fill":
        text = documents.extract(*other[0]) if other else ""
        fields = {}
        duplicates = set()
        for line in text.splitlines():
            field, sep, value = line.partition(":")
            if sep and field.strip():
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
        return download("presentation.pptx", office.slides(text))
    if action == "table" or (action == "convert" and target == "xlsx"):
        rows = office.text_rows(text, opts.get("delimiter"))
        if opts.get("preview"):
            return {"columns": rows[0], "rows": len(rows) - 1, "preview": rows[1:11]}
        return download("table.xlsx", office.spreadsheet(rows))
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
        data = await documents.read_uploads(request, 3)
        opts = json.loads(data.pop()[1])
        if not data or not isinstance(opts, dict):
            raise ValueError()
        async with SLOTS:
            auth.recheck(request)
            suffix = PurePosixPath(data[0][0].lower()).suffix
            if action == "unpack" and suffix == ".7z":
                data[0] = ("files.tar", await office_preview.convert(data[0][1], suffix, ".tar"))
            import document_worker
            if document_worker.enabled():
                result = await asyncio.to_thread(document_worker.run, "files", data, action, opts)
            else:
                result = await asyncio.to_thread(operation, action, data, opts)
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
