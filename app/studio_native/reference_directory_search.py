"""Инструменты поиска, файлы субтитров и справочные службы."""
import json

from .reference_catalogue_routes import catalogue_response, catalogue_selection
from .reference_catalogues import catalogue_books, catalogue_merge, catalogue_torrents
from .reference_chat import video_transcript
from .reference_directory_replies import catalogue_channel, reference_rates
from .reference_directory_requests import reference_http
from .reference_lookup_requests import mts_credential, mts_requests, research_page, video_overview, youtube_command
from .reference_reader import subtitle_request
from .reference_video_results import playlist_view, timed_track, youtube_result
from .reference_web_inputs import youtube_link
from .reference_web_requests import catalogue_search
from .reference_web_responses import (catalogue_download_request, catalogue_payload, exa_response,
                                      web_cached_page, web_limits, youtube_metadata)


def web_available(connection, mcp, allowed, kinds):
    if not (mcp or (connection is not None and connection.proxied)) or not allowed(connection):
        return []
    return list(kinds)


def web_exa_configured(db, uid):
    row = db.execute("SELECT exa_key IS NOT NULL FROM users WHERE id = ?", (uid,)).fetchone()
    return bool(row and row[0])


def web_exa_credential(db, uid, decrypt):
    row = db.execute("SELECT exa_key FROM users WHERE id = ?", (uid,)).fetchone()
    if row is not None and row[0] is not None:
        return decrypt(row[0])


def web_exa_result(response, bad_key, error):
    failure, data = exa_response(response.content, response.status_code, bad_key)
    if failure:
        raise error(failure)
    return data


def web_cache_request(url, key, cache, limit):
    saved = web_cached_page(url, cache, None, limit)
    if saved is not None:
        return saved, None
    return None, key() if callable(key) else key


def web_research_source(row, limit, active, error):
    if active is not None and not active():
        raise error("Интернет выключен")
    return research_page(row["url"], limit)


def web_search_choice(args, kinds, maximum, preferred, key, active, error):
    if active is not None and not active():
        raise error("Интернет выключен")
    count = web_limits(args, True, kinds, maximum, error)
    return count, (key() if callable(key) else key) if preferred is None else None


def web_video_request(url, hosts, program, error):
    vid = youtube_link(url, hosts)
    if vid is None:
        raise error("это не адрес ролика YouTube")
    return vid, *youtube_command(program, vid)


def web_video_playlist(raw, error):
    return playlist_view(youtube_metadata(raw, True, error))


def web_video_track(raw, error, options, language, base, prefix, canon):
    info_only, timed, fallback = options
    info = youtube_metadata(raw, False, error)
    if info_only:
        return video_overview(info, canon), None
    try:
        track = subtitle_request(info, language, fallback, timed, base, prefix, canon)
    except ValueError as exc:
        raise error(str(exc)) from None
    if track is None:
        return {"missing_track": True}, None
    return None, (info, *track)


def web_video_subtitles(path, info, identity, auto, format, limits, error):
    vid, canon, key = identity
    with open(path, "rb") as file:
        data = file.read((8 << 20) + 1 if format is not None else -1)
    if format is not None and len(data) > 8 << 20:
        raise error("слишком большая дорожка субтитров")
    text = data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    transcript = video_transcript(text, limits[0])
    if format is not None:
        return timed_track(info, key, auto, transcript, format(text, vtt=True))
    return youtube_result(info, vid, canon, key, transcript, limits[1])


def catalogue_connection(source, route, cookie, download, payload, providers):
    env, origin, file_route = providers
    key = env["STUDIO_JACKETT_KEY"] if source == "jackett" else None
    method, options = catalogue_channel(source, route, cookie, download, key, *payload)
    url = file_route(source, route) if download else origin(source) + route
    return method, url, options


def catalogue_book_request(source, query, fmt, uid, origin, account):
    base = origin(source)
    route, options = catalogue_search(source, query, fmt)
    if source == "zlib":
        options["cookie"] = account(uid)
    return base, route, options


def catalogue_book_rows(source, fmt, base, raw, cookie):
    items, user = catalogue_payload(source, raw)
    profile = source == "zlib" and bool(cookie) and "downloads_limit" not in user
    return catalogue_books(source, fmt, base, items, bool(cookie)), user, profile


def catalogue_profile(raw):
    return json.loads(raw).get("user") or {}


def catalogue_torrent_rows(name, category, kinds, raw):
    return catalogue_torrents(name, category, kinds, json.loads(raw)["Results"])


def catalogue_results(uid, sources, found, limit, remember):
    rows, missing, quota = catalogue_merge(sources, found, limit)
    return catalogue_response(rows, remember(uid, rows), missing, quota)


def catalogue_book_selection(uid, rows, number, formats, origin, account):
    source, key, fmt = catalogue_selection(rows, number, formats, origin)
    lookup = catalogue_download_request(source, key, account(uid) if source == "zlib" else None)
    return source, key, fmt, lookup


def reference_transport(url, auth, payload, parse, connection):
    host = parse(url).host if auth is None else ""
    service, method, options = reference_http(host, auth is not None, *payload)
    if auth is not None:
        options.update(conn=connection(id="mts"), auth=auth)
    return service, method, options


def reference_rate_series(raw, query, parse, error):
    problem, result, requests = reference_rates(parse(raw), query)
    if problem:
        error(problem)
    return result, requests or []


def reference_phone_requests(action, query, base, checks):
    period, allowed, error = checks
    try:
        numbers, requests = mts_requests(action, query, period)
    except ValueError as exc:
        error(str(exc))
    if not allowed(base + requests[0][0]):
        error("Администратору нужно разрешить api.mts.ru", 403)
    token = mts_credential(query.token.get_secret_value() if query.token else "")
    if token is None:
        error("Нужен токен МТС Бизнес API")
    return numbers, requests, "Bearer " + token
