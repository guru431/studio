"""Представление ответов HTTP и исходящих кадров WebSocket."""
import hashlib
import json


def json_decode(data):
    return json.loads(data)


def table_json(text):
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("duplicate")
        return data

    return json.loads(text, parse_float=str, object_pairs_hook=unique)


def json_bytes(value, *, ensure_ascii=True, compact=False, indent=None, allow_nan=True):
    separators = (",", ":") if compact else None
    return json.dumps(value, ensure_ascii=ensure_ascii, indent=indent, separators=separators, allow_nan=allow_nan).encode()


def json_utf8_size(value):
    return len(json.dumps(value, ensure_ascii=False).encode())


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
