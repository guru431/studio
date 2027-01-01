"""Tools enabled by explicit commands in the current user's message, scoped to a private project."""
import httpx

from fastapi import HTTPException

import chat_documents
import chat_project_files as files
import documents
import knowledge_records
import library_search
import media
import upstream
from studio_native import core, execute


SPECS, NAMES = core.chat_project_schemas()


commands = core.chat_tool_commands
project = core.chat_tool_project
entries = core.chat_tool_entries
selected = core.chat_tool_selected


async def call(task, action, args):
    return await execute(core.chat_tool_action(task, action, args))
