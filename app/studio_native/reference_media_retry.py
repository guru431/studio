"""Проверки параметров скачивания и правила перехода между попытками."""
from urllib.parse import urlsplit

from .reference_media import download_ranges
from .reference_media_broker import download_url, download_proxy


def download_urls(urls):
    for url in urls:
        download_url(url)
    return list(dict.fromkeys(urls))


def download_options(options):
    if options.metadata_only and (len(options.urls) != 1 or options.cookies or options.saved_cookies or options.translate):
        raise ValueError("metadata")
    if options.saved_cookies and (options.cookies or any(download_url(url).hostname not in {
            "youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "music.youtube.com"} for url in options.urls)):
        raise ValueError("saved cookies")
    download_ranges(options.playlist_items, options.playlist_start, options.playlist_end, options.trim_start, options.trim_end)
    if options.proxy == "custom":
        download_proxy(options.proxy_url)
    elif options.proxy_url:
        raise ValueError("proxy")


def broker_target(raw, scheme):
    parts = urlsplit(raw if scheme is None else f"{scheme}://{raw}")
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None or parts.fragment:
        raise ValueError("target")
    host = parts.hostname.encode("idna").decode("ascii")
    if any(c.isspace() or c in "/\\%?#" for c in host):
        raise ValueError("host")
    port = parts.port
    if port == 0:
        raise ValueError("port")
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    return parts, host, port


def broker_endpoint(url):
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https", "socks4", "socks4a", "socks5", "socks5h") or not parts.hostname:
        raise ValueError("proxy")
    default_port = {"http": 80, "https": 443}.get(parts.scheme, 1080)
    port_of_proxy = parts.port if parts.port is not None else default_port
    if not port_of_proxy:
        raise ValueError("proxy port")
    return parts, port_of_proxy


def broker_route(job, status):
    mode = job["download"]["proxy"]
    if job["download"].get("fallback_routes") and status.get("route") in ("configured", "direct"):
        mode = status["route"]
    return mode


def broker_services(job, settings):
    edit = job.get("edit") or {}
    if edit.get("asr"):
        endpoints = settings["asr"].split()
        service = {key: settings[key] for key in ("asr", "asr_key", "asr_pin")}
    elif edit.get("remote"):
        endpoints = [settings["remote"]]
        service = {key: settings[key] for key in ("remote", "remote_key")}
    else:
        endpoints, service = [], {}
    return endpoints, service


def broker_counts(service):
    return {kind: len(service[kind].split()) for kind in ("asr", "remote") if service.get(kind)}


def media_admission(active, owners, uid):
    return len(active) >= 8 or sum(owner == uid for owner in owners) >= 3


def worker_disposition(reason, status, cancelled, failed, download):
    if cancelled:
        reason = "cancelled"
    elif status.get("reason") in {"quota", "space"}:
        reason = status["reason"]
    keep = bool((reason or failed) and download and reason not in ("space", "quota"))
    return reason, keep


def worker_cleanup(state, startup, age, lifetime, purge, cancelled):
    if purge:
        return "purge"
    if startup and state == "running":
        return "restart"
    if age > lifetime:
        return "purge"
    if cancelled and state in {"queued", "uploading", "cancelled"} and age > 10:
        return "cancel"


class DownloadAttempts:
    """Обновление инструмента, личные cookies, затем запасные способы подключения."""

    def __init__(self, options):
        self.refresh = True
        self.cookies = bool(options.get("saved_cookies"))
        self.routes = [route for route in ("configured", "direct") if route != options.get("proxy")
                       and options.get("fallback_routes")]
        self.routing = False

    def retry(self, code, reason, login, error):
        if reason:
            return None
        if self.refresh:
            self.refresh = False
            if code and error == "extractor":
                return "refresh"
        if self.cookies:
            self.cookies = False
            if login:
                return "cookies"
        if code and self.routes and (self.routing or error != "extractor"):
            self.routing = True
            return self.routes.pop(0)
        return None
