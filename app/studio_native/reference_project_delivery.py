"""Вложения, просмотр и выдача файлов проекта, проверка выпуска APK."""
import hashlib

from .reference_agent_feed import expire_agent_previews
from .reference_agent_files import project_image_mime, project_upload_part
from .reference_agent_json import json_decode, json_encode
from .reference_event_feed import preview_directory, preview_fragment
from .reference_file_blocks import project_parent_path
from .reference_share_folders import project_link_card
from .reference_version_data import android_manifest


def agent_apk_release(path, manifest, size):
    if not 0 < size <= 128 << 20 or manifest.stat().st_size > 2048:
        return None
    data = json_decode(manifest.read_text("utf-8"))
    if not android_manifest(data, size):
        return None
    digest = hashlib.sha256()
    remaining = size
    with path.open("rb") as source:
        while block := source.read(min(256 << 10, remaining + 1)):
            remaining -= len(block)
            if remaining < 0:
                return None
            digest.update(block)
    if not remaining and digest.hexdigest() == data["sha256"]:
        return data


def project_upload_options(headers, size):
    replace = headers.get("x-studio-replace")
    parts, timeout = {}, None
    if "x-studio-transfer" in headers:
        parts, timeout = project_upload_part(headers["x-studio-transfer"], headers.get("content-range", ""), size, replace)
    return dict(replace=replace == "1", reply_timeout=timeout, **parts)


def project_verified_image(raw, maximum, opener, buffer):
    if maximum is not None and len(raw) > maximum:
        raise OverflowError("bytes")
    image = opener(buffer(raw))
    try:
        try:
            mime = project_image_mime(image.format, image.width, image.height)
        except ValueError:
            return None
        image.verify()
        return mime
    finally:
        image.close()


def project_pdf_info(raw, count):
    if not raw.startswith(b"%PDF-"):
        return None
    return raw, count(raw)


def preview_relative_images(fragment, source, project_dir, path_max, factory):
    directory = preview_directory(source, project_dir)
    if directory is None:
        return fragment, {}
    parser = factory(directory, path_max)
    parser.feed(fragment)
    parser.close()
    return preview_fragment(fragment, parser.tags), parser.references.mapping()


def preview_keep(views, scope, text, source, external, expiry, token):
    uid, session, aid, pid = scope
    now, ttl = expiry
    expire_agent_previews(views, now(), None)
    key = token(16)
    views[uid] = (key, session, aid, pid, text, source, external, now() + ttl)
    return key


def preview_lookup(views, uid, scope, now):
    expire_agent_previews(views, now, None)
    held = views.get(uid)
    if held and held[:4] == scope:
        return held


def project_recipient_ids(db, names):
    if names is None:
        return []
    ids = [r[0] for r in db.execute("SELECT id FROM users WHERE disabled=0 AND casefold(login)"
                                   " IN (SELECT value FROM json_each(?))", (json_encode(list(names)),))]
    return ids if ids and len(ids) == len(names) else None


def project_link_limit(db, uid, item, entries, now, limit):
    row = db.execute("SELECT f.*, f.id AS item_id FROM chat_project_files f JOIN chat_projects p ON p.id=f.project_id"
                     " WHERE f.id=? AND f.user_id=? AND p.user_id=?", (item, uid, uid)).fetchone()
    if not row:
        return None
    entries(row)
    stamp = now()
    db.execute("DELETE FROM project_links WHERE expires<=?", (stamp,))
    count = db.execute(
        "SELECT count(*) FROM project_links WHERE user_id=? AND coalesce(remaining,1)>0", (uid,)).fetchone()[0]
    return stamp, count >= limit


def project_link_cards(rows, request, url, decrypt, invalid):
    cards = []
    for row in rows:
        try:
            address = url(request, decrypt(row["token_enc"]))
        except invalid:
            address = None
        card = project_link_card(row["id"], row["name"], row["expires"], row["remaining"], row["audience"], row["created"])
        card["url"] = address
        cards.append(card)
    return cards


def project_link_choice(db, row, item, now, protected, readable, maximum):
    uid, pid = row["user_id"], row["project_id"]

    def entry(key):
        node = db.execute("SELECT id,parent_id,name,media_id FROM chat_project_files"
                          " WHERE project_id=? AND user_id=? AND id=? AND (expires_at IS NULL OR expires_at>?)",
                          (pid, uid, key, now())).fetchone()
        if not node:
            raise ValueError("path")
        return node

    node = entry(item)
    mid = node["media_id"]
    if not mid or protected(uid, mid) or not readable(uid, uid, mid):
        raise ValueError("path")
    return project_parent_path(node, row["item_id"], entry, maximum), mid


def project_link_charge(db, lid, status, remaining):
    if status not in {200, 206} or remaining is None:
        return True
    return bool(db.execute("UPDATE project_links SET remaining=remaining-1 WHERE id=? AND remaining>0", (lid,)).rowcount)
