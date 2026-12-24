"""Параметры провайдера и фрагменты потока для сверки с Rust."""
import re

DEFAULT_MODES = {"thinking_token_budget": ("automatic", "unlimited"), "reasoning_effort": ("template",)}
OPENAI_TOGGLE = re.compile(r"gpt-5\.(?:1|2|4|5)(?:-\d{4}-\d{2}-\d{2})?$")
ALWAYS_THINKS = re.compile(r"^(?:gpt-6|o[134](?:-|$)|gemini-[34]|glm-5\.3|kimi-k2\.7-code|gpt-5\.[0-9]+-pro)")


def profile_params(saved, provider):
    out = {k: saved[k] for k in ("temperature", "top_p", "presence_penalty") if k in saved}
    if "max_tokens" in saved:
        out["max_completion_tokens" if provider == "openai" else "max_tokens"] = saved["max_tokens"]
    if "top_k" in saved and provider != "openai":
        out["top_k"] = saved["top_k"]
    return out


def thinking_mode(model, host, profile, s06, local):
    if s06 and model.lower() in ("qwen-flash-next", "qwen-27b", "qwen-27b-fast"):
        return "template"
    if local:
        return "template"
    model = model.rsplit("/", 1)[-1].lower()
    if ALWAYS_THINKS.search(model):
        return ""
    if profile == "openrouter" and model.startswith(("gpt-5.", "deepseek-", "qwen", "gemini-2.5", "kimi-k2.5")):
        return "router"
    if profile == "openai" and OPENAI_TOGGLE.fullmatch(model):
        return "effort"
    if host == "api.deepseek.com" and model.startswith("deepseek-"):
        return "native"
    if host in ("api.moonshot.ai", "api.moonshot.cn") and model.startswith(("kimi-k2.5", "kimi-k2.6")):
        return "native"
    if host == "generativelanguage.googleapis.com" and model.startswith("gemini-2.5-flash"):
        return "effort"
    if profile in ("srvllm", "s06") and model.startswith(("ocg-deepseek-v4", "deepseek-v4", "deepseek-flash")):
        return "deepseek_effort"
    return ""


def thinking_params(mode: str, enabled: bool, level: "str | None") -> dict:
    if mode == "template":
        return {"chat_template_kwargs": {"enable_thinking": enabled}}
    if mode == "native":
        return {"thinking": {"type": "enabled" if enabled else "disabled"}}
    if mode == "router":
        return {"reasoning": {"effort": level or "medium" if enabled else "none"}}
    if mode == "effort":
        return {"reasoning_effort": level or "medium" if enabled else "none"}
    if mode == "deepseek_effort":
        return {"reasoning_effort": ("low" if level == "low" else "high") if enabled else "none"}
    return {}


def rejected_param(text, params, markers):
    lowered = text.lower()
    if any(marker in lowered for marker in markers):
        return next((name for name in params if name in lowered), None)


def reported_params(raw):
    """Retain only well-typed parameter values explicitly reported by a provider."""
    from chat_sampling import ReportedParams
    if not isinstance(raw, dict):
        return {}
    values = {}
    for key in ReportedParams.model_fields.keys() & raw.keys():
        try:
            values.update(ReportedParams.model_validate({key: raw[key]}).model_dump(exclude_none=True))
        except ValueError:
            continue
    return values


def sampling_catalog(raw):
    from chat_sampling import ReportedParams
    if not isinstance(raw, dict):
        return {}
    fields = {}
    for key in ReportedParams.model_fields.keys() & raw.keys():
        spec = raw[key]
        if isinstance(spec, dict) and (type(spec.get("supported")) is bool or spec.get("supported") is None):
            supported = spec.get("supported")
            default = reported_params({key: spec.get("default")}).get(key) if supported is not False else None
            fields[key] = {"supported": supported, "default": default}
            mode = spec.get("default_mode")
            if default is None and supported is True and mode in DEFAULT_MODES.get(key, ()):
                fields[key]["default_mode"] = mode
    return fields


def stream_choices(chunk):
    choices = []
    rows = chunk.get("choices")
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, dict):
            continue
        delta = row.get("delta") if isinstance(row.get("delta"), dict) else {}
        def text(value):
            return value if isinstance(value, str) and value else None
        thought = text(delta.get("reasoning_content")) or text(delta.get("reasoning"))
        choices.append((thought, text(delta.get("content")), delta.get("tool_calls"), text(row.get("finish_reason"))))
    return choices


class ToolCalls:
    def __init__(self):
        self.calls = {}

    def extend(self, rows):
        calls = self.calls
        for tc in rows if isinstance(rows, list) else ():
            if not isinstance(tc, dict):
                continue
            index = tc.get("index") if isinstance(tc.get("index"), int) else 0
            fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
            if not 0 <= index < 64 or len(str(tc.get("id", ""))) > 256 or len(str(fn.get("name", ""))) > 256:
                return False
            call = calls.setdefault(index, ["", "", ""])
            if not call[0] and isinstance(tc.get("id"), str):
                call[0] = tc["id"]
            if not call[1] and isinstance(fn.get("name"), str):
                call[1] = fn["name"]
            if isinstance(fn.get("arguments"), str):
                if len(fn["arguments"]) + sum(len(item[2]) for item in calls.values()) > 256 * 1024:
                    return False
                call[2] += fn["arguments"]
        return True

    def finish(self):
        calls, self.calls = self.calls, {}
        return [tuple(calls[i]) for i in sorted(calls)]


TOOL_CALL_RE = re.compile(r"<tool_call>(.*?)</tool_call>", re.S)
TOOL_CALL_NAME_RE = re.compile(r'"name"\s*:\s*"([^"]{1,128})"')


def text_calls(text):
    import json
    calls = []

    def take(found: "re.Match") -> str:
        body = found.group(1).strip()
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            named = TOOL_CALL_NAME_RE.search(body)
            if named is None:
                return found.group(0)
            calls.append((named.group(1), body))
            return ""
        name = data.get("name") if isinstance(data, dict) else None
        if not isinstance(name, str) or not 1 <= len(name) <= 128:
            return found.group(0)
        args = data.get("arguments", "{}")
        if not isinstance(args, str):                 # словарь и прочее — в JSON
            try:
                args = json.dumps(args, ensure_ascii=False)
            except RecursionError:
                args = body
        calls.append((name, args))
        return ""

    rest = TOOL_CALL_RE.sub(take, text)
    return rest.strip(), calls


def tool_excerpt(text, limit, cut):
    from .reference_chat import web_links
    if len(text) <= limit + len(cut) or text.endswith(cut):
        return text
    head = text[:limit]
    included = web_links(head, max_length=limit)
    links = ""
    for key, url in web_links(text, max_length=limit).items():
        if key not in included and len(links) + len(url) + 1 <= limit:
            links += "\n" + url
    excerpt = head + links + cut
    return excerpt if len(excerpt) < len(text) else text


def compact_tools(messages, request, ratio, spec, budget, limit, cut):
    from .reference import estimate_tokens
    request = list(request)
    used = estimate_tokens(request, ratio) + spec
    for i, message in enumerate(messages):
        if used <= budget:
            break
        if message["role"] != "tool":
            continue
        text = tool_excerpt(message["content"], limit, cut)
        if text != message["content"]:
            request[i] = messages[i] = {**message, "content": text}
            used = estimate_tokens(request, ratio) + spec
    return used


def stream_json(data):
    import json
    from chat_records import _sane_strings
    return json.loads(data, object_hook=_sane_strings)
