"""Эталон обработки фрагментов ответа, параметров круга и лимитов окна."""
import re

from .reference_chat import model_usage
from .reference_turn_text import TurnText
from .reference_generation import reported_params
from .reference_requests import sane_strings
from .reference_turn import spec_tokens


def thought_fragment(task, piece, now, limits, is_local):
    if task.thinking is False:
        task.stray += len(piece)
        if task.stray > limits.STRAY_MAX:
            return "loop", None
        if now - task.thought >= limits.THINK_EVERY_SEC:
            task.thought = now
            return "pulse", None
        return "skip", None
    if task.think_from is None:
        task.think_from = now
        if task.reasoning:
            piece = "\n\n" + piece
    if task.reasoning_cut:
        return "skip", None
    shown = piece[:limits.REASONING_MAX - len(task.reasoning)]
    action = "save"
    if len(shown) < len(piece):
        if task.conn is None or not is_local(task.conn, task.model):
            task.reasoning_cut = True
            shown += limits.REASONING_CUT
            action = "cut"
        else:
            action = "stop"
    if shown:
        if isinstance(task.reasoning, TurnText):
            task.reasoning.append(shown)
        else:
            task.reasoning += shown
    return action, shown


def stream_usage(chunk, params, usage):
    if params is not None and "applied_parameters" in chunk:
        params.update(reported_params(chunk["applied_parameters"]))
    if isinstance(chunk.get("usage"), dict):
        usage.update(model_usage(chunk["usage"]))
        return True
    return False


def accumulate_usage(prior, usage):
    for key, value in usage.items():
        prior[key] = prior.get(key, 0) + value


def reply_calls(calls, reply):
    tools = reply.get("tool_calls")
    for i, call in enumerate(tools if isinstance(tools, list) else ()):
        if isinstance(call, dict):
            cleaned = sane_strings(call)
            if isinstance(cleaned.get("function"), dict):
                cleaned["function"] = sane_strings(cleaned["function"])
            if not calls.extend([{**cleaned, "index": i}]):
                return False
    return True


def tool_refusal(text, builtin_only, rejected):
    lowered = text.lower()
    if builtin_only and ("tool" in lowered or any(marker in lowered for marker in rejected)):
        return "builtin"
    if re.search(r"(?:tools?|tool[_ ]choice).{0,40}(?:not supported|unsupported|not enabled|requires)"
                 r"|(?:does not|doesn't|cannot) support (?:tools?|function calling)"
                 r"|(?:not supported|unsupported).{0,20}(?:tools?|tool[_ ]choice)", lowered):
        return "unsupported"


def round_payload(params, model, messages, specs, thinking, mcp):
    payload = {**params, "model": model, "messages": messages, "stream": True}
    if specs:
        payload |= {"tools": specs, "tool_choice": "auto"}
    if mcp is not None:
        from .reference import estimate_tokens
        limit, spec_size, ratio, output = mcp
        available = limit - spec_size - estimate_tokens(messages, ratio)
        if available < 1:
            return None
        payload["max_tokens"] = min(available, output)
    if thinking is not None:
        payload["chat_template_kwargs"] = {"enable_thinking": thinking}
    return payload


def compact_budget(request, specs, params, ratio, limit, reserve, threshold):
    from .reference import estimate_tokens
    budget = limit - max(reserve, params.get("max_tokens", 0), params.get("max_completion_tokens", 0))
    target = int(budget * threshold)
    overhead = estimate_tokens(request[:1], ratio) + spec_tokens(specs, ratio)
    return budget, target, overhead, estimate_tokens(request[1:], ratio) + overhead


def offered_calls(specs, parsed):
    offered = {spec["function"]["name"] for spec in specs}
    return [call for call in parsed if call.name in offered]


def part_offers(web, mcp, confirm_hint, builtin, excluded):
    allowed = [spec for spec in mcp if (confirm_hint(spec["function"]["name"]) or {}).get("confirm") is None]
    return web + allowed + [spec for spec in builtin if spec["function"]["name"] not in excluded]


def result_images(ids, note):
    return {"role": "user", "content": [{"type": "text", "text": note},
                                        *({"type": "image_url", "media_id": i} for i in ids)]}


def model_vision(passport, model):
    if not isinstance(passport, dict) or not isinstance(passport.get("models"), list):
        return False
    return any(isinstance(m, dict) and m.get("id") == model and isinstance(m.get("caps"), list)
               and any(isinstance(c, dict) and c.get("name") == "vision" for c in m.get("caps") or ())
               for m in passport.get("models") or ())


def chat_done(status, reasoning_sec, metrics):
    return ({"status": status} | ({"reasoning_sec": reasoning_sec} if reasoning_sec is not None else {})
            | {"usage": None, "gen_ms": None, "total_ms": None} | (metrics or {}))


def windows_cache(cache, key, model, now, retry, ttl, rotating, sending):
    for old in [k for k, (at, lengths) in cache.items() if not 0 <= now - at < (retry if lengths is None else ttl)]:
        del cache[old]
    if key in cache:
        at, lengths = cache[key]
        if not rotating or (not sending and now - at < 5):
            return (False, None) if lengths is None else (True, lengths.get(model))


def no_tools_cache(cache, key, now, ttl, maximum):
    for expired in [k for k, at in cache.items() if now - at >= ttl]:
        del cache[expired]
    if key not in cache and len(cache) >= maximum:
        del cache[next(iter(cache))]
    cache[key] = now
