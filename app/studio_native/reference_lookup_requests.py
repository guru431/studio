"""Адреса инструментов, ограничения справочников и запросы к источникам."""
from .reference_chat import link_key
from .reference_mts import mts_lookup, mts_numbers, mts_method
from .reference_web_inputs import youtube_link


def web_destination(kind, value, known, hosts):
    if kind == "page":
        if known is not None:
            return known.get(link_key(value))
        return value.strip().split("#", 1)[0]
    if kind == "youtube" and known is not None:
        vid = youtube_link(value, hosts)
        if vid is not None and vid not in {youtube_link(url, hosts) for url in known.values()}:
            return None
    return value


def research_page(url, limit):
    if len(url) <= limit and url.startswith(("https://", "http://")):
        return url.strip().split("#", 1)[0]


def video_overview(data, url):
    import media_metadata
    from .reference_video_results import video_details
    return {**media_metadata.summary(data), **video_details(data, url)}


def youtube_command(program, vid):
    return [program, "--ignore-config", "--no-playlist", "--no-cache-dir"], f"https://www.youtube.com/watch?v={vid}"


def reference_limit(category, categories, limit, top):
    if not categories or category != "all" and category not in categories:
        return None
    if top.isascii() and top.isdigit() and len(top) <= 2 and int(top) > 0:
        return min(limit, int(top))
    return limit


def gutenberg_download(number):
    if number.isascii() and number.isdigit() and len(number) <= 8:
        return f"https://www.gutenberg.org/cache/epub/{number}/pg{number}-images.epub"


def mts_directory(action, query, codes):
    if action == "country":
        return mts_lookup(codes.COUNTRY_CODES, query, True)
    if action == "block-codes":
        return codes.BLOCK_CODES
    if action == "http":
        return mts_lookup(codes.HTTP_STATUS, query, False)
    if action == "codes":
        return codes.ERROR_CODES


def mts_headers(action, number):
    if action != "personal-status":
        return {}
    result = {"x-soap-action": "http://schemas.sitels.ru/FORIS/IL/JsonApi/IGetOperationsResultService%GetOperationResult"}
    if number.strip():
        result["X-MTS-MSISDN"] = mts_numbers(number.strip(), False, 1)[0]
    return result


def mts_requests(action, q, period):
    if action == "bulk":
        numbers = mts_numbers(q.number.strip(), False, 50)
        return numbers, [mts_method("balance", q.model_copy(update={"number": n}), period) for n in numbers]
    return [], [mts_method(action, q, period)]


def mts_credential(value):
    token = value.strip()
    if token and all("!" <= c <= "~" for c in token):
        return token


def rates_params(start, end, identifier):
    if identifier is None:
        when = end or start
        return {"date_req": when.strftime("%d/%m/%Y")} if when else None
    return {"date_req1": start.strftime("%d/%m/%Y"), "date_req2": end.strftime("%d/%m/%Y"), "VAL_NM_RQ": identifier}
