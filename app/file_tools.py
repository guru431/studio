"""Short, stateless operations for the Studio file tools dialog."""
import asyncio
from pathlib import PurePosixPath

from fastapi import APIRouter, HTTPException, Request, Response

import document_layout
import document_worker
import documents
import exports
import media
import minutes
import office_preview
import office_read
import office_tools as office
import table_analysis
from studio_native import core, execute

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
    return await execute(core.file_tool_request(action, request, None))


async def execute_files(action, request, data, opts):
    return await execute(core.file_tool_request(action, request, (data, opts)))
