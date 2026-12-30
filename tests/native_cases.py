"""Fixed results for Rust API scenarios. Each test consumes its own series in call order."""
import hashlib
import json
import math
from copy import deepcopy
from dataclasses import fields, is_dataclass
from datetime import date
from decimal import Decimal
from functools import cache
from pathlib import Path, PurePath
from types import SimpleNamespace


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8", "surrogatepass")


def _value(obj):
    """Keep tuple, set, binary and structured results distinct from plain JSON."""
    if isinstance(obj, bytes):
        return {"$bytes": obj.hex()} if len(obj) <= 128 else {"$bytes_sha256": hashlib.sha256(obj).hexdigest()}
    if isinstance(obj, (tuple, list)):
        items = [_value(v) for v in obj]
        return {"$tuple": items} if isinstance(obj, tuple) else items
    if isinstance(obj, dict):
        if all(isinstance(k, str) for k in obj):
            return {k: _value(v) for k, v in obj.items()}
        return {"$map": sorted(([_value(k), _value(v)] for k, v in obj.items()), key=_json)}
    if isinstance(obj, (set, frozenset)):
        return {"$set": sorted(map(_value, obj), key=_json)}
    if isinstance(obj, SimpleNamespace):
        return {"$namespace": _value(vars(obj))}
    if isinstance(obj, type):
        return {"$type": obj.__name__}
    if is_dataclass(obj):
        return {"$" + type(obj).__name__: {f.name: _value(getattr(obj, f.name)) for f in fields(obj)}}
    if isinstance(obj, range):
        return {"$range": list(obj)}
    if isinstance(obj, PurePath):
        return {"$path": obj.as_posix()}
    if isinstance(obj, (date, Decimal)):
        return {"$" + type(obj).__name__: str(obj)}
    if isinstance(obj, float) and not math.isfinite(obj):
        return {"$float": str(obj)}
    if obj is None or isinstance(obj, (bool, float, int, str)):
        return obj
    raise TypeError(type(obj))


def sample(value):
    """Keep small results readable and bound the size of large documents and byte strings."""
    result = _value(value)
    data = _json(result)
    if len(data) > 2048:
        return {"$sha256": hashlib.sha256(data).hexdigest()}
    return result


@cache
def _read_cases(source):
    return json.loads(source.read_text(encoding="utf-8"))


class Cases:
    def __init__(self, path, test):
        source = Path(__file__).with_name("native_cases") / (path.stem + ".json")
        # Only the per-call lists are consumed. Leave the shared expected values intact.
        self.expected = {name: values.copy() for name, values in _read_cases(source)[test].items()}

    def expect(self, name, actual):
        values = self.expected.get(name)
        assert values, f"Unexpected call to {name}"
        expected = values.pop(0)
        assert actual == expected, (name, actual, expected)

    def check(self, name, result):
        self.expect(name, sample(result))
        return result

    def __call__(self, func, *args, track=False):
        before = deepcopy(args) if track else None
        try:
            result = func(*args)
        except Exception as exc:
            self.expect(func.__name__, {"$error": type(exc).__name__, "args": sample(exc.args)})
            return None
        if track:
            changes = {str(i): sample(arg) for i, arg in enumerate(args) if arg is not before[i] and arg != before[i]}
            if changes or func.__name__ + ".changes" in self.expected:
                self.expect(func.__name__ + ".changes", changes)
        return self.check(func.__name__, result)
