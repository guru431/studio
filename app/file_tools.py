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
    return core.file_merge_documents(template, source, sheet, pattern, documents, office, document_layout.fill)


def operation(action, files, opts):
    readers = documents, office, office_read, table_analysis
    writers = merge, document_layout.fill, minutes.build, exports.text_docx
    return core.file_operation(action, files, opts, office_preview.PAIRS, readers, writers, collection, download)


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
            if action in ("voice-sample", "face-service"):
                return download(*await sample_tools.run(request, action, data, opts))
            if action == "python":
                outputs, text = await python_tool.run(data, opts)
                auth.recheck(request)
                return await asyncio.to_thread(collection, outputs, text) if outputs else {"text": text}
            plan = core.FileConversion(action, data, opts, office_preview.PAIRS, office_preview.READ_AS, PurePosixPath)
            converted = None
            while step := plan.step(data, converted):
                raw, source, target = step
                if target == "fb2":
                    converted = await asyncio.to_thread(core.file_prepare_fb2, source, raw, document_worker, office)
                else:
                    converted = await office_preview.convert(raw, source, target)
            result, conversion = await asyncio.to_thread(plan.process, data, opts, document_worker, operation,
                                                          office_preview.OCR_LANGS)
            if plan.action == "document" and isinstance(result, dict):
                import chat_exports
                async with chat_exports.pdf_slot(request.state.user.id):
                    html = await asyncio.to_thread(chat_exports._safe_html, result["markdown"])
                    result = download("document.pdf", await chat_exports.render_pdf_async(html))
            elif conversion is not None:
                body = await office_preview.convert(*conversion)
                if plan.action == "searchable":
                    result = await asyncio.to_thread(core.file_searchable_output, body, documents, collection)
                else:
                    result = download("document" + conversion[2], body)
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
