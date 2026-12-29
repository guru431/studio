"""Вход и отключение учётки, отзыв сессий, ссылок и доступа к проектам."""
from .reference_account_actions import (
    account_active_login, account_disable, account_exa_key, account_queued_deletions,
    account_remove_share, account_share_token,
)
from .reference_account_changes import revoked_notices
from .reference_account_store import account_emergency, account_session_key
from .reference_admin_store import account_revoke_links
from .reference_delivery_rules import profile_exa_key


def owner_deactivate(db, uid, auth, revoke):
    account_disable(db, uid)
    auth.forget_sessions(uid, auth.end_sessions(uid))
    revoke(uid)


def owner_matches_login(db, uid, login):
    row = account_active_login(db, uid)
    return row is not None and login == row["login"]


def owner_clear_browser(response, auth):
    auth.clear_file_cookie(response)
    response.delete_cookie(auth.COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    return response


def owner_session_digest(db, uid, sid, pattern, now, handle):
    if pattern.fullmatch(sid):
        return account_session_key(db, uid, now(), sid, handle)


def owner_end_session(request, sid, digest_for, auth, journal):
    uid, current = request.state.user.id, request.state.digest
    if sid == journal.handle(current):
        return False
    digest = digest_for(uid, sid)
    auth.end_session(digest)
    journal.record(uid, "session_end", detail=sid, digest=current, ip=auth.client_ip(request))
    return True


def owner_close_others(request, auth, record):
    uid, current = request.state.user.id, request.state.digest
    digests = auth.end_sessions(uid, keep_digest=current)
    auth.forget_sessions(uid, digests)
    if digests:
        record(uid, "sessions_end", digest=current, ip=auth.client_ip(request))
    return len(digests)


def _drop_projects(uid, projects, revoke):
    grants = projects.granted(uid)
    projects.drop(grants)
    return grants, revoke(uid)


def owner_emergency(db, uid, agents, projects, revoke):
    grants, _ = _drop_projects(uid, projects, revoke)
    digests, revoked = account_emergency(db, uid, agents)
    return grants, digests, revoked


def owner_end_access(uid, ip, grants, digests, revoked, hooks):
    record, wake, forget = hooks
    for agent in revoked:
        record(uid, agent["id"], agent["name"], "revoke", device="аварийный выход", ip=ip)
    wake(grants)
    forget(uid, digests)


def owner_share_address(db, share_id, request, now, decrypt, share_url):
    row = account_share_token(db, share_id, request.state.user.id, now)
    if row is not None:
        return {"url": share_url(request, decrypt(row["token_enc"]))}


def owner_revoke_share(db, share_id, request, hooks):
    record, detail, ip = hooks
    uid = request.state.user.id
    row = account_remove_share(db, share_id, uid)
    if row is not None:
        record(uid, "share_revoke", detail=detail(row["agent_id"], row["item_kind"]),
               digest=request.state.digest, ip=ip(request))


def owner_revoke_everything(db, uid, projects, revoke, count_files):
    grants, chat_grants = _drop_projects(uid, projects, revoke)
    shares, files = account_revoke_links(db, uid, count_files)
    return grants, chat_grants, shares, files


def owner_revocation_report(request, changes, hooks):
    grants, chat_grants, shares, files = changes
    notify, record, ip = hooks
    notify(request, grants)
    for event, detail in revoked_notices(chat_grants, shares, files):
        record(request.state.user.id, event, detail=detail, digest=request.state.digest, ip=ip(request))
    return {"members": len(grants) + chat_grants, "shares": shares, "file_links": files}


def owner_search_key(db, uid, raw, limit, encrypt):
    key = profile_exa_key(raw, limit)
    account_exa_key(db, encrypt(key), uid)


def owner_storage(db, uid, digest, media, stalled, hidden, storage):
    files, since = media.waiting(uid)
    result = {**media.usage(uid), "pending": {"files": files, "since": since}}
    pending = account_queued_deletions(db, uid)
    if pending:
        result["cleaner_pending"] = pending
        result["cleaner_stalled"] = stalled(uid)
    return {**result, **storage(uid, hidden(digest))}


def owner_history_result(db, uid, files):
    result = {"pending_files": files}
    pending = account_queued_deletions(db, uid)
    if pending:
        result["cleaner_pending"] = pending
    return result
