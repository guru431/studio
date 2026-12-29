"""Вход администратора, настройки, доступ к общим подключениям и задания панели."""
from .reference_access_listing import access_open
from .reference_account_actions import admin_cli_result, admin_directory_row, admin_save_allowlist
from .reference_admin_store import admin_bind_ldap
from .reference_admin_view import admin_allowlist, admin_patch
from .reference_agent_json import json_encode
from .reference_project_grants import access_predicate
from .reference_snapshot_index import snapshot_directory


def access_permitted(db, uid, kind, item, tool, admin):
    return uid is None or admin(uid) or access_open(db, uid, kind, item, tool)


def access_shared_filter(uid, kind, column, admin):
    if uid is None or admin(uid):
        return "1", ()
    return access_predicate(uid, kind, column)


def admin_local_user(db, request, require):
    user = require(request)
    row = admin_directory_row(db, user.id)
    if row is not None and row[0] is None:
        return user


def admin_finish_probe(db, request, uid, kind, result, hooks):
    auth, require, now = hooks
    auth.recheck(request)
    auth.require_admin(request)
    require(uid)
    if not result or result.get("warning") == "changed":
        return False
    admin_cli_result(db, kind, now(), int("model" in result))
    return True


def admin_prepare_change(uid, user, admin, body, pattern, check_self, validate):
    if body.disabled or body.is_admin is False:
        check_self(admin, uid)
    if body.password is not None and uid == admin.id:
        raise ValueError(409, "self", "свой пароль меняют в «Настройках» → «Защита»")
    try:
        changes = admin_patch(body.login, body.name, body.is_admin, body.disabled, pattern)
    except ValueError as exc:
        if str(exc) == "login":
            raise ValueError(422, "login", "логин — 2–32 знака: латиница, цифры, . _ -") from None
        raise ValueError(422, "name", "нужно имя") from None
    if body.password is not None:
        if user["ldap"]:
            raise ValueError(409, "ldap_password", "Пароль этой учётной записи меняется в Active Directory")
        validate(body.password)
    return changes, bool(body.disabled is False and user["disabled"] and user["ldap"])


def admin_password_link(user, uid, actor, mail, accounts):
    if user["ldap"]:
        raise ValueError("ldap_password", "Пароль этой учётной записи меняется в Active Directory")
    if uid == actor:
        raise ValueError("self", "свой пароль меняют в «Настройках» → «Защита»")
    if user["disabled"] or not user["email"]:
        raise ValueError("email", "Нужна активная учётка с подтверждённой почтой.")
    if not mail.configured(mail.settings()):
        raise mail.unset()
    accounts.throttle("forgot-user", str(uid), 5, 900)
    return accounts.new_token(uid, "reset", user["email"], accounts.RESET_SEC)


def admin_directory_binding(db, uid, guid, check, new, record):
    check(uid)
    digests = admin_bind_ldap(db, uid, guid, "ldap:" + new())
    if digests is not None:
        record(uid, "ldap_link")
    return digests


def admin_listed_addresses(entries, comments):
    return {"entries": entries, "comments": {entry: comments[entry] for entry in entries if entry in comments}}


def admin_update_addresses(db, body, upstream, comments):
    if body.expected_entries is not None and body.expected_entries != upstream.allowlist():
        return None
    supplied = comments() if body.comments is None else body.comments
    parsed = []
    for text in body.entries:
        try:
            entry = upstream.parse_entry(text)
        except ValueError:
            raise ValueError(text[:100]) from None
        parsed.append((text, entry))
    result = admin_allowlist(parsed, supplied)
    admin_save_allowlist(db, json_encode(result["entries"]), json_encode(result["comments"]))
    return result


def admin_valid_tools(tools, pattern):
    return all(pattern.fullmatch(tool) for tool in tools)


def admin_storage_probe(media_dir, pattern, usage):
    disk = usage(media_dir)
    try:
        count, name = snapshot_directory(media_dir / "backup", pattern, False)
        newest = (media_dir / "backup" / name).stat().st_mtime if name else None
    except FileNotFoundError:
        count, newest = 0, None
    except OSError as err:
        return (disk.free, disk.total, None, None), type(err).__name__
    return (disk.free, disk.total, count, newest), None


def admin_record_check(db, done, failed, save):
    result = None if done.cancelled() or done.exception() else done.result()
    if result is not None and result is not failed:
        save(db, result, notified=True)
