"""Проверки публикации, защита личных файлов и выбор подключения диалога."""
def dialog_share_owner(request, section, auth, locked, check, refused):
    if auth._live(request.cookies.get(auth.COOKIE), renew=False) is None or locked(request.state.digest, section):
        raise refused(409, "closed", "сеанс Студии закрыт")
    check(request.state.user.id)


def dialog_agent_owner(request, aid, own, refused):
    if own(request, aid)["user_id"] != request.state.user.id:
        raise refused(403, "owner_only", "ссылкой на чат проекта делится только владелец компьютера")


def dialog_share_detail(agent, kind, sections):
    return "code" if agent else sections.get(kind, "chat")


def dialog_share_notice(data, other, unavailable):
    notice = data.get("notice") if isinstance(data, dict) else None
    if notice == "cwd_mismatch":
        return other
    if notice == "unsupported_format":
        return unavailable


def dialog_share_days(days, choices):
    if days is not None and days not in choices:
        raise ValueError("срок ссылки — 1, 7, 30 дней или бессрочно")
    return days


def dialog_share_open(row, pin, verify, published, invalid, refused):
    if not verify(pin, row["pin_hash"]):
        return None
    try:
        return published(row)
    except (invalid, ValueError):
        raise refused(404, "share_gone", "ссылка недоступна — попросите владельца создать новую") from None


def dialog_visible_connection(uid, ident, get, denied):
    if ident is not None:
        try:
            return get(uid, ident)
        except denied:
            pass


def dialog_project_visible(uid, mid, policy):
    closed = policy.RESTRICTED.get() if policy.RESTRICTED_UID.get() in (None, uid) else ()
    return not closed or not (policy.media_sections(uid, mid) & closed)


def dialog_archive_asset(uid, assets, row, mid, strict, checks):
    require, readable, asset, error = checks
    owner = row["user_id"]
    require(owner, mid)
    if readable(uid, owner, mid):
        return asset(assets, row, mid)
    if strict:
        raise error(404, "gone", "файл или папка не найдены")


def dialog_project_deletable(uid, row, readable, require):
    mid = row["media_id"]
    if mid and not readable(uid, row["user_id"], mid):
        require(row["user_id"], mid)
        return False
    return True


def knowledge_disabled_source(src, shared, blocked):
    conn = shared(src["connection_id"]) if src is not None else None
    return conn is not None and blocked(conn)
