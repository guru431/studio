"""Снимки и выдача подключений с учётом маршрута и владельца."""
from .reference_agent_json import json_decode, json_encode
from .reference_connection_state import connection_display, connection_snapshot, token_hint
from .reference_providers import connection_view
from .reference_section_edits import connection_key_change

_SAME = "id = ? AND user_id IS ? AND kind = ? AND base_url = ? AND token_enc IS ? AND cleaner = ? AND s06 = ? AND via_cleaner = ?"


def provider_admin(db, user_id):
    return db.execute(
        "SELECT 1 FROM users WHERE id = ? AND is_admin = 1 AND disabled = 0", (user_id,)
    ).fetchone() is not None


def provider_key(db, conn, address, route, routes, forced, external):
    row = db.execute("SELECT user_id, kind, base_url, token_enc, cleaner, s06, via_cleaner FROM connections WHERE id = ?",
                           (conn.id,)).fetchone()
    changed = connection_key_change(conn, row, address)
    if changed:
        return changed, None
    if route and (routes(conn) != conn.routed or (not conn.routed and forced() and external(conn))):
        return "route", None
    return None, row["token_enc"]


def provider_passport(db, cid, owner):
    row = db.execute("SELECT passport FROM connections WHERE id = ? AND user_id IS ?", (cid, owner)).fetchone()
    return json_decode(row["passport"]) if row is not None and row["passport"] else None


def provider_snapshot(db, conn):
    row = db.execute("SELECT token_enc FROM connections WHERE id = ? AND user_id IS ?",
                           (conn.id, conn.owner_id)).fetchone()
    return connection_snapshot(conn, row)


def provider_passport_at(db, snap):
    row = db.execute(f"SELECT passport FROM connections WHERE {_SAME}", snap).fetchone()
    return json_decode(row["passport"]) if row is not None and row["passport"] else None


def provider_set_passport(db, snap, passport):
    return db.execute(f"UPDATE connections SET passport = ? WHERE {_SAME}",
                      (json_encode(passport, ensure_ascii=False), *snap)).rowcount == 1


def provider_card(conn, passport, view, profiles, policy):
    order, accepts, dropped, token, refused = view
    is_set, admin_controls, suggestions_of, effort_ok, passport_of = profiles
    is_external, forced, configured = policy
    inherited = conn.shared and conn.user_id is not None
    hint = ""
    if not inherited:
        try:
            secret = token(conn, route=False)
            hint = token_hint(secret)
        except refused as e:
            if e.reason != "token":
                raise
            hint = "нужно ввести заново"
    item = connection_view(conn, "" if inherited else conn.base_url, order,
                                accepts(conn), dropped(conn), hint)
    controls = None if inherited else (is_set(conn), admin_controls(conn.user_id))
    connection_display(item, conn, is_external(conn), (forced, configured),
                            suggestions_of(conn), effort_ok(conn), controls)
    if passport and not inherited:
        item["passport"] = passport_of(conn)
    return item
