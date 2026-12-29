"""Проверки возможностей моста, идентификаторов и изображений."""
import re

from .reference_agent_dispatch import engine_error
from .reference_events import chat_id


def workspace_require_engine(link, engine, refuse):
    if reason := engine_error(link.hello if link is not None else None, engine):
        raise refuse(409, "unsupported", reason)


def workspace_require_feature(link, engine, feature, refuse):
    if link is None:
        return
    if engine is not None:
        if feature not in link.hello.get(engine, {}).get("features", ()):
            raise refuse(409, "unsupported", "Этот режим или действие недоступны у выбранного помощника")
    elif link.hello.get(feature) is not True:
        raise refuse(409, "unsupported", "Обновите мост на компьютере для этой возможности")


def workspace_identifier(value, project, refuse):
    if project:
        if re.fullmatch(r"[0-9a-f]{16}", value) is None:
            raise refuse(422, "project", "неверный проект")
    elif not chat_id(value):
        raise refuse(422, "chat", "неверный чат")
    return value


def workspace_check_turn(link, args, data, refuse):
    if "studio_turn" in args and link.hello.get("android_v1") and data.get("turn") != args["studio_turn"]:
        raise refuse(409, "conflict", "Проверьте принятый ход в истории телефона")


def workspace_mirror_support(link, capability, discovery):
    if discovery:
        return bool(link and link.hello.get("project_mirror") and link.hello.get(capability))
    return bool(link and link.hello.get(capability) is True)


def workspace_image_tag(parser, tag, attrs, limit):
    if tag not in ("img", "a") or len(parser.tags) >= limit:
        return
    original = parser.get_starttag_text()
    replacement = parser.references.rewrite(tag, attrs, original)
    if replacement is not None:
        parser.tags.append((*parser.getpos(), len(original), replacement))
