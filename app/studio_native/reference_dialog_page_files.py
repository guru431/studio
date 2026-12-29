"""Доступные вложения страницы, создание документов и проверка права на файлы ответа."""
from .reference_assistant_tools import reply_documents, reply_markdown
from .reference_dialog_assets import dialog_attachment_views
from .reference_dialog_inputs import dialog_artifact_request
from .reference_dialog_messages import dialog_document_titles
from .reference_dialog_queries_live import dialog_message_files, dialog_messages_in_order
from .reference_reply_export import reply_remaining_formats


def dialog_page_files(db, uid, row, bounds, loaders, handlers):
    limit, before, since = bounds
    read, prior = loaders
    chat = row["id"]
    page = {}
    if limit is None:
        rows = dialog_messages_in_order(db, chat, True)
    else:
        rows, cursor = read(chat, limit, before, since)
        page = {"before": cursor}
        if before is None and cursor:
            page["prior"] = prior(chat, rows[0])
    atts = dialog_message_files(db, chat, rows if limit is not None else None)
    views = dialog_attachment_views(db, uid, chat, atts, bool(row["protected_used"]), handlers)
    return page, rows, atts, views


def dialog_document_plan(db, task, body, maximum, checks, labels):
    request, web, count = checks
    protected, required = labels
    markdown = reply_markdown(body.markdown)
    if not markdown:
        raise ValueError("empty")
    if task.protected:
        return protected
    if web.search(body.filename):
        return "Для HTML и SVG верни полный исходник в именованном блоке кода. Studio сохранит файл."
    formats, missing = reply_documents(request(task), body.filename, body.formats)
    if not formats:
        return required
    if missing:
        existing = dialog_document_titles(db, task.user_id, task.message_id)
        missing = reply_remaining_formats(missing, existing)
    if count(task.user_id, task.chat_id, task.message_id) + len(formats) > maximum:
        return "Достигнут предел файлов для одного ответа."
    return markdown, formats, missing


def dialog_artifact_source(db, uid, chat, message, answer, get, denied):
    status, content = answer
    if status != "done":
        return None
    try:
        row = get(uid, chat)
    except denied as exc:
        if exc.status_code in (403, 404):
            return None
        raise
    if row["protected_used"] or row["project_id"] is None:
        return None
    return dialog_artifact_request(db, chat, message, content)


def dialog_artifact_limit(uid, chat, message, rendered, maximum, count):
    if not rendered:
        return []
    remaining = max(0, maximum - count(uid, chat, message))
    return rendered[:remaining]
