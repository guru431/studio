"""Эталон синхронных этапов нового хода API и MCP."""
from .reference_dialog_mutations import cleaner_documents, dialog_last_query
from .reference_dialog_rows import append_user, pending_table, turn_check
from .reference_dialog_turns import turn_parameters
from .reference_turn import system_messages


def turn_edit_target(db, chat, body, user_turn):
    if body.edit is None:
        return None
    if body.regenerate:
        return "invalid"
    target = user_turn(chat, body.edit.id)
    last = db.execute(*dialog_last_query(chat, False)).fetchone()
    return target if last["id"] == body.edit.last_id else "stale"


def turn_validate_uploads(body, attachments, saved, maximum, routed):
    problem = turn_check(body, attachments, saved, maximum)
    if problem is not None:
        return problem
    if routed and any(a["kind"] == "image" for a in [*attachments, *saved]):
        return "cleaner_images"
    return None


def turn_cleaner_preview(db, uid, chat, body, attachments, choice, handlers):
    model, conn, edit = choice
    maximum, skill, files, history = handlers
    if cleaner_documents(attachments) is None:
        return "scan"
    last = db.execute(*dialog_last_query(chat, body.regenerate)).fetchone()
    if body.regenerate and last is None:
        return "empty"
    limit = maximum(conn)
    messages = history.compose(chat, last["id"], model, limit) if last and edit is None else []
    text, _ = skill(uid, body, edit)
    if edit is not None:
        kept = files(body.edit, history._attachments(chat))
        return history.compose(chat, edit["id"], model, limit, replacement=(text, [*kept, *attachments]))
    if not body.regenerate:
        append_user(messages, history._content(text, attachments))
        history._cap_images(messages, limit)
    return messages


def turn_profile_settings(uid, row, conn, model, handlers):
    role, base, parameters, options = handlers
    profiled = conn if conn.proxied or not conn.shared else None
    system = base(uid, profiled, role(uid, row["role_id"]), row["project_id"])
    profile = parameters(profiled, model) if profiled is not None else {}
    thinking, reasoning = options(conn, model, row)
    sampling, params = turn_parameters(profile, None if conn.cleaner else row["sampling"], reasoning, True)
    return system, thinking, sampling, params


def turn_source_tools(uid, row, conn, enabled, protected, web, sources):
    if not enabled:
        return [], []
    if conn is None:
        ids = sources(uid, row, None)
        kinds = web(None, mcp_model=True) if row["web"] and not protected else []
    else:
        kinds = web(conn) if row["web"] and not protected and not conn.cleaner else []
        ids = sources(uid, row, conn)
    return kinds, ids


def turn_budget_check(system, messages, conn, limits, mcp, summarize):
    from .reference import estimate_tokens

    limit, ratio, extra, reserve = limits
    wrapped = system_messages(system, messages)
    tokens = estimate_tokens(wrapped, ratio) + extra
    if (limit is not None and tokens > limit - reserve
            and not summarize(conn, wrapped, limit, ratio, extra, mcp_model=mcp)):
        return wrapped, tokens
    return wrapped, None


def turn_web_consent(db, chat, row, confirmed, now, tools, needs):
    kinds, ids = tools
    if "search" not in kinds and not ids:
        return True
    if confirmed:
        db.execute("UPDATE chats SET web_consent = ? WHERE id = ?", (now, chat))
        return True
    return not needs(chat, row["web_consent"])


def turn_tools_for_estimate(specs, conn, row, attachments, source, limits, handlers):
    uid, model, text = source
    blocked, now, interval, maximum = limits
    make, builtins = handlers
    if now() - blocked.get((conn.id, model), -float("inf")) >= interval:
        pending = not (conn.cleaner or conn.routed or row["protected_used"]) and pending_table(attachments, maximum)
        task = make(user_id=uid, chat_id=row["id"], user_text=text, conn=conn, protected=bool(row["protected_used"]),
                    estimating=True, pending_table=pending)
        specs += builtins(task)
    return specs
