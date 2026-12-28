"""Выбор выхода и пакет обмена с посредником. Секреты расшифровывает сервер."""
from .reference_agent_json import json_encode
from .reference_downloads import job_metadata
from .reference_media_broker import proxy_address
from .reference_media_retry import broker_target, broker_services, broker_counts


def media_cache_policy(cache, path, job):
    if not job:
        return {}
    metadata = job_metadata(job)
    if len(cache) >= 256 and path not in cache:
        del cache[next(iter(cache))]
    cache[path] = metadata
    return metadata


def broker_settings(environment):
    def setting(key):
        return environment.get("STUDIO_MEDIA_" + key, "").strip()

    return {"remote": setting("TRANSCODE_URL"), "remote_key": setting("TRANSCODE_KEY"),
            "asr": setting("ASR_URL"), "asr_key": setting("ASR_KEY"), "asr_pin": setting("ASR_PIN")}


def broker_service_policy(job, settings):
    endpoints, service = broker_services(job, settings)
    allowed = set()
    for url in filter(None, endpoints):
        _, host, port = broker_target(url, None)
        allowed.add((host, port))
    return allowed, "", service


def broker_proxy_config(row, environment, unseal, proxy):
    relay = environment.get("STUDIO_MEDIA_DOWNLOAD_PROXY_RELAY", "").strip()
    if row is not None:
        url = unseal(row["value"])
        return proxy(url, False, relay) if url else None
    url = environment.get("STUDIO_MEDIA_DOWNLOAD_PROXY", "").strip()
    return proxy(url, True, relay) if proxy_address(url) else None


def broker_admission(identity, allowed, policy, count):
    name = identity.decode("ascii")
    mode, token = name[0], name[1:]
    if mode == "A" and allowed is not None:
        return token, b"1" if allowed(token) else b"0", None
    hosts, proxy, service = policy(token)
    if mode == "C":
        return token, json_encode(broker_counts(service)).encode("ascii"), None
    if mode not in ("P", "S"):
        raise ValueError("mode")
    if count >= 48:
        return token, b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", None
    return token, None, (mode, hosts, proxy, service)


def broker_worker_packet(mode, name, data):
    return mode + name.encode("ascii") + data


def broker_proxy_steps(first, auth, connect):
    if connect is None:
        return [(first, 8, b"\x00\x5a", "SOCKS4 proxy")]
    steps = [(first, 2, b"\x05" + first[-1:], "SOCKS5 proxy")]
    if auth is not None:
        steps.append((auth, 2, b"\x01\x00", "SOCKS5 credentials"))
    return steps


def broker_http_ok(reply):
    return reply.startswith((b"HTTP/1.1 200 ", b"HTTP/1.0 200 "))


def broker_tunnel_tasks(tunnels, token):
    return [task for task, job in tunnels.items() if job == token]
