"""Эталон состояния подключения, рабочих сессий и доставки событий Open WebUI."""
from .reference_agent_json import json_encode
from .reference_owui_events import owui_event_stream


def owui_duplicate(rows, account, skip, who):
    return any(row["id"] != skip and who(row).get("owui_user_id") == account for row in rows)


def owui_attempt_finished(fails, uid, now, failed):
    if not failed and now in fails.get(uid, ()):
        fails[uid].remove(now)


def owui_secret(secret):
    return json_encode({"session_id": secret.session_id, "refresh_token": secret.refresh_token,
                        "pending_request_id": secret.pending_request_id})


def owui_refresh(secret, new_id):
    pending = secret.pending_request_id
    if pending is None:
        secret.pending_request_id = new_id().hex
    return pending is None, {"refresh_token": secret.refresh_token, "request_id": secret.pending_request_id}


def owui_token_put(tokens, aid, issue, now, duration):
    token = issue["token"]
    tokens[aid] = (token, now + duration)
    return token


def owui_registration(target, who, encrypted, now):
    return ("INSERT INTO owui_accounts(user_id, label, base_url, who_enc, secret_enc, cert_pem, state, version, created, used)"
            " VALUES (?, ?, ?, ?, ?, ?, 'ok', ?, ?, ?)",
            (target.user_id, target.label, target.base_url, who, encrypted, target.cert_pem, target.version, now, now))


def owui_file_current(row, acc):
    return row is not None and tuple(row) == (acc.base_url, acc.cert_pem, acc.state)


def owui_watch_query(digest, uid, aid):
    return ("SELECT u.disabled, s.expires FROM sessions s JOIN users u ON u.id = s.user_id"
            " JOIN owui_accounts a ON a.user_id = u.id WHERE s.digest = ? AND s.user_id = ? AND a.id = ?",
            (digest, uid, aid))


class OwuiFeed:
    def __init__(self, checked, interval):
        self.checked, self.interval = checked, interval

    def due(self, event, now):
        if event is None or now - self.checked >= self.interval:
            self.checked = now
            return True
        return False

    def frame(self, event):
        if event is None:
            return ": ping\n\n", False
        return owui_event_stream(event)


def owui_detach(watches, watch):
    registered = watches.get(watch.session)
    if registered is not None:
        registered.discard(watch)
        if not registered:
            del watches[watch.session]


def owui_link_for(links, acc, create):
    link = links.get(acc.id)
    if link is None or link.task.done():
        link = links[acc.id] = create(acc)
    else:
        link.acc = acc
    return link


def owui_link_closed(links, link):
    if link.state != "relogin":
        link.state = "closed"
    if links.get(link.acc.id) is link:
        del links[link.acc.id]
    link.settled.set()


def owui_publish(watchers, event, full):
    for queue in list(watchers):
        try:
            queue.put_nowait(event)
        except full:
            pass


def owui_listen(link, queue):
    link.watchers.append(queue)
    if link.shown:
        queue.put_nowait({"type": "link", "state": link.shown})
    link.hurry()


def owui_unlisten(links, aid, queue):
    link = links.get(aid)
    if link is not None and queue in link.watchers:
        link.watchers.remove(queue)
        link._released()


def owui_track(link, chat, mid, now):
    link.turns[mid] = chat
    link.started[mid] = now


def owui_untrack(link, mid):
    if link is not None and link.turns.pop(mid, None) is not None:
        link.started.pop(mid, None)
        link._released()


def owui_forget_chat(links, waiting, aid, chat):
    waiting.pop((aid, chat), None)
    link = links.get(aid)
    if link:
        link.inactive.pop(chat, None)
        for mid in {mid for mid, value in link.turns.items() if value == chat}:
            owui_untrack(link, mid)


def owui_resolve_body(body):
    if (body.action == "answer") != (body.answers is not None):
        return None
    return {"call_id": body.call_id, "action": body.action}


def owui_submitted(answers):
    return {key: answer.model_dump() for key, answer in answers.items()}
