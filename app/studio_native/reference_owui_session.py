"""Проверка ответов и состояния клиента Open WebUI."""
import json
import re

from .reference_owui_flow import owui_version


def owui_label(text):
    return " ".join(text.split())


def owui_base(url, ports):
    if url.scheme not in ports or not url.host:
        return None
    return f"{url.scheme}://{url.netloc.decode('ascii')}{url.path.rstrip('/')}"


def owui_host(url, ports):
    host = f"[{url.host}]" if ":" in url.host else url.host
    return f"{host}:{url.port or ports[url.scheme]}"


def owui_id_valid(value, path, upload):
    return (isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value) is not None
            and (not path or bool(value.strip("."))) and (not upload or value.lower() != "all"))


def owui_fingerprint(value):
    return re.sub(r"[^0-9a-f]", "", (value or "").lower())


def owui_cert_error(error, certificate_error):
    for _ in range(8):
        if error is None:
            return False
        if isinstance(error, certificate_error):
            return True
        error = error.__cause__ or error.__context__
    return False


def owui_server(status, body, minimum):
    version, features = body.get("version"), body.get("features")
    if (status == 200 and isinstance(version, str) and owui_version(version, minimum)
            and isinstance(features, dict) and features.get("auth_sessions") is True):
        return True, version
    return False, version if isinstance(version, str) and len(version) <= 32 else "?"


def owui_signin(status, body):
    if status == 200 and "pending" in (body.get("next_step"), body.get("role")):
        return "pending"
    if status == 200 and body.get("next_step") in ("enroll", "verify", "recover"):
        return "mfa"
    if status != 200 or not all(isinstance(body.get(k), str) for k in ("token", "id")):
        return "invalid"
    return "ok"


def owui_identity(body):
    return {"owui_user_id": body["id"], "name": body.get("name"), "email": body.get("email")}


def owui_session_valid(status, body, new):
    fields = ("session_id", "token", "refresh_token") if new else ("token", "refresh_token")
    return status == 200 and all(isinstance(body.get(k), str) for k in fields)


def owui_attempt(history, uid, now, window, limit):
    fails = [t for t in history.get(uid, ()) if now - t < window]
    history[uid] = fails
    if len(fails) >= limit:
        return False
    fails.append(now)
    return True


def owui_merge_chats(found, items):
    fresh = [item for item in items if item["id"] not in found]
    found.update((item["id"], item) for item in fresh)
    return bool(fresh)


def owui_model_list(found, default, lang, suggestions):
    result = {"models": found, "default": default or (found[0]["id"] if found else None)}
    if lang:
        result["suggestions"] = suggestions
    return result


def owui_file_card(file_id, name, image, failed):
    found = {"id": file_id, "name": name, "kind": "image" if image else "file"}
    return {**found, "failed": True} if failed else found


def owui_link_update(value, previous):
    shown = "down" if value == "unsupported" else value
    if shown in ("up", "down", "relogin") and shown != previous:
        return {"type": "link", "state": shown}


def owui_wire_token(token, join):
    if join:
        return "42" + json.dumps(["user-join", {"auth": {"token": token}}])
    return "40" + json.dumps({"token": token})


def owui_wire_refusal(callback, refusal):
    return f"43{callback}" + json.dumps([{"error": refusal}])


def owui_pending_ids(turns, chat):
    return {mid for mid, cid in turns.items() if cid == chat}


def owui_rekey(turns, started, inactive, message_id, chat):
    if message_id not in turns:
        return False
    if inactive.pop(chat, float("-inf")) >= started[message_id]:
        return True
    turns[message_id] = chat
    return False


def owui_waiting(waiting, event, aid, uid, now):
    if event["type"] in ("pending", "done"):
        key = aid, event["chat_id"]
        if event["type"] == "pending":
            waiting.setdefault(key, (uid, now))
        else:
            waiting.pop(key, None)
