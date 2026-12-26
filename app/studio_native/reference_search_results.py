"""Разбор ответов поставщиков поиска без сети."""
from urllib.parse import urlsplit


def exa_error(data, status, bad_key):
    tag = data.get("tag") if isinstance(data, dict) else None
    tag = tag if isinstance(tag, str) else ""
    if tag.endswith("_BUDGET_EXCEEDED"):             # API_KEY_… и TEAM_…: предел расходов, а не баланс
        return "Exa: исчерпан лимит расходов ключа — см. dashboard.exa.ai"
    if tag in ("NO_CONTENT_FOUND", "FETCH_DOCUMENT_ERROR"):
        return "страница не прочиталась"
    if tag == "ROBOTS_FILTER_FAILED":
        return "сайт запрещает чтение (robots.txt)"
    if status == 401:
        return bad_key
    if status == 402:                         # NO_MORE_CREDITS
        return "Exa: баланс исчерпан (бесплатный обновится 1-го числа)"
    if status == 429:
        return "Exa: слишком часто — попробуйте позже"
    return f"Exa ответил {status}"


def _url(url, maximum):
    if not isinstance(url, str) or len(url) > maximum or any(c.isspace() for c in url):
        return False
    try:
        target = urlsplit(url)
    except ValueError:
        return False
    return target.scheme in ("https", "http") and bool(target.hostname) and target.username is None


def exa_results(query, data, limit, maximum=2048):
    results, blocks = [], []
    rows = data.get("results") if isinstance(data, dict) else None
    for res in rows[:limit] if isinstance(rows, list) else ():
        if not isinstance(res, dict) or not _url(res.get("url"), maximum):
            continue
        n = len(results) + 1
        title = res["title"] if isinstance(res.get("title"), str) else ""
        url = res["url"]
        published = res["publishedDate"][:10] if isinstance(res.get("publishedDate"), str) else ""
        results.append({"title": title, "url": url, "published": published})
        lines = [f"{n}. {title or url}", url]
        if published:
            lines.append(published)
        if isinstance(res.get("highlights"), list):
            lines += [h.strip() for h in res["highlights"] if isinstance(h, str) and h.strip()]
        blocks.append("\n".join(lines))
    text = "\n\n".join(blocks) if blocks else "Поиск ничего не нашёл."
    return {"kind": "search", "query": query, "results": results, "text": text}


def exa_page(data, url, limit, cut):
    if not isinstance(data, dict):
        raise ValueError("страница не прочиталась")
    statuses = data.get('statuses')
    if statuses is not None and (not isinstance(statuses, list) or any(not isinstance(row, dict) for row in statuses)):
        raise ValueError('страница не прочиталась')
    status = (statuses or [{}])[0]
    if status.get("status") == "error":
        error = status.get('error')
        tag = (error.get('tag') if isinstance(error, dict) else None) or '?'
        raise ValueError("страница не найдена" if tag == "CRAWL_NOT_FOUND" else f"страница не прочиталась ({tag})")
    results = data.get("results")
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        raise ValueError("страница не прочиталась")
    row = results[0]
    title = row["title"] if isinstance(row.get("title"), str) else ""
    text = row["text"] if isinstance(row.get("text"), str) else ""
    if len(text) >= limit:                    # Exa резал по maxCharacters (или не резал вовсе)
        text = text[:limit] + cut
    return {"kind": "page", "url": url, "title": title, "text": f"{title}\n{url}\n\n{text}"}


def direct_page(url, title, text, limit, cut):
    if len(text) > limit:
        text = text[:limit] + cut
    return {"kind": "page", "provider": "direct", "url": url, "title": title, "text": f"{title}\n{url}\n\n{text}"}


def ddgs_step(query, data, limit, maximum) -> dict | None:
    rows = data.get("results") if isinstance(data, dict) and data.get("provider") == "ddgs" else None
    if not isinstance(rows, list):
        return None
    results, blocks = [], []
    for row in rows[:limit]:
        url = row.get("url") if isinstance(row, dict) else None
        if not _url(url, maximum):
            continue
        title = row.get("title")
        title = title[:300] if isinstance(title, str) else ""
        snippet = row.get("snippet")
        snippet = snippet[:1200] if isinstance(snippet, str) else ""
        results.append({"title": title, "url": url, "published": ""})
        blocks.append(f"{len(results)}. {title or url}\n{url}\n{snippet}")
    if results:
        return {"kind": "search", "provider": "ddgs", "query": query, "results": results, "text": "\n\n".join(blocks)}
    return None
