"""Шаблоны страниц, статика и общие поля HTTP."""
import base64
import hashlib
import html
import re


def static_version(entries):
    digest = hashlib.sha256()
    for path, data in entries:
        digest.update(path.encode() + b"\0" + data)
    return digest.hexdigest()[:12]


def import_hash(imports):
    return base64.b64encode(hashlib.sha256(imports.encode()).digest()).decode("ascii")


def static_entry(raw, mime):
    return raw, mime or 'application/octet-stream', '"' + hashlib.sha256(raw).hexdigest() + '"'


def static_reply(assets, path, scope):
    if scope["method"] not in ("GET", "HEAD"):
        raise ValueError(405)
    asset = assets.get(path.replace("\\", "/"))
    if asset is None:
        raise ValueError(404)
    raw, mime, etag = asset
    headers = {"ETag": etag, "Cache-Control": "public, max-age=31536000, immutable"}
    if dict(scope.get("headers", [])).get(b"if-none-match") == etag.encode("ascii"):
        return 304, b"", None, headers
    headers["Content-Length"] = str(len(raw))
    return 200, raw if scope["method"] == "GET" else b"", mime, headers


def static_cache(path, query_version, status, version, versioned):
    if query_version or path.startswith(f"/static/v/{version}/"):
        return versioned if status in (200, 304) else "no-store"
    return "no-cache"


def render_page(template, offline, version, error, imports, preloads):
    template = template.replace("{{v}}", version)
    if not offline:
        template = re.sub(r'((?:src|href)=")/static/(?!v/)', lambda m: m[1] + f'/static/v/{version}/', template)
    return (template.replace("{{error}}", html.escape(error)).replace("{{imports}}", imports)
            .replace("{{preloads}}", preloads))


def page_field(template, field, value):
    return template.replace(field, html.escape(value))


def login_target(value, sections, maximum, login_next, resume):
    if value == login_next:
        return resume
    pattern = (r"#/(?:" + "|".join(sections) + r")"
               r"(?:/[A-Za-z0-9_-]{1,64}){0,4}(?:\?[A-Za-z0-9_=&.-]{1,256})?")
    return "/" + value if len(value) <= maximum and re.fullmatch(pattern, value) else "/"


def device_class(user_agent):
    if not user_agent:
        return None
    return "phone" if re.search(r"Mobi|Android|iPhone|iPad|iPod", user_agent, re.I) else "computer"


def forwarded_ip(values, fallback):
    forwarded = values[-1].rsplit(",", 1)[-1].strip() if values else ""
    return forwarded or fallback


def request_origin(primary, alternate, managed, host):
    primary = primary.rstrip("/")
    if not alternate and not managed:
        return primary
    target = "https://" + host.lower()
    return next((origin for origin in (primary, alternate, managed) if origin.lower() == target), None)


def invalid_request(errors, bad_email, email, attachments):
    if any(isinstance((e.get("ctx") or {}).get("error"), bad_email) for e in errors):
        return {"detail": {"code": "email", "message": email}}
    if any(e.get("type") == "too_long" and tuple(e.get("loc", ()))[-1:] == ("attachment_ids",) for e in errors):
        return {"detail": {"code": "attachments", "message": attachments}}
    return {"detail": {"code": "invalid", "message": "неверные данные запроса"}}
