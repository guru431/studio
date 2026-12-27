"""Профили и состояние проверки Studio CLI, ответы Messages без полей провайдера."""
import base64
import json
import re

from .reference_tool_models import cli_android_profile, cli_profile
from .reference_cli import cli_warning


def cli_settings(settings, enabled, has_token, reenter, vision):
    result = {**json.loads(settings), "enabled": enabled, "token_set": has_token, "vision_model": vision}
    if reenter:
        result.update(token_set=False, reenter=True)
    return result


def cli_valid_endpoint(url, target):
    return not url or (target.scheme in ("http", "https") and bool(target.host) and not target.userinfo
                       and "@" not in url and target.path == "/" and "?" not in url and "#" not in url
                       and re.fullmatch(r"[!-~]+", url) is not None)


def cli_bind_profile(args, data, models, efforts, android, vision):
    if args.get("model") not in (None, data["model"]) or args.get("effort") not in (None, *efforts):
        raise ValueError("model")
    args["model"] = data["model"]
    if android:
        args["android_profile"] = cli_android_profile(data, args.get("effort"), vision)
    else:
        args["studio_settings"] = cli_profile(data, models)


def cli_target_model(model, android, owner, purpose, vision):
    if android:
        if not owner or purpose not in ("agent", "vision"):
            raise PermissionError
        if purpose == "vision":
            if not vision:
                raise PermissionError
            if vision != "main":
                return vision
    elif purpose is not None:
        raise PermissionError
    return model


def cli_probe_result(content, kind, changed, model, context):
    if isinstance(content, str):
        return {"warning": content}
    if changed:
        return {"warning": "changed"}
    if warning := cli_warning(content, kind):
        return {"warning": warning}
    return {"model": model, "context": context}


def cli_check_plan(link, info, probe, now):
    if not info:
        link.studio_warning = link.studio_verified = None
    if probe and info:
        if link.hello.get("studio") and not link.studio_checking and now - link.last_studio_probe >= 30:
            link.studio_checking = True
            link.last_studio_probe = now
            return True, info
        info = link.studio_verified or ({"warning": link.studio_warning} if link.studio_warning else info)
    return False, info


def cli_check_reply(link, rid, info, checked):
    if checked:
        link.studio_warning = (info or {}).get("warning")
        link.studio_verified = info if info and "model" in info else None
    return {"t": "studio_info", "id": rid, "info": info}


def cli_response_status(status, content_type):
    if status != 200:
        return (status if 400 <= status <= 599 else 502), False
    return status, content_type.startswith("text/event-stream")


class CliChunks:
    def __init__(self, data):
        self.data = data
        self.offset = 0

    def __iter__(self):
        return self

    def __next__(self):
        if self.offset >= len(self.data):
            raise StopIteration
        data = self.data[self.offset:self.offset + 65536]
        self.offset += len(data)
        return base64.b64encode(data).decode("ascii")
