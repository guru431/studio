"""Проверки разделов, блокировки и обновлений профиля."""
from itertools import product
import re
from types import SimpleNamespace

import httpx

from studio_native import core


def test_endpoint_normalization_headers_and_rejections(golden):
    ports = {"http": 80, "https": 443}
    for text in ("EXAMPLE.test:00443", "abc.example:0", "127.0.0.1:8080", "[2001:0db8::1]:80",
                 "[::ffff:192.0.2.1]:80", "192.0.2.01:80", "😀.example:01", "ПРИМЕР.РФ:443", "x:1",
                 "two.2:1", "first.-test:10", "x.y.:1", "a" * 64 + ".test:80", "a.b:+1", "a.b:１２",
                 "a.test:65535", "a.test:65536", "bad", "one.two:000001", "x..example:80", "[bad]:1"):
        golden(core.endpoint_entry, text)
    for value in ("https://example.test", "https://example.test:444", "https://[::1]:444",
                  "http://127.0.0.1", "https://ПРИМЕР.РФ", "https://user@example.test"):
        url = httpx.URL(value)
        golden(core.endpoint_key, url, ports)
        golden(core.endpoint_named, url.host)
        golden(core.host_header, url, ports)
    fields = ("Key", "Upstream", "Chat", "Hold")
    for hold in ([], ["a", "a", "b"], ["a", "b", "c"]):
        golden(core.cleaner_headers, fields, "", "", "https://example.test", None, hold, 2)
    for reason in ("token", "cleaner", "internal", "unlisted"):
        golden(core.upstream_words, "Тест", reason, False, False, False)
    for route, deleted in product((False, True), repeat=2):
        golden(core.upstream_words, "Тест", "changed", True, route, deleted)


def test_locked_routes_match_partial_and_full_locks(golden):
    import lock_policy as policy

    paths = (*policy.OPEN_GET, *policy.OPEN_POST, "/api/chats", "/api/translate/scans/one/pages",
             "/api/ocr/one", "/api/ocr/attachments", "/api/media/archives", "/api/media/file",
             "/api/transcripts/1/attachments", "/api/media-workbench/one/send", "/api/agents/",
             "/api/mcp/servers/1/jobs/2", "/api/cleaner/manual/access", "/api/mcp-tools/servers/2",
             "/api/sections/chat", "/api/sections/unknown", "/api/mcp-tools/photo", "/api/skills/name",
             "/api/connections/1/token", "/api/connections/1/profile", "/api/connections/1/other",
             "/api/roles", "/api/memory", "/api/knowledge", "/api/presets", "/api/speeches", "/api/owui",
             "/api/unknown", "/api/translate/scans/", "/api/ocr//", "/api/")
    for path, method, selected in product(paths, ("GET", "POST", "DELETE"), (["*"], ["ocr"], ["chat", "code"], ["translate"], ["photo"])):
        golden(core.lock_route, path, method, selected, policy.SECTIONS, policy.CROSS_SECTION_ROUTES, policy.OPEN_GET, policy.OPEN_POST)
    for selected in (None, [], ["*"], ["*", "chat"], ["chat", "chat"], ["chat", "photo"], ["unknown"]):
        golden(core.lock_sections, selected, policy.SECTIONS)
    rows = [dict(item_kind=k, item_id=i, chat_id=chat) for i, (k, chat) in enumerate(
        [("scans", None), ("speech_chats", None), ("images", None), (None, "id"), ("", None), ("other", None)])]
    golden(core.shared_media_scope, rows, policy.MEDIA_SOURCES)
    golden(core.locked_item_kinds, {"chat", "speech", "photo", "ocr", "code"}, policy.MEDIA_SOURCES)


def test_profile_patch_field_presence_and_engine_validation(golden):
    import account_profile as profile
    for changes in ({"name": "  A  "}, {"name": "\u202e"}, {"theme": "light"}, {"theme": None}, {"accent": {}},
                    {"views": None}, {"views": {"video": "table"}, "accent": "blue"}, {"timezone": None},
                    {"computer_pin_timeout": None}, {"code_defaults": {"claude": {"effort": None}}},
                    {"views": {"unknown": "table"}}, {"memory_on": False, "model_source_order": []}):
        body = profile.MePatch(**changes)
        golden(core.profile_patch, body, profile.THEMES, profile.ACCENTS, profile.VIEW_SECTIONS, profile.VIEWS)
    for engine, model, effort, access in (("studio", "x", None, None), ("claude", None, "invalid", None),
                                         ("codex", None, "invalid", None), ("codex", "x", None, "other"),
                                         ("claude", "!", None, None), ("claude", None, "low", None)):
        value = {engine: SimpleNamespace(model=model, effort=effort, access=access)}
        golden(core.agent_choices, value, {}, re.compile("[a-z]"), (), ("high",), {engine: ("default",)})
    rows = [dict(id=i, name=str(i), system_key="fixed" if i == 1 else None, user_id=uid)
            for i, uid in [(1, 3), (1, 7), (2, None)]]
    assert golden(core.access_groups, rows)[1]["members"] == []
    assert golden(core.access_tools, [("read", 1), ("read", 2), ("write", None)])["write"] == []


def test_model_lists_and_read_only_fields(golden):
    import sections

    options = {"one": {"local": True, "capabilities": ["chat"]}, "two": {"transcript": False}}
    conn = SimpleNamespace(id=1, base_url="https://example.test", kind="openai", shared=True, s06=False,
                           cleaner=False, routed=False, proxied=True, local_models=False,
                           model_options={"chat": options, "translate": {"two": {"api_id": "different"}}})
    models = ("one", "two")
    for proxied in (True, False):
        conn.proxied = proxied
        for model, section in product(models, ("chat", "translate", "photo")):
            golden(core.model_local, conn, model, section)
        golden(core.transcript_choices, conn, models, False)
        assert core.api_root(conn) == 'https://example.test'
        assert core.accepted_sections(sections.SECTIONS, ("chat", "video"), True, sections.CLEANER) == ['chat']
        for section in ("chat", "video"):
            golden(core.section_denial, conn, section, ["chat"], sections.NAMES, sections.SERVER_ONLY)
    for inherited in (True, False):
        result = golden(core.section_link_view, conn, "chat", {}, models, ["other"], inherited, options)
        assert ("model_options" in result) != inherited
    checked = {"models": [{"id": "secret", "caps": [{"name": "vision"}]}, {"id": "two", "caps": []}]}
    assert "secret" not in golden(core.granted_capabilities, checked, models, options)
    rows = [{"connection_id": 1, "models": '["one"]'}, {"connection_id": 3, "models": "[]"}]
    golden(core.section_links, rows, [conn], "chat", sections.Link)
    assert core.section_kept({"connection_id": 1, "model": "one"}, rows) is True
    assert core.section_first(rows[::-1]) == (1, 'one')


def test_probe_parameters_and_capabilities(golden):
    raw = [None, {"id": "new"}, {"id": "other", "context_length": 300}, {"id": "drop"}]
    entries = golden(core.passport_entries, raw, 10, ("context_length",), [(("n*",), ("chat",))], 2)
    assert len(entries) == 2
    probes = {"new": {"ok": True, "source": "browser"}}
    base = golden(core.passport_view, 12, "server", "openai", [], entries, probes)
    for value in (None, base):
        golden(core.passport_probe, value, "server", "openai", {"new": {"ok": False}})
    golden(core.probe_snapshot, {"a": SimpleNamespace(model_dump=lambda: {"ok": True})}, lambda: 5)
    params = {"max_tokens": 23, "stream": True, "max_completion_tokens": 5, "extra": 1}
    _, body = golden(core.probe_request, params, "one", "test", 4)
    for error in (None, {}, {"message": "Unsupported parameter: 'max_tokens'"},
                  {"message": "max_tokens and max_completion_tokens"}, {"message": "max_tokens"},
                  {"code": "unsupported_parameter", "param": "max_tokens"}):
        golden(core.retry_probe, error, body, 4)
    assert body["max_tokens"] == 4 and params["max_tokens"] == 23
