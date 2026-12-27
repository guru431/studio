"""Представление ответов HTTP и исходящих кадров WebSocket."""
import hashlib
import json


def json_encode(value, *, ensure_ascii=True, allow_nan=True, sort_keys=False, separators=None, indent=None):
    return json.dumps(value, ensure_ascii=ensure_ascii, allow_nan=allow_nan, sort_keys=sort_keys,
                      separators=separators, indent=indent)


def bridge_json_bytes(value):
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode()


def bridge_socket_text(value, dumps):
    return dumps(value, ensure_ascii=False)


def mirror_json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def mirror_digest(value):
    return hashlib.sha256(mirror_json(value).encode("ascii")).hexdigest()
