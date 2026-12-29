"""Обработка заголовков и текстов публичных страниц, выбор поиска и проверка результата yt-dlp."""
from .reference_directory_search import web_video_subtitles
from .reference_search_results import ddgs_step
from .reference_web_inputs import page_content_type
from .reference_web_responses import web_content, web_redirect
from .reference_worker import extraction_error


def web_page_response(url, response, redirects, torrent):
    redirect = web_redirect(url, response.status_code, response.headers, redirects)
    if redirect is not None:
        return redirect, None
    response.raise_for_status()
    kind = page_content_type(response.headers.get("content-type", ""),
                             response.headers.get("content-encoding", "identity"), torrent)
    return None, kind


def web_page_document(raw, kind, encoding, ignored, documents):
    if kind == "application/pdf":
        try:
            title, text = "", documents.extract("source.pdf", raw)
        except documents.DocumentError:
            raise ValueError("pdf") from None
    else:
        title, text = web_content(raw, kind, encoding, ignored)
    if not text.strip():
        raise ValueError("empty")
    return title, text


def web_search_fallback(query, data, limit, maximum, primary, active):
    preferred = ddgs_step(query, data, limit, maximum)
    retry = preferred is None and primary is not None and (active is None or active())
    return preferred, retry


def web_video_retry(outcome):
    return bool(outcome[0] and extraction_error(outcome[2].decode("utf-8", "replace")))


def web_video_result(path, outcome, info, identity, auto, formatter, handlers):
    limits, words, error = handlers
    if outcome[0] != 0 or not path.is_file():
        raise error(words(outcome[2]))
    return web_video_subtitles(path, info, identity, auto, formatter, limits, error)


def web_video_cleanup(folder, name):
    if len(name) != 32 or any(c not in "0123456789abcdef" for c in name):
        raise ValueError("temporary prefix")
    for path in folder.glob(name + ".*"):
        path.unlink(missing_ok=True)
