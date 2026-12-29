"""Контракты ядра сервера и проверка состава API."""
from datetime import date
from types import SimpleNamespace
from xml.etree import ElementTree

from studio_native import core


def test_mts_routes_and_parameter_shapes(golden):
    def period(q):
        if not q.start or not q.end:
            raise ValueError("period")

    phone = "70000000000"
    account = "100000000000"
    q = SimpleNamespace(query="abc-123", start=date(2026, 1, 2), end=date(2026, 1, 2), page=3, page_size=15)
    for action in ("balance packages plan services payments charges structure blocks statement delivery promise "
                   "status balance-account statement-account extended extended-account unpaid payments-account prices "
                   "available-services available-blocks comments comments-account forwarding tariffs rental request requests "
                   "operation structure-inn structure-contract structure-account structure-msisdn delivery-phone sim-type "
                   "rules-account rules available-rules-account available-rules location structure-sim personal-status "
                   "personal sim-list").split():
        q.number = account if action.endswith("-account") or action in ("delivery", "promise", "unpaid") else phone
        q.number = {"structure-sim": "1"*19, "structure-inn": "2"*10, "structure-contract": "д-2/в"}.get(action, q.number)
        golden(core.mts_method, action, q, period)
    q.number = phone + ",\u001c" + phone + ";70000000001"
    assert golden(core.mts_method, "charges", q, period)[1] == {"isBulk": "true"}
    golden(core.mts_method, "balance", q, period)
    q.number, q.end = phone, None
    golden(core.mts_method, "requests", q, period)
    golden(core.mts_method, "status", q, period)
    q.query = "../"
    golden(core.mts_method, "operation", q, period)
    for number in ("", "7000000000١", phone + ";", "," + phone, phone + " 70000000001"):
        golden(core.mts_numbers, number, False, 1)
    assert core.mts_lookup({"Россия": "RU", "Перу": "PE"}, " РОС ", True) == {'Россия': 'RU'}
    golden(core.mts_lookup, {400: "one", 401: "two"}, "401", False)


def test_disk_names_paths_and_byte_limits(golden):
    for path in ("", "/", "a//b", ".", "..", "a/..", "a\\b", "я"*128, "a"*255, "x\x7f", "文" * 85, "a/b"):
        for empty in (True, False):
            golden(core.disk_parts, path, empty, 255)
        assert core.disk_child(("a",), path, 256) is None
    for parts in ((), ("проект", "100% #1?"), ("~_-.@!",)):
        for folder in (True, False):
            golden(core.disk_url, parts, folder)


def test_dav_status_immediate_children_and_order(golden):
    tree = ElementTree.Element("{DAV:}multistatus")
    for href, status, size, folder in (
            ("/parent/", "200", "", True), ("/parent/b", "200", "19", False),
            ("/parent/%D0%90", "200", "0", True), ("https://example.org/parent/a", "200", "-5", False),
            ("/parent/a/extra", "200", "12", True), ("/parent/a%2Fb", "200", "", True),
            ("/parent/%FF", "200", "", True), ("/parent/%2e%2e", "200", "", True),
            ("/parent/z", "404", "1", False), ("/parent/bad", "2O0", "", False),
            ("/parent/d", "200", "12345678901234567", False)):
        response = ElementTree.SubElement(tree, "{DAV:}response")
        ElementTree.SubElement(response, "{DAV:}href").text = href
        stat = ElementTree.SubElement(response, "{DAV:}propstat")
        ElementTree.SubElement(stat, "{DAV:}status").text = f"HTTP/1.1 {status} X"
        prop = ElementTree.SubElement(stat, "{DAV:}prop")
        kind = ElementTree.SubElement(prop, "{DAV:}resourcetype")
        if folder:
            ElementTree.SubElement(kind, "{DAV:}collection")
        ElementTree.SubElement(prop, "{DAV:}getcontentlength").text = size
        ElementTree.SubElement(prop, "{DAV:}getlastmodified").text = " today "
    resources = dict(core.dav_resources(tree))
    golden.check("dav_props", {path: {name: (code, node.tag, node.text) for name, (code, node) in props.items()}
                               for path, props in resources.items()})
    rows = golden(core.dav_listing, resources, ("parent",))
    assert rows["folders"] == ["А"]
    assert [item["size"] for item in rows["items"]] == [None, None, 19, None]


def test_book_catalogues_and_deduplication(golden):
    from lxml import html

    base = "https://example.test"
    table = html.fromstring('<table><tr><td>Название</td><td>Автор</td><td></td><td>2020</td><td>ru</td>'
                            '<td></td><td>5</td><td> EPUB </td><td><a href="?md5=' + 'A'*32 + '"/></td></tr></table>')
    lib = golden(core.catalogue_books, "libgen", "epub", base, table.xpath(".//tr"), False)
    assert lib[0]["_file"] == "a"*32
    entry = ElementTree.fromstring('<entry xmlns="urn:book"><title>Рассказы</title><link href="/b/5/download/opds"'
                                   ' type="application/epub+zip" rel="acquisition"/></entry>')
    assert golden(core.catalogue_books, "flibusta", "epub", base, [entry], False)[0]["url"] == base + "/b/5"
    doc = dict(identifier="ä-1", title=["Одно", "Два"], creator=["A", "B"], format=["EPUB"], date="2020-12")
    archive = golden(core.catalogue_books, "archive", "epub", base, [doc, dict(doc, identifier=".bad"),
                   {**doc, "access-restricted-item": True}], False)
    assert len(archive) == 1
    book = dict(id=1, hash="Abc", title=" название ", author="Автор", extension="EPUB", year=2020)
    z = golden(core.catalogue_books, "zlib", "epub", base, [book, dict(book, hash="?")], False)
    assert not z[0]["available"]
    rows, missing, left = golden(core.catalogue_merge, ["z", "a", "l"], [(z, 3), ValueError(), (lib, None)], 25)
    assert (rows, missing, left) == (lib, ["a"], 3)
    assert "_file" not in golden(core.catalogue_public, rows)[0]
    for fmt, data in [("fb2", b"<FictionBook>"), ("doc", b"bad"), ("epub", b"PK<HTmL"),
                      ("azw3", b" "*60 + b"BOOKMOBI"), ("docx", b"PK"), ("mobi", b"?")]:
        golden(core.book_content, fmt, data)


def test_tracker_filter_public_links_and_sort(golden):
    golden(core.catalogue_query, "Слово-ёлка? A_1 １２٣ᵅ. " * 12)
    assert core.catalogue_trackers("b,a,b, c,a!,b", "a,b,a!") == ['b', 'a']
    item = dict(Category=[True, "2000", 3030, 7], TrackerType="Public", Link="https://example.test/a.torrent",
                MagnetUri="magnet:?xt=urn:btih:" + "0"*40 + "&tr=hidden", Title="  abc  ", Size="42", Seeders=2,
                Details="https://example.test/a?q=hidden", PublishDate="2026-02-01 09")
    rows = golden(core.catalogue_torrents, "a", "all", {"audiobooks"}, [item, dict(item, TrackerType="private"),
                dict(item, Category=[7000]), dict(item, Link="https://example.test/a.torrent?k=x", Title="XYZ")])
    assert len(rows) == 3 and rows[0]["public_torrent"] and not rows[2]["public_torrent"]
    assert not rows[1]["magnet"] and not rows[0]["url"]
    best = dict(rows[0], seeds=3)
    chosen, _, _ = golden(core.catalogue_merge, ("a", "b"), [(rows, None), ([best], None)], 2)
    assert chosen == [best, rows[2]]
    assert "_torrent" not in golden(core.catalogue_public, chosen)[0]


def test_gateway_responses_shared_connections_hide_provider_details(golden):
    for body in ({}, {"error": "плохой ответ"}, {"detail": {"error": "x"*400}}, {"error": {"message": "α", "code": 1}},
                 {"error": {"type": "Internal_Server_Error", "message": "очередь заполнена"}},
                 {"error": {"type": "APIConnectionError", "message": "internal details"}},
                 {"error": {"code": "queue_full", "message": "litellm.APIConnectionError"}}, {"detail": [1, 2]}):
        golden(core.gateway_message, body)
        golden(core.deployment_failure, body)
        for status in (200, 400, 401, 402, 403, 404, 409, 429, 500, 502, 503, 504):
            golden(core.key_state, status, body, {401: "refused", 403: "limited"}, 50)
            for shared, kind in [(False, "srvllm"), (False, "api"), (True, "api")]:
                conn = SimpleNamespace(shared=shared, user_id=1, name="Модель", kind=kind, s06=False)
                result = golden(core.gateway_words, status, body, conn, "settings", "down")
                if shared:
                    assert "internal details" not in result


def test_cleaner_codes_checks_and_route_priority(golden):
    for code in ("upstream", "hold_tools", "client_login", "client_role", "chat", "busy", 1):
        for message in ("Cleaner: причина ", "Cleaner", "провайдер"):
            body = {"error": {"code": code, "message": message}}
            golden(core.cleaner_refusal, body)
            for status in (400, 401, 403, 404, 429, 502, 503, 504):
                golden(core.cleaner_words, status, body, "role", "refused")
    for body in ({"ok": False}, {"checks": [None, {"ok": 0}, {"ok": False}]},
                 {"checks": [{"ok": False, "name": "a"*35}]*10}, {"ok": True}):
        golden(core.cleaner_layers, body)
    refused = {"reach": {"ok": True}, "key": {"state": "refused"}}
    for rows in ([], [refused], [refused, {"reach": {"ok": False}, "key": None}]):
        golden(core.route_outcome, rows)


def test_bridge_frame_limits_rejection_and_unicode(golden):
    head = '{"t":"res", "id":"a12", "body": "ш"}'
    assert core.response_head(head, len(head.encode()), len(head) - 1) == "a12"
    assert core.response_head(head, len(head.encode()), len(head)) is None
    golden(core.response_head, head, len(head), 10)
    for text in (None, "\udfff", '{"id":"ab","t":"res"}', '{"t":"res","id":"X"}'):
        golden(core.response_head, text, 200, 0)
    for frame in ({}, {"code": 0, "message": None, "left": True},
                  {"code": "a\ud800b", "message": "😀\ud800\udfffxyz", "version": "\ud800", "left": 2},
                  {"message": "я"*100, "version": "1.2.3", "left": 2**120}):
        golden(core.bridge_refusal, frame, 2, 5)
    for limits in (None, {"images": 2**100, "attachments": -4}, {"images": True, "attachments": 0}):
        golden(core.turn_limits, {"limits": limits}, {"images": 4, "attachments": 8}, {"images": 12, "attachments": 12})


def test_agent_settings_models_and_legacy_bridge(golden):
    from code_chats import ChatSettings

    body = ChatSettings(additional_directories=["/docs"])
    assert core.turn_settings(False, "opencode", body) == ({'additional_directories': ['/docs']}, 'opencode_features')
    assert core.turn_settings(False, "antigravity", body) == ({'additional_directories': ['/docs']}, 'directories')
    golden(core.turn_settings, False, "claude", body)
    golden(core.turn_settings, True, "studio", body)
    assert core.turn_settings(True, "studio", ChatSettings(android_mode="confirm")) == ({'android_mode': 'confirm'}, None)
    for path in ("/docs", "docs", "C:\\project", "C:docs", "/a?", "\\\\server\\share\\dir", "/a\nb"):
        golden(core.turn_directories, [path])
    catalog = {"models": [{"id": "a"}, {"id": "b", "efforts": ["high"]}], "efforts": ["low"]}
    for model in (None, "a", "b", "unknown"):
        for effort in (None, "low", "high"):
            golden(core.turn_choice, catalog, model, effort)
    items = [{"data": "YQ=="}]
    for hello in ({}, {"images": 1}, {"images": True}, {"images": True, "attachments": True}):
        golden(core.turn_support, hello, False, items, items)
    large = [{"data": "A" * (7 * 1024 * 1024)}]
    assert golden(core.turn_support, {"images": True}, False, large, [])


def test_machine_catalog_only_advertised_fields(golden):
    row = dict(id=1, name="PC", has_pin=0, platform="win32", cc_version="1", projects_root="", created=1, last_seen=2)
    hello = dict(platform="linux", terminal=True, codex_prompt_revert=True, codex={"efforts": ["high"]},
                 claude_installed=False, project_sharing=True, antigravity_usage=True, unknown=True)
    for online, owned in [(False, False), (True, False), (True, True)]:
        card = golden(core.machine_card, row, hello if online else {}, online, owned, None, {}, ("codex",))
        assert "unknown" not in card and card["codex_prompt_revert"] == (online and owned)


def test_project_tree_stats_and_skill_filtering(golden):
    row = dict(path="dir", size=123, files=5, folders=2, complete=True)
    data = {"items": [row, dict(row, path="dir/a", size=2**100)], "checked_at": 2, "complete": True}
    golden(core.folder_stats, data, "dir", 100)
    for bad in (dict(path="dir2"), dict(path="dir/../x"), dict(files=True), dict(size=-1)):
        golden(core.folder_stats, {"items": [row, row | bad]}, "dir", 100)
    skills = [{"folder": "ok", "name": n, "description": "🙂abcde"} for n in ("../a", "тест", "b.c", "z")]
    golden(core.folder_skills, {"items": skills}, ("ok",), 1, 4)
    for text in ("bytes 0-5/6", "bytes 0-5/5", "bytes 0-5/9999999999", "bytes １-６/８", "0-5/6"):
        golden(core.upload_span, "a"*32, text, 6)
    assert core.bridge_bytes({"data": "YQ=="}, 1) == b'a'
    golden(core.bridge_bytes, {"data": "#"}, 5)


def test_project_preview_utf8_split_snapshot_and_binary(golden):
    import base64

    def feed(module, data, chunk, change=False):
        preview = module.TextPreview(100, chunk)
        buf = bytearray()
        while not preview.complete:
            start = preview.offset
            part = base64.b64encode(data[start:start+chunk]).decode()
            try:
                buf.extend(preview.append({"data": part, "snapshot": ("b" if change and start else "a")*64, "size": len(data)}))
            except ValueError as exc:
                return str(exc)
            assert preview.snapshot and preview.offset == len(buf)
        return bytes(buf)

    for chunk in range(1, 8):
        for data in (b"", "Я🙂!漢字".encode(), b"\xfe", b"xx\0", b"ab\xf0\x9f\x92", b"\xc0\x80"):
            golden.check("feed", feed(core, data, chunk))
    assert feed(core, b"abc", 1, True) == "bridge"


def test_core_exports_match_api_14():
    from pathlib import Path

    assert core.API == 14
    assert len(set(core.__all__)) == len(core.__all__)
    expected = Path(__file__).with_name("native_cases") / "api14.txt"
    assert sorted(name for name in dir(core) if not name.startswith("_")) == expected.read_text(encoding="utf-8").splitlines()


def test_shared_mcp_rules_and_public_fields(golden):
    tool = {"name": "artifact_upload", "_meta": {"studio/chat-files": {"max_bytes": 17},
                                                "studio/confirm": {"message": "Стоп"}}}
    assert core.upload_hint([None, {}, tool]) == 17
    assert core.upload_hint([{"name": "artifact_upload"}, tool]) is None
    for confirm in (None, "never", "true", "false", "{", '{"when":[{}]}'):
        rule = {"open_world": 0, "confirm": confirm}
        hints = golden(core.mcp_effective, tool, rule, {"artifact_upload"}, 300, 16)
        assert not hints["open_world"]
        assert (hints["confirm"] is None) == (confirm == "never")
    row = dict(id=1, name="example", user_id=None, enabled=1, url="https://example.test", protected=1, dialog_default=1)
    public = golden(core.mcp_card, row, False)
    assert public["url"] == "" and "protected" not in public
    assert golden(core.mcp_card, row, True)["protected"]
