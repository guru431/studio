"""Tools enabled by explicit commands in the current user's message, scoped to a private project."""
import httpx

from fastapi import HTTPException

import chat_documents
import chat_project_files as files
import documents
import knowledge_records
import library_search
import media
import state
import upstream
from studio_native import core


SPECS, NAMES = core.chat_project_schemas()


def commands(task):
    if core.dialog_tool_restricted(task):
        return set()
    return core.project_commands(chat_documents._request_text(task), NAMES)


def project(task):
    return core.dialog_personal_project(state.DB, task)


def entries(uid, pid, parent=None, prefix=""):
    def children(folder, base):
        return core.project_tool_children(uid, files._children(pid, folder), base)
    return core.ProjectWalk(uid, parent, prefix, children, files._visible, files.protected_media)


def selected(task, pid, paths):
    return core.selected_files(entries(task.user_id, pid), paths, documents.DOC_MAX)


async def call(task, action, args):
    step = {"kind": "document"}
    if action not in commands(task):
        return step | {"error": "Укажите команду в начале сообщения."}
    try:
        uid = task.user_id
        operation, pid, plan = core.project_tool_start(task, action, args)
        if operation is None:
            return plan
        reply, file = core.project_tool_result(action, plan, await operation)
        if reply is not None:
            return reply

        def still_allowed():
            checks = project, library_search.recall, knowledge_records.document, selected
            return core.dialog_project_verify(task, pid, action, plan, checks)

        names = await files.store_attachments(uid, task.chat_id, task.message_id, [file],
                                              limit=chat_documents.MAX_FILES, finalize=still_allowed)
        return step | {"documents": 1, "text": "Под ответом доступен файл " + names[0]}
    except (ValueError, KeyError, TypeError, AttributeError, OSError, HTTPException, media.StorageError,
            documents.DocumentError, httpx.HTTPError, upstream.UpstreamRefused):
        return step | {"error": "Проверьте параметры, доступ к личному проекту и размер файлов."}
