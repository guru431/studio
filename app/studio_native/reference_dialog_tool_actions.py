"""План хода, подтверждение личной памяти и команды файлов проекта."""
from .reference_agent_json import json_encode
from .reference_assistant_tools import library_command
from .reference_conversation import memory_target
from .reference_dialog_messages import dialog_update_todo
from .reference_project_commands import project_command_file, project_document_id
from .reference_tool_execution import turn_memory_text, turn_memory_refusal
from .reference_turn import skill_text


def dialog_skill_preview(uid, text, skill_id, skills, missing):
    if skill_id is None:
        return text
    try:
        found = skills.get(uid, skill_id)
    except missing:
        return text
    return skill_text(found["text"], text) if found["scope"] in skills.SCOPES["chat"] else text


def dialog_todo_action(db, task, items, bad, saved):
    if items is None:
        return {"kind": "todo", "error": bad}
    dialog_update_todo(db, json_encode(items, ensure_ascii=False), task.message_id)
    task.fresh = True
    task.put("todo", {"items": items})
    return {"kind": "todo", "text": saved.format(len(items))}


def dialog_memory_action(task, call, memory, checks, labels):
    project, protected, parse, denied = checks
    off, private, saved, gone, forgotten = labels
    action = "save" if call.name == "memory_save" else "forget"
    uid, chat = task.user_id, task.chat_id
    scope = project(uid, chat)
    result = {"kind": "memory", "action": action}
    if not memory.enabled(uid, scope):
        return result | {"error": off}, None
    args = parse(call.arguments) or {}
    if action == "save":
        if task.protected or protected(uid, chat):
            return result | {"error": private}, None
        text = turn_memory_text(args, memory.ITEM_MAX)
        if text is None:
            return result | {"error": memory.INVALID["message"]}, None
        if call is not task.confirmed:
            return {}, {"memory_text": text.strip()}
        try:
            memory.save(uid, text, scope)
        except denied as exc:
            return result | {"error": exc.detail["message"]}, None
        return result | {"text": saved}, None
    ids = memory.entry_ids(uid, scope)
    if not ids:
        return turn_memory_refusal(True, memory.EMPTY, gone), None
    found = memory_target(ids, args.get("id"))
    if found is None or not memory.forget(uid, found, scope):
        return turn_memory_refusal(False, memory.EMPTY, gone), None
    return result | {"text": forgotten}, None


def dialog_project_command(task, pid, action, args, request, normalize, selected):
    if action in ("book_file", "torrent_file"):
        code, number = args["search_id"], args["row"]
        if not task._web_on() or not library_command(request(task), action, code, number):
            raise ValueError()
        return code, number
    if action == "kb_file":
        ident = args["document_id"]
        if not project_document_id(ident, request(task)):
            raise ValueError()
        return ident
    name, paths = project_command_file(action, args, normalize)
    sources = selected(task, pid, paths) if paths or action == "pack_archive" else {}
    return name, paths, sources


def dialog_project_verify(task, pid, action, plan, checks):
    project, recall, document, selected = checks
    if pid != project(task):
        return False
    if action in ("book_file", "torrent_file"):
        return bool(task._web_on() and recall(task.user_id, plan[0]))
    if action == "kb_file":
        document(task.user_id, plan)
        return True
    _, paths, sources = plan
    return not sources or sources == selected(task, pid, paths)


def dialog_command_inputs(files):
    return [(label, path.read_bytes()) for label, path in files]
