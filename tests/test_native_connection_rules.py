from types import SimpleNamespace

import httpx
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_connection_and_cleaner_addresses():
    for raw in ("https://example.org/", "http://localhost", "https://example.org/v1", "http://example.org",
                "https://u@example.org", "https://example.org/#", "https://example.org?", "ftp://example.org", ""):
        url = httpx.URL(raw)
        same("ntfy_origin", url)
        for cleaner in (False, True):
            same("endpoint_problem", raw, url, {"https": 443, "http": 80}, cleaner)
        for kind in ("openai", "srvllm", "unknown"):
            for listed, named in ((False, False), (True, True), (True, False)):
                same("provider_problem", kind, url, listed, named, {"openai": {"/", "/v1"}}, {"localhost"})
                for s06 in (False, True):
                    for other in (False, True):
                        same("gateway_problem", kind, False, s06, listed, url.path, other)
                        same("via_problem", kind, False, s06, listed, other)
    same("endpoint_problem", "", None, {}, False)
    for token in ("", " ~ ", "x" * 512, "x" * 513, "abc\x7f", "я", "\x1dvalid\x1c", "a\tb"):
        same("connection_secret", token)


def test_patching_a_link_rechecks_changed_conditions():
    old = SimpleNamespace(kind="openai", base_url="https://example.org", sections={"chat"}, cleaner=False,
                          s06=False, via_cleaner=True)
    for flag in (None, False, True):
        for sections, kept in (([], True), (["chat", "translate"], True), (["chat"], False)):
            update = SimpleNamespace(s06=flag, cleaner=flag, via_cleaner=flag)
            same("connection_flags", old, update, old.kind, old.base_url, sections, kept)
            new = SimpleNamespace(**(vars(old) | {"proxied": True, "via_cleaner": bool(flag)}))
            for listed in (True, False):
                same("connection_effects", old, new, listed, True, kept, False)
            new.kind = "srvllm"
            same("connection_effects", old, new, True, False, False, True)
    same("section_changes", ("chat", "photo", "ocr"), {"chat", "ocr", "future"}, ["photo", "chat"])
    for chosen in (None, (SimpleNamespace(id=4), "m")):
        same("section_overview", "chat", {"chat": "Чат"}, [{"id": 4}], chosen)


def test_saved_cleaner_policy_is_strict_and_secret_stays_private():
    for policy in (None, [], {}, {"digest": "a", "forced": True, "web": False},
                   {"digest": "a", "forced": 1, "web": False}, {"digest": "a", "forced": False, "web": 1}):
        for digest in ("a", "b"):
            same("cleaner_policy", policy, digest)
    saved = dict(base_url="", key="private", forced=True, web=False, reenter=False, extra=5)
    assert "reenter" not in same("cleaner_config", saved)
    assert "key" not in same("cleaner_public", saved)
