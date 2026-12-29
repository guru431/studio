"""Снимок вкладок и события доступа участников."""
from .reference_project_membership import member_agent, member_assign, member_projects
from .reference_project_records import workspace_load


def workspace_snapshot(db, uid, now):
    def projects(account, aid):
        return member_projects(db, account, aid, "(m.expires IS NULL OR m.expires > ?)", now)

    def allowed(aid, pid=None):
        return aid is not None and member_agent(db, uid, aid, pid, True, projects) is not None

    return workspace_load(db, uid, allowed)


def workspace_member_event(request, row, kind, services):
    client, record, bridge = services
    ip = client(request)
    uid = request.state.user.id
    record(uid, "project_member_" + kind, digest=request.state.digest, ip=ip)
    bridge.record(uid, row["id"], row["name"], "member_" + kind, device=bridge.device(request), ip=ip)


def workspace_member_left(request, aid, row, grants, hooks, member, error):
    if not grants:
        raise error(404, {"code": "not_found", "message": "нет такого компьютера", "computer": True})
    wake, client, record, bridge = hooks
    wake(grants)
    record(request.state.user.id, "project_leave", digest=request.state.digest, ip=client(request))
    bridge.record(row["user_id"], aid, row["name"], "member_remove", device=member)
    return len(grants)


def workspace_member_add(db, request, target, body, terms, links, services):
    aid, pid = target
    limit, clock, expire, error = services
    link = links.get(aid)
    if link is None or not link.hello.get("project_sharing"):
        raise error(409, {"code": "unsupported", "message": "обновите мост на компьютере до 0.19.0 для совместной работы"})
    limit(request)
    result = member_assign(db, request.state.user.id, aid, pid, body, terms, (clock, expire))
    if result is None:
        raise error(422, {"code": "member", "message": "укажите логин или email другого активного пользователя Студии"})
    return result
