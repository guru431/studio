"""Studio CLI, общие настройки, привязка хода, лимиты входящего потока."""
from .reference_agent_exchange import cli_delivery
from .reference_agent_json import json_decode
from .reference_cli_session import cli_bind_profile, cli_probe_result, cli_settings, cli_target_model
from .reference_tool_models import cli_probe_content
from .reference_workspace_actions import cli_turn_end, cli_turn_open


def cli_admin_view(db, defaults, decrypt, invalid, vision):
    row = db.execute("SELECT enabled, settings, token_enc FROM studio_cli").fetchone()
    if row is None:
        return {**defaults().model_dump(), "token_set": False}
    has_token, reenter = bool(row["token_enc"]), False
    if has_token:
        try:
            decrypt(row["token_enc"])
        except invalid:
            reenter = True
    return cli_settings(row["settings"], bool(row["enabled"]), has_token, reenter, vision())


def cli_save_profile(db, config, encrypted, group_key):
    previous = db.execute("SELECT settings, token_enc FROM studio_cli").fetchone()
    same = previous and json_decode(previous[0])["api_url"] == config.api_url
    if encrypted is None and same:
        encrypted = previous[1]
    if config.enabled and not encrypted:
        return False
    db.execute("INSERT OR REPLACE INTO studio_cli(id, enabled, group_id, settings, token_enc)"
               " VALUES(1, ?, (SELECT id FROM access_groups WHERE system_key=?), ?, ?)",
               (config.enabled, group_key, config.model_dump_json(exclude={"enabled", "vision_model"}), encrypted))
    db.execute("INSERT OR REPLACE INTO studio_android(id,vision_model) VALUES(1, ?)", (config.vision_model,))
    db.execute("DELETE FROM studio_android_checks")
    if not config.enabled or not same:
        db.execute("DELETE FROM studio_cli_turns")
    return True


def cli_access(db, uid, owner, group_key):
    def allowed(user_id):
        return db.execute(
            "SELECT 1 FROM users u JOIN studio_cli c ON c.enabled=1 WHERE u.id=? AND NOT u.disabled"
            " AND (u.is_admin OR EXISTS (SELECT 1 FROM access_groups g JOIN access_group_members m ON m.group_id=g.id"
            " WHERE g.system_key=? AND m.user_id=u.id))", (user_id, group_key)).fetchone() is not None

    return allowed(uid) and (uid == owner or allowed(owner))


def cli_configure_turn(db, args, data, catalog, android, vision, creation):
    cli_bind_profile(args, data, *catalog, android, vision)
    if creation is not None:
        uid, aid, token, now = creation
        for query in cli_turn_open(uid, aid, args, token(16), now()):
            db.execute(*query)


def cli_close_turn(db, aid, turn, completed, now):
    for query in cli_turn_end(aid, turn, completed, now):
        db.execute(*query)


def cli_active_turn(db, link, turn, now, available):
    row = db.execute(
        "SELECT t.user_id, t.project, c.settings, c.token_enc FROM studio_cli_turns t"
        " JOIN agents a ON a.id=t.agent_id JOIN users u ON u.id=a.user_id JOIN studio_cli c ON c.enabled=1"
        " WHERE t.agent_id=? AND t.turn=? AND t.created>? AND a.key_hash=? AND NOT u.disabled",
        (link.agent_id, turn, now - 86400, link.key_hash)).fetchone()
    if not row or not available(row["user_id"], link.user_id):
        raise PermissionError
    return row


def cli_resolve_model(model, link, uid, purpose, vision):
    android = bool(getattr(link, "hello", {}).get("android_v1"))
    owner = uid == link.user_id
    target = vision() if android and owner and purpose == "vision" else None
    return cli_target_model(model, android, owner, purpose, target)


def cli_probe_target(db, kind, parse, read_vision, gateway):
    row = db.execute("SELECT settings, token_enc FROM studio_cli").fetchone()
    config = parse(row["settings"])
    vision = read_vision() if kind == "vision" else None
    if kind == "vision" and not vision:
        return None
    model = vision if vision and vision != "main" else config.model
    if not gateway(config.api_url):
        return None
    return row, config, vision, model, min(30, config.timeout_ms / 1000)


def cli_check_probe(db, response, kind, target, read_vision):
    row, config, vision, model, _ = target
    status = response.status_code
    content = cli_probe_content(status, json_decode(response.content) if status == 200 else None)
    changed = not isinstance(content, str) and (
        db.execute("SELECT settings, token_enc FROM studio_cli").fetchone() != row
        or kind == "vision" and read_vision() != vision)
    return cli_probe_result(content, kind, changed, model, config.context)


def cli_relay_close(pending, discarding, replies):
    for request in pending.values():
        request.task.cancel()
    discarding.clear()
    for task in replies:
        task.cancel()


def cli_relay_finish(relay, rid, buffered):
    request = relay.pending.pop(rid)
    relay.size -= request.size
    return buffered - request.size


def cli_relay_receive(relay, frame, buffered, budget, limits):
    link_max, process_max = budget
    free = min(link_max - relay.size, process_max - buffered)
    delivery = cli_delivery(frame, relay.pending, relay.discarding, free, limits, relay._start)
    if delivery is None:
        return buffered, None
    rid, action, size = delivery
    if action == "accept":
        relay.size += size
        buffered += size
    elif action != "cancel":
        return buffered, (rid, action)
    return buffered, None
