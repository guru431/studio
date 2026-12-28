"""Регистрация компьютеров, канал, установщик и права Studio CLI."""
import json

from .reference_account_changes import agent_installer, agent_key_write, agent_replacement_query
from .reference_agent_exchange import agent_device_name
from .reference_cli_controls import cli_active_turn, cli_configure_turn, cli_resolve_model


def bridge_session_device(db, digest):
    row = db.execute("SELECT mobile FROM sessions WHERE digest = ?", (digest,)).fetchone()
    return agent_device_name(row, digest)


def bridge_record_event(db, uid, aid, name, stamp, kind, details):
    db.execute("INSERT INTO agent_events(user_id, agent_id, agent_name, created, kind, device, ip)"
               " VALUES (?, ?, ?, ?, ?, ?, ?)", (uid, aid, name, stamp, kind, *details))


def bridge_connect(links, link, row, record):
    link.name = row["name"]
    previous = links.get(link.agent_id)
    links[link.agent_id] = link
    record(link.user_id, link.agent_id, link.name, "online", ip=link.ip)
    return previous


def bridge_user_links(links, uid):
    return [link for link in links.values() if link.user_id == uid]


def bridge_email_codes(db, uid):
    return bool(db.execute("SELECT email_codes FROM users WHERE id=?", (uid,)).fetchone()[0])


def bridge_rotate_key(db, uid, device, next_hash, links):
    if device["id"] in links:
        return "device_online"
    row = db.execute(*agent_key_write(uid, device, next_hash)).fetchone()
    return "changed" if row is None else "rotated"


def bridge_enroll_device(db, uid, name, security, now):
    key = security.new_token()
    aid = db.execute("INSERT INTO agents(user_id, name, key_hash, created) VALUES (?, ?, ?, ?)",
                     (uid, name, security.digest(key), now())).lastrowid
    return aid, key


def bridge_revoke_device(db, uid, aid):
    return db.execute("DELETE FROM agents WHERE id = ? AND user_id = ? RETURNING name", (aid, uid)).fetchone()


def bridge_replacement_losses(db, aid, now):
    return dict(db.execute(*agent_replacement_query(aid, now)).fetchone())


def bridge_install_command(digest, issued, origin, path, encrypt, quote):
    ticket = encrypt(json.dumps(["linux-install", digest, issued])).decode("ascii")
    url = quote(origin.rstrip("/") + path)
    return ('(f=$(mktemp) && trap \'rm -f -- "$f"\' EXIT && '
            f'printf \'%s\\n\' \'Authorization: Bearer {ticket}\' | curl -fsS -H @- -o "$f" {url} && sh "$f")')


def bridge_validate_install(db, header, now, lifetime, decrypt, email, locked):
    digest = agent_installer(header, now, lifetime, decrypt)
    row = db.execute("SELECT s.user_id FROM sessions s JOIN users u ON u.id=s.user_id"
                     " WHERE s.digest=? AND s.expires>? AND u.disabled=0", (digest, now)).fetchone()
    if row is None or not email(row["user_id"]) or locked(digest, "code"):
        raise ValueError


def cli_vision_setting(db):
    row = db.execute("SELECT vision_model FROM studio_android WHERE id=1").fetchone()
    return row[0] if row else None


def cli_authorize_request(db, link, turn, purpose, now, cli, projects):
    row = cli_active_turn(db, link, turn, now, cli.available)
    uid, pid = row["user_id"], row["project"]
    projects.agent(uid, link.agent_id, pid)
    if projects.role(uid, link.agent_id, pid) == "viewer":
        raise PermissionError
    config = cli.Config.model_validate_json(row["settings"])
    if not cli.gateway(config.api_url):
        raise PermissionError
    config.model = cli_resolve_model(config.model, link, uid, purpose, cli.vision)
    return config, row["token_enc"]


def cli_prepare_turn(db, args, settings, catalog, android, creation, callbacks):
    parse, gateway, error = callbacks
    vision = settings.pop("vision_model")
    settings.pop("token_set")
    if settings.pop("reenter", False):
        raise error(409, {"code": "studio_cli", "message": "Введите ключ Studio CLI заново"})
    config = parse(**settings)
    if not gateway(config.api_url):
        raise error(409, {"code": "studio_cli", "message": "Шлюз Studio CLI недоступен по правилам сервера"})
    cli_configure_turn(db, args, config.model_dump(exclude={"api_url"}), catalog, android, vision, creation)
