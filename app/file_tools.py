"""Short, stateless operations for the Studio file tools dialog."""
import asyncio
from pathlib import PurePosixPath

from fastapi import APIRouter, HTTPException, Request, Response

import auth
import document_layout
import document_worker
import documents
import exports
import media
import minutes
import office_preview
import office_read
import python_tool
import sample_tools
import office_tools as office
import table_analysis
from studio_native import core

router = APIRouter(prefix="/api/my-files/tools")
SLOTS = asyncio.Semaphore(2)


def download(name, body):
    return Response(body, media_type="application/octet-stream", headers={"Content-Disposition": media.disposition(name),
                    "X-Studio-Extension": PurePosixPath(name).suffix[1:], "Cache-Control": "no-store"})


def collection(files, text=""):
    limits = office.MAX_FILES, office.MAX_EXPANDED, documents.DOC_MAX
    return core.office_checked_collection(files, text, limits, documents.DocumentError)


def merge(template, source, sheet, pattern=""):
    name, data = source
    if name.lower().endswith((".csv", ".tsv")):
        values = office.text_rows(documents._plain(data))
        try:
            rows = core.merge_rows(values)
        except ValueError as exc:
            raise documents.DocumentError(str(exc)) from None
    else:
        _, rows = office.table(data, sheet, formatted=True)
    items = core.TemplateMerge(template, rows, pattern or "", document_layout.fill,
                               office.MAX_EXPANDED, documents.DocumentError)
    return office.packed(items, limit=1000)


def operation(action, files, opts):
    (name, data), *other = files
    action, suffix, sheet = core.file_workflow(action, name, opts, office_preview.PAIRS)
    if action == "djvu_layer":
        return download("document.pdf", office_read.djvu_pdf(data, other[0][1]))
    if action == "pack":
        return download("files.zip", office.packed(files))
    if action == "write":
        try:
            body = core.joined_files(files, documents.UTF16_ZEROS, 16 << 20, documents.UNREADABLE_TEXT)
        except ValueError as exc:
            raise documents.DocumentError(str(exc)) from None
        return download("text.txt", body)
    if action == "searchable":
        import ocr_render
        core.file_searchable(suffix, data, ocr_render.pdf_page_count, ocr_render.PAGES_MAX, documents.DocumentError)
        return None
    if action == "document":
        import chat_documents
        text = documents._plain(data)
        if core.file_markdown(text, opts, chat_documents.MAX_MARKDOWN, documents.DocumentError):
            return {"markdown": text}
        return download("document.docx", chat_documents.docx_bytes(text, opts.get("title", "")))
    if action == "unpack":
        return collection(office.unpack(name, data))
    if action == "mail":
        text, attachments = office.mail(name, data)
        return collection(attachments, text) if attachments else {"text": text}
    if action == "sheets":
        return core.office_tab_names(suffix, data, office.workbook_data)
    if action in ("report", "inspect"):
        report = table_analysis.analyze(data, suffix, opts, inspect=action == "inspect")
        return report if isinstance(report, dict) else download("report.xlsx", report)
    if action == "merge":
        return download("documents.zip", merge(data, other[0], sheet, opts.get("pattern")))
    if action == "fill":
        text = documents.extract(*other[0]) if other else ""
        result = core.file_template(data, text, opts, document_layout.fill, documents.DocumentError)
        return result if isinstance(result, dict) else download("minutes.docx", result)
    if action == "subtitles":
        result = core.file_subtitles(documents._plain(data), suffix, opts, collection, documents.DocumentError)
        return result if isinstance(result, dict) else download("subtitles.srt", result)
    if action == "converter":
        return None
    if action == "extract":
        return {"text": office_read.read(name, data, opts)}
    text = documents.extract(name, data)
    if action == "minutes":
        return collection(minutes.build(text, opts.get("minutes_kind", "meeting"), opts.get("mark", "none")))
    if action == "compare":
        result = core.file_comparison(text, documents.extract(*other[0]), opts, office.redline, collection)
        return result if isinstance(result, dict) else download("changes.docx", result)
    if action == "slides":
        return download("presentation.pptx", office.slides(text, opts.get("title", ""), other))
    if action == "table":
        rows = table_analysis.input_rows(text, opts.get("delimiter"))
        if opts.get("preview"):
            return core.file_table_preview(rows)
        return download("table.xlsx", office.spreadsheet(rows, title=sheet))
    if action == "convert_docx":
        return download("document.docx", exports.text_docx(text, "", markdown=False))
    if action == "convert_txt":
        return download("document.txt", text.encode())
    raise documents.DocumentError("эта пара форматов недоступна")


@router.post("/files/{action}")
async def process(action: str, request: Request):
    try:
        # Last multipart part is the settings object. Keep user text and filenames out of URLs.
        data = await documents.read_uploads(request, core.file_upload_count(action))
        opts = core.json_decode(data.pop()[1])
    except documents.DocumentError as e:
        raise HTTPException(e.status, {"code": "document", "message": str(e)}) from None
    except (ValueError, IndexError, RecursionError):
        raise HTTPException(422, {"code": "format", "message": "проверьте файлы, лист и параметры обработки"}) from None
    return await execute_files(action, request, data, opts)


async def execute_files(action, request, data, opts):
    try:
        if not core.file_action_valid(action, data, opts):
            raise ValueError()
        async with SLOTS:
            auth.recheck(request)
            suffix = PurePosixPath(data[0][0].lower()).suffix
            if action in ("voice-sample", "face-service"):
                return download(*await sample_tools.run(request, action, data, opts))
            if action == "python":
                outputs, text = await python_tool.run(data, opts)
                auth.recheck(request)
                return await asyncio.to_thread(collection, outputs, text) if outputs else {"text": text}
            plan = core.file_preparations(action, data, opts, office_preview.PAIRS, office_preview.READ_AS, PurePosixPath)
            if plan:
                for i, name, filename, ext, target in plan:
                    raw = data[i][1]
                    if filename != name:
                        data[i] = (filename, raw)
                    if target == "djvu_layer":
                        layer = await office_preview.convert(raw, ext, ".txt")
                        if layer.strip():
                            pages = await office_preview.convert(raw, ext, ".images.pdf")
                            data = [("book.pdf", pages), ("source.txt", layer)]
                            action = "djvu_layer"
                            break
                    elif target == "fb2":
                        if document_worker.enabled():
                            raw = await asyncio.to_thread(document_worker.run, "fb2", [(name, raw)])
                        else:
                            raw = await asyncio.to_thread(office.fb2_book, raw)
                        data[i] = ("source.fb2", raw)
                    elif target:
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
            if action == "searchable":
                target = core.file_conversion_target(action, opts, office_preview.OCR_LANGS)
                body = await office_preview.convert(data[0][1], ".pdf", target)
                try:
                    txt = await asyncio.to_thread(documents.extract, "scan.pdf", body)
                except documents.DocumentError as e:
                    if str(e) != documents.SCAN:
                        raise
                    txt = ""
                result = collection([("searchable.pdf", body), ("searchable.txt", txt.encode())])
            elif result is None:
                target = core.file_conversion_target(action, opts, office_preview.OCR_LANGS)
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
