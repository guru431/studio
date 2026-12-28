"""Встроенные инструменты и расчёты по доступным таблицам диалога."""
from .reference_dialog_library import chat_table_query, chat_table_result
from .reference_chat_sheet import review_records, review_table
from .reference_table_sources import table_documents, visible_tables
from .reference_turn_material import builtin_specs


def dialog_tool_restricted(task):
    conn = getattr(task, "conn", None)
    return (getattr(task, "protected", False) or getattr(task, "part", None) is not None
            or getattr(conn, "cleaner", False) or getattr(conn, "routed", False))


def dialog_table_sources(db, task, maximum):
    if dialog_tool_restricted(task):
        return {}
    visible = table_documents(getattr(task, "messages", ()))
    if not visible:
        return {}
    return visible_tables(visible, db.execute(*chat_table_query(task, maximum, False)))


def dialog_tables_offered(db, task, maximum):
    if dialog_tool_restricted(task):
        return False
    if getattr(task, "estimating", False):
        return task.pending_table or db.execute(*chat_table_query(task, maximum, True)).fetchone() is not None
    return bool(dialog_table_sources(db, task, maximum))


def dialog_table_call(db, task, args, maximum, limit):
    name = args.get("filename")
    text = dialog_table_sources(db, task, maximum).get(name) if isinstance(name, str) else None
    if text is not None:
        return chat_table_result(text, name, args, limit)


def dialog_table_audit(inputs, columns, criteria, model, parser, limit):
    rows = review_records(inputs[0], "Исходные строки", parser, limit)
    updates = review_records(inputs[1], "Поправки", parser, limit)
    return review_table(rows, updates, *columns, criteria, model, parser)


def dialog_tool_specs(task, initial, modules, memory, handlers, specs):
    native, tables, documents = modules
    scope_of, offered, knowledge_spec, parts = handlers
    save_tool, forget_tool, run = specs
    scope = scope_of(task.user_id, task.chat_id)
    enabled = native.commands(task)
    table = tables.offered(task)
    document = not getattr(task, "protected", False) and documents.requested_formats(task)
    save = memory.enabled(task.user_id, scope)
    forget = save and memory.entry_ids(task.user_id, scope)
    return builtin_specs(initial, native.SPECS, enabled, (
        tables.SPEC if table else None, documents.SPEC if document else None,
        save_tool if save else None, forget_tool if forget else None,
        knowledge_spec(task) if offered(task.user_id, task.chat_id) else None,
        run if parts(task.chat_id) else None))
