"""Обход дерева и выдача файла через публичную ссылку."""
from .reference_project_assets import project_visible_items
from .reference_share_folders import project_link_entries, project_link_logins


def shared_tree(row, files, gone):
    uid, pid = row["user_id"], row["project_id"]

    def visible(items):
        return project_visible_items(items, uid, files.protected_media, files._readable)

    root = files._entry(pid, row["item_id"])
    result = project_link_entries(visible([root]), lambda parent: visible(files._children(pid, parent)))
    if row["media_id"] and not result:
        raise gone()
    return result


def shared_audience(body, request, minimum, limit, error):
    if body.password and len(body.password) < minimum:
        raise error(422, {"code": "password", "message": "Пароль ссылки должен содержать не менее 8 символов"})
    if body.audience == "selected":
        names = project_link_logins(body.logins)
        limit(request, max(1, len(names)))
        return names


def shared_file(request, row, item, session, cookie, handlers):
    digest, choice, gone = handlers
    if row["audience"] != "public" and session != digest(request.cookies.get(cookie, "")):
        raise gone()
    return choice(row, item)


def shared_password(row, body, request, accounts, shares, address, error):
    if not row["password_hash"]:
        return None
    if not body.password:
        accounts.refund("file_link", address(request))
        raise error(403, {"code": "password", "message": "Нужен пароль ссылки"}, headers=shares.PUBLIC_HEADERS)
    lid = row["id"]
    accounts.throttle("project-link-password", lid, shares.PIN_FAILS, shares.LOCK_SEC)
    return lid
