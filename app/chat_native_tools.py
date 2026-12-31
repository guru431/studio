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
from studio_native import core, execute


SPECS, NAMES = core.chat_project_schemas()


def commands(task):
    return core.chat_tool_commands(task)


def project(task):
    return core.dialog_personal_project(state.DB, task)


def entries(uid, pid, parent=None, prefix=""):
    def children(folder, base):
        return core.project_tool_children(uid, files._children(pid, folder), base)
    return core.ProjectWalk(uid, parent, prefix, children, files._visible, files.protected_media)


def selected(task, pid, paths):
    return core.selected_files(entries(task.user_id, pid), paths, documents.DOC_MAX)


async def call(task, action, args):
    return await execute(core.chat_tool_action(task, action, args))
