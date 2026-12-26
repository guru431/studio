"""Подготовка проб, ответ и обновление паспорта подключения."""
import re

from .reference_models import with_probes


def passport_view(checked, source, profile, routes, models, probes):
    return {"checked": checked, "source": source, "profile": profile, "routes": routes,
            "models": with_probes(models, probes), "probes": probes}


def passport_probe(base, source, profile, fresh):
    base = base or {"checked": None, "source": source, "profile": profile, "routes": [], "models": [], "probes": {}}
    probes = {**(base.get("probes") or {}), **fresh}
    return base | {"probes": probes, "models": with_probes(base["models"], probes)}


def probe_request(params, model, text, tokens):
    params = {k: v for k, v in params.items() if k not in ("max_tokens", "max_completion_tokens")}
    body = {"model": model, "messages": [{"role": "user", "content": text}], **params,
            "max_tokens": tokens, "stream": False}
    return params, body


def retry_probe(error, body, tokens):
    error = error if isinstance(error, dict) else {}
    reason = str(error.get('message') or '')
    replace_parameter = (error.get('code') == 'unsupported_parameter' and error.get('param') == 'max_tokens'
                         or re.search(r"unsupported parameter:\s*['\"]?max_tokens\b", reason, re.IGNORECASE)
                         or 'max_tokens' in reason and 'max_completion_tokens' in reason)
    if replace_parameter:
        return {k: v for k, v in body.items() if k != "max_tokens"} | {"max_completion_tokens": tokens}


def probe_snapshot(probes, now):
    return {m: p.model_dump() | {"at": now(), "source": "browser"} for m, p in (probes or {}).items()}
