"""Изменение подключения. Проверки адреса и роли выполняются до транзакции."""
from .reference_connection_rules import connection_flags
from .reference_connection_state import connection_patch_values
from .reference_provider_store import provider_credentials
from .reference_section_edits import connection_reachable


def provider_new(user_id, body, checks, routes):
    check_name, check_token, check_sections, check_base_url, admin_controls, _bad = checks
    _check_shared, _check_s06, _check_cleaner, _check_via_cleaner = routes
    name, secret = check_name(body.name), check_token(body.token)
    if body.local_models and not admin_controls(user_id):
        raise _bad("local_models", "только администратор может объявить подключение локальным", status=403)
    wanted = check_sections(body.kind, body.sections, body.s06)
    base_url = check_base_url(body.kind, body.base_url)
    _check_shared(user_id, base_url, body.cleaner)
    if body.s06:
        _check_s06(body.kind, base_url, body.cleaner)
    if body.cleaner:
        _check_cleaner(body.kind, base_url, wanted)
    if body.via_cleaner:
        _check_via_cleaner(body.kind, base_url, body.cleaner, body.s06, wanted)
    return name, secret, base_url, wanted


def provider_patch(conn, body, checks, routes, server_only, Connection, policy):
    user_id = conn.user_id
    check_name, _, check_sections, check_base_url, admin_controls, _bad = checks
    _check_shared, _check_s06, _check_cleaner, _check_via_cleaner = routes
    allowed, cleaner_route, _address, encrypt = policy
    sent = body.model_fields_set
    changes = {}
    if "name" in sent and body.name is not None:
        changes["name"] = check_name(body.name)
    kind, base_url, wanted, s06, kept = connection_patch_values(conn, body)
    chosen = check_sections(kind, wanted, s06)                      # разделы — против вида всегда
    # Прежний адрес могли убрать из списка. Это не мешает сменить имя подключения.
    changes["base_url"] = conn.base_url if kept else check_base_url(kind, base_url)
    cleaner, via, check_s06, check_cleaner, check_via = connection_flags(conn, body, kind, base_url, chosen, kept)
    if check_s06:
        _check_s06(kind, changes["base_url"], cleaner)
    changes["s06"] = int(s06)
    if body.local_models is not None:
        if body.local_models != conn.local_models and not admin_controls(user_id):
            raise _bad("local_models", "только администратор может объявить подключение локальным", status=403)
        changes["local_models"] = int(body.local_models)
    if check_cleaner:
        _check_cleaner(kind, changes["base_url"], chosen)
    changes["cleaner"] = int(cleaner)
    if body.via_cleaner is not None and cleaner_route.forced() and cleaner_route.is_external(conn):
        raise _bad("via_cleaner", "администратор требует Cleaner для внешних моделей: переключатель заблокирован")
    changes["kind"] = kind
    proxied = allowed(changes["base_url"])
    if check_via:     # прежнее включённое не перепроверяется: адрес мог стать внутренним
        _check_via_cleaner(kind, changes["base_url"], cleaner, s06, chosen)
    changes["via_cleaner"] = int(via)
    if not kept or cleaner or body.token is not None:
        _check_shared(user_id, changes["base_url"], cleaner)
    after = Connection(conn.id, conn.user_id, conn.name, kind, changes["base_url"], frozenset(chosen), proxied,
                       cleaner=cleaner, s06=s06, shared=conn.shared, via_cleaner=via)
    reachable = proxied or cleaner_route.routes(after)          # через Cleaner — серверные разделы чата и перевода открыты
    if not connection_reachable(reachable, chosen, conn.sections, kept, server_only):
        raise _bad("server", "адрес вне списка разрешённых — уберите подключение из разделов, кроме чата,"
                             " или попросите администратора внести адрес")
    # Сравниваем именно список, а не conn.proxied: переключатель Cleaner ключ не меняет.
    address = allowed(conn.base_url), _address(after.base_url) == _address(conn.base_url), kept
    reset_facts = provider_credentials(conn, after, body, changes, address,
                                            encrypt, admin_controls)
    if reset_facts is None:
        raise _bad("token", "новый адрес — введите токен заново")
    return changes, chosen, reset_facts
