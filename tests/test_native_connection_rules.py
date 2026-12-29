from types import SimpleNamespace

import httpx

from studio_native import core


def test_connection_and_cleaner_addresses(golden):
    for raw in ("https://example.org/", "http://localhost", "https://example.org/v1", "http://example.org",
                "https://u@example.org", "https://example.org/#", "https://example.org?", "ftp://example.org", ""):
        url = httpx.URL(raw)
        golden(core.ntfy_origin, url)
        for cleaner in (False, True):
            golden(core.endpoint_problem, raw, url, {"https": 443, "http": 80}, cleaner)
        for kind in ("openai", "srvllm", "unknown"):
            for listed, named in ((False, False), (True, True), (True, False)):
                golden(core.provider_problem, kind, url, listed, named, {"openai": {"/", "/v1"}}, {"localhost"})
                for s06 in (False, True):
                    for other in (False, True):
                        golden(core.gateway_problem, kind, False, s06, listed, url.path, other)
                        golden(core.via_problem, kind, False, s06, listed, other)
    assert core.endpoint_problem("", None, {}, False) == ('url', 'адрес — http(s)://хост[:порт][/путь], без логина, ? и #')
    for token in ("", " ~ ", "x" * 512, "x" * 513, "abc\x7f", "я", "\x1dvalid\x1c", "a\tb"):
        golden(core.connection_secret, token)


def test_patching_a_link_rechecks_changed_conditions(golden):
    old = SimpleNamespace(kind="openai", base_url="https://example.org", sections={"chat"}, cleaner=False,
                          s06=False, via_cleaner=True)
    for flag in (None, False, True):
        for sections, kept in (([], True), (["chat", "translate"], True), (["chat"], False)):
            update = SimpleNamespace(s06=flag, cleaner=flag, via_cleaner=flag)
            golden(core.connection_flags, old, update, old.kind, old.base_url, sections, kept)
            new = SimpleNamespace(**(vars(old) | {"proxied": True, "via_cleaner": bool(flag)}))
            for listed in (True, False):
                golden(core.connection_effects, old, new, listed, True, kept, False)
            new.kind = "srvllm"
            assert core.connection_effects(old, new, True, False, False, True) == (True, False, True, True)
    assert core.section_changes(("chat", "photo", "ocr"), {"chat", "ocr", "future"}, ["photo", "chat"]) == (['ocr'], ['photo'])
    for chosen in (None, (SimpleNamespace(id=4), "m")):
        golden(core.section_overview, "chat", {"chat": "Чат"}, [{"id": 4}], chosen)


def test_saved_cleaner_policy_is_strict_and_secret_stays_private(golden):
    for policy in (None, [], {}, {"digest": "a", "forced": True, "web": False},
                   {"digest": "a", "forced": 1, "web": False}, {"digest": "a", "forced": False, "web": 1}):
        for digest in ("a", "b"):
            golden(core.cleaner_policy, policy, digest)
    saved = dict(base_url="", key="private", forced=True, web=False, reenter=False, extra=5)
    assert "reenter" not in golden(core.cleaner_config, saved)
    assert "key" not in golden(core.cleaner_public, saved)
