"""Сверка обработки документов, выдачи «Знаний» и локализованных выгрузок."""
from copy import deepcopy
from datetime import date

import pytest

import exports
import knowledge
from knowledge_records import Lookup, SearchOptions
from studio_native import core, reference
from table_analysis import number

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    original = deepcopy(args)
    expected = getattr(reference, name)(*original)
    actual = getattr(core, name)(*args)
    assert actual == expected
    assert args == original
    return actual


def invalid(name, *args, error=ValueError):
    with pytest.raises(error) as expected:
        getattr(reference, name)(*deepcopy(args))
    with pytest.raises(error) as actual:
        getattr(core, name)(*args)
    assert actual.value.args == expected.value.args


def test_template_split_runs_and_merge_names():
    source = "✨{{ Дата }}  {{Пропуск}} /{{\n Код\t}} {{ Дата }}"
    found = set()
    fields = {"Дата": 123, "Код": "a\\b|c"}
    edits = same("template_edits", source, fields, found, False)
    assert found == {"Дата", "Пропуск", "Код"}
    assert [source[a:b] for a, b, _ in edits] == ["{{ Дата }}", "{{\n Код\t}}", "{{ Дата }}"]
    assert same("template_edits", source, fields, set(), True) == []
    rows = same("merge_rows", [["Код", "Дата"], [" .Я:1/?...", "9"], ["", ""]])
    assert same("merge_name", 2, rows[0], "{{ Код }}") == "Я_1__.docx"
    assert same("merge_name", 3, rows[1], " .{{Код}} ") == "003.docx"
    same("merge_name", 2, rows[0], "📆" * 123 + "{{Код}}")
    invalid("merge_rows", [["A", "A"]])
    invalid("merge_rows", [["A"]] * 1002)


def test_template_assignments_and_duplicates():
    text = "А: первая; ещё; Б=1:2=3\r\nВ: ;\n А = 9; Г: 4\nБ=1\nГ:"
    required = ["Б", "В", "А", "Г"]
    result = same("template_values", text, required, True)
    assert result == {"fields": required, "missing": ["В", "Г"], "duplicates": ["А", "Б"]}
    invalid("template_values", text, required, False)
    invalid("template_values", "А:один; Б=два", required, False)
    for value in ["А=x; \n Б= y;\tВ=3; Г=4", "А=1; ;=2;   =3", "А=;Б:7;В=8;Г = 90", "А=;  \n=3"]:
        same("template_values", value, [], True)
    assert same("template_values", "А=x; \n Б= y", ["А", "Б"], False) == {"А": "x", "Б": "y"}


def test_sheet_reports_ragged_rows_and_budget():
    data = [("План", 1, ["А", "Б"]), ("План", 2, ["100"]), ("План", 3, ["2", "1,23", "0"]),
            ("Цены", 2, ["Сумма"]), ("Цены", 3, ["7.4"])]
    assert list(same("sheet_reports", data, 6, number)["reports"]) == ["План", "Цены"]
    invalid("sheet_reports", data, 5, number)
    invalid("sheet_reports", [], 10, number)


def test_embedding_order_and_rerank_shape():
    for keys in [[2, 1, 0], ["10", "2", "1"], [2, 2, 1]]:
        data = [{"index": n, "embedding": [1, i]} for i, n in enumerate(keys)]
        same("embedding_batch", data, 3, knowledge._pack)
    for data in [None, [], [{"index": 1}], [{"embedding": [0]}]]:
        invalid("embedding_batch", data, 1, knowledge._pack)
    scores = [dict(index=1, relevance_score=".5"), dict(index=0, relevance_score=1)]
    assert same("rerank_scores", scores, 2) == [1, .5]
    for bad in [None, [], scores[:1], scores + scores, [{}], [dict(index=True, relevance_score=1)],
                [dict(index=-1, relevance_score=1)], [dict(index=2, relevance_score=1)],
                [dict(index=0, relevance_score="inf")], [dict(index=0, relevance_score="nan")]]:
        invalid("rerank_scores", bad, 2)


def test_chunk_overlap_and_visible_sources():
    assert same("join_chunks", [(1, "A🎯в"), (2, "🎯вCD"), (3, "CD")], 2) == "A🎯вCD"
    rows = [dict(id="a", created=0, intro="12.03.2023"), dict(id="b", created=1, intro=None),
            dict(id="c", created=2, intro="13.04.2024")]
    names = {"a": "<A> 2024-02-12.PDF", "b": "Б & В.txt", "c": "Текст.pdf"}
    opts = SearchOptions(kind=".Pdf", start=date(2024, 2, 12))
    assert same("knowledge_dates", rows, names, opts, lambda n: date(2020, 1, n+1)) == {
        "a": "2024-02-12", "c": "2024-04-13"}
    dates = same("knowledge_dates", rows, names, SearchOptions(), lambda n: date(2020, 1, n+1))
    hits = [knowledge.Hit(names["a"], 1, "[стр. 1]A", 0.3, "a"), knowledge.Hit(names["a"], 2, "B", 0.1, "a"),
            knowledge.Hit(names["b"], 3, "C", 0.1, "b")]
    view = same("hit_references", hits + hits, {"b": "x"}, knowledge._chunk_hash)
    assert len(view) == 3 and view[-1]["id"].startswith("attachment:x:")
    result = same("knowledge_result", "Q", hits, view, dates, lambda *_: ("[стр. 1]A[стр. 2]B",), "—")
    assert [item.get("page") for item in result["hits"]] == ["1", "2", None]
    assert same("knowledge_result", "Q", [], [], {}, lambda *_: None, "—")["text"] == "—"


def test_lookup_status_counts_pagination_and_maximum():
    docs = [dict(name="A.txt", id=id_, state="ready", uploaded=date(2024, 3, 5)) for id_ in "abc"]
    bases = [dict(name="Выбор", shared=True, documents=docs)]
    texts = {"a": "срок 28.02.2024\nсрок 29.02.2024\nсрок 06.03.2024",
             "b": "срок 07.03.2024\nсрок 01.03.2024", "c": None}

    def page(body, done):
        return same("record_page", bases, body, "2024-03-01", done, lambda i, _: texts[i], 20)

    result = page(Lookup(mode="deadlines", shared=True), set())
    assert (result["total"], result["overdue"], result["week"], result["pending"]) == (5, 2, 3, 1)
    first = result["items"][0]
    done = {(first["id"], first["key"])}
    for status in ("all", "open", "done", "overdue"):
        for reverse in (False, True):
            page(Lookup(mode="deadlines", status=status, recent=reverse, offset=1, limit=2), done)
            page(Lookup(mode="deadlines", status=status, recent=reverse, stable_order=True), done)
    assert not page(Lookup(mode="mentions", query="срок", kind="pdf"), done)["items"]
    for recent in (False, True):
        for mode in ("mentions", "person", "connections"):
            page(Lookup(mode=mode, query="срок", source=" вЫб ", recent=recent, limit=2), done)
    invalid("record_page", bases, Lookup(mode="mentions", query="срок"), "2024-03-01", set(),
            lambda i, _: texts[i], 1, error=OverflowError)


def test_record_export_includes_status_and_escapes_cells():
    items = [dict(date="2024-01-02", approximate=True, base="A", name="B", text="<x> & '\"",
                  people=["Петров", "Иванов"], objects=["Мир"], done=False, overdue=True)]
    for meetings in [False, True]:
        for english in [False, True]:
            rows = same("record_table", items, meetings, english)
            assert "&lt;x&gt; &amp; &#x27;&quot;" in same("record_html", rows, "table {}")


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_exports_translate_only_system_labels(lang):
    turns = [dict(start=0, end=2, speaker="Собеседник 1", label="Собеседник 1", text="A&B"),
             dict(start=3601.1, end=3602, speaker="Собеседник 2", label="Собеседник 1", text="Нет текста", system=True),
             dict(start=3603.5, end=3604, speaker=None, text="Свой текст")]
    pages = [dict(n=1, state="done", text="A"), dict(n=2, state="layer", text=None), dict(n=3, state="blank"),
             dict(n=4, state="failed", detail="Нет текста"), dict(n=5, state="failed", detail=None)]
    labels = lang, exports.ENGLISH, lambda text, lang: text if lang == "ru" else "<translated>"
    assert "Собеседник 2 · 1:00:01" in same("transcript_txt", turns, *labels)
    same("transcript_word", turns, "Title", *labels)
    same("transcript_captions", turns, [], (7, 84), *labels)
    same("scan_sections", pages, *labels)
    for seconds in (-7.3, 0, 65.2, 7200, 10**30):
        same("transcript_stamp", seconds)


def test_scan_pages_and_translation_metadata():
    import translate_text
    from types import SimpleNamespace

    source = "Страница 7\n\nПривет\n\nСтраница ８\n\nМир"
    pages = [dict(n=7, state="done", detail="warning"), dict(n=8, state="layer", detail=None),
             dict(n=9, state="failed", detail="failed")]
    assert same("scan_sample", source) == "Привет\n\nМир"
    assert same("scan_notice", source, pages) == (2, True)
    assert same("unread_scan", pages) is None
    assert same("unread_scan", pages[2:]) == "failed"
    same("unread_scan", [dict(state="blank"), dict(state="failed", detail=""), *pages[2:]])
    glossary = [SimpleNamespace(term=" a\t b", translation=" один\nдва "), SimpleNamespace(term="", translation="")]
    assert same("glossary_pairs", glossary) == [("a b", "один два")]
    invalid("glossary_pairs", [SimpleNamespace(term="\n", translation="extra")])
    for args in [dict(text="e\u0301", target_language="ru"), dict(text="я", source_lang=None, target_lang="ru"),
                 dict(text="OK", source_language="ru", target_lang="en"), dict(text=[], target_lang="xx"),
                 dict(text=" \r\n ", target_lang="ru"), dict(text="long" * 20, target_lang="en")]:
        same("translation_metadata", args, "auto", {"ru", "en"}, 20, translate_text.normalize)


def test_subtitles_per_occurrence_timing_and_word_boundaries():
    waiting = [dict(source=src, n=n, box='{"budget":%s}' % budget) for n, (src, budget) in enumerate(
        [("A", 18), ("A", 100), ("B", 3), ("C", 0), ("A", 5), ("D", 1)], 1)]
    unique, firsts = same("subtitle_plan", waiting)
    assert firsts == [1, 1, 3, 4, 1, 6]
    assert len(unique) == 4
    cached = {1: "В настоящее время для того чтобы", 3: "В связи с тем, что xв настоящее время",
              4: "в настоящее время", 6: "В том случае, если нужно."}
    for lang in ["ru", "en"]:
        same("subtitle_updates", waiting, firsts, cached, lang)


def test_scan_payload_and_partial_markdown():
    for compact in (True, False):
        same("scan_request", "model", "YWJjZA==", "text", 100, compact)
        same("translation_request", "model", "system", "text", .2, 300, compact)
        for text, reason in [("Done", "stop"), ("\x60\x60\x60markdown\nA\n\x60\x60\x60", None),
                             ("абв " * 60, "length"), ('[{"layout_type":"table"}]', None), (None, "stop"),
                             ([], "length"), (("Повтор одной строки\n") * 10, "stop")]:
            data = (dict(markdown=text, finish_reason=reason) if compact else
                    dict(choices=[dict(message={"content": text}, finish_reason=reason)]))
            for markdown in (True, False):
                same("scan_response", data, compact, markdown, "empty", "repeat")
    same("scan_response", {"choices": [{}]}, False, True, "", "")


def test_translation_stream_deltas_and_precise_stop_reason():
    import json

    def send(**choice):
        return "data: " + json.dumps(dict(choices=[None, choice]))

    def run(backend, tail):
        stream = backend.TranslationStream()
        lines = [": comment", "data: {", "data: null", "data: [0]", send(delta={"content": "⏳"}),
                 send(delta={"content": 7}), send(delta={"content": "небо"}), *tail]
        output = []
        try:
            for line in lines:
                pieces = stream.feed(line)
                output.append(pieces)
                if pieces is None:
                    break
            return output, stream.finish()
        except (OverflowError, ValueError) as exc:
            return output, type(exc), exc.args

    for tail in [[], ["data: [DONE]"], [send(finish_reason="stop")],
                 [send(finish_reason="content_filter"), "data: [DONE]"],
                 [send(finish_reason="length"), "data: [DONE]"], ['data: {"error": {"message":"Отказ"}}'],
                 [send(finish_reason="x"*90)], ['data: {"error": "Отказ"}']]:
        assert run(core, tail) == run(reference, tail)


def test_file_rpc_notifications_errors_and_catalog():
    import aitools_api as api

    tools = same("file_catalog", api.FILES, api.PDF, api.PdfOptions.model_json_schema())
    assert len(tools) == 27
    request = dict(jsonrpc="2.0", method="ping", id=0)
    for rpc in [None, [], {}, dict(request, id=True), dict(request, params=None),
                dict(jsonrpc="2.0", method="notifications/initialized"),
                dict(request, method="prompts/get", params={"name": []}),
                *(dict(request, id="42", method=method, params={"name": "compare"})
                  for method in ["initialize", "ping", "tools/list", "tools/call", "prompts/list", "prompts/get", "?"])]:
        same("file_rpc", rpc, api.PROTOCOL, api.PROMPTS, lambda: iter(tools))


def test_file_limits_and_validated_names():
    import aitools_api as api
    from documents import clean_name

    item = dict(name="документ.txt", data="YQ==")
    inputs = dict(files=[item])
    result = same("file_arguments", "read_document", inputs, api.FILES, api.PDF, 3, clean_name)
    assert result == ([("документ.txt", b"a")], {})
    for args in [dict(files=[]), dict(files=[item]*3), dict(files=[dict(item, name="/file.txt")]),
                 dict(files=[dict(item, name="a" * 181)]), dict(inputs, secret=""), dict(inputs, options=42)]:
        invalid("file_arguments", "read_document", args, api.FILES, api.PDF, 1024, clean_name)
    invalid("file_arguments", "read_document", inputs, api.FILES, api.PDF, 2, clean_name)
    invalid("file_arguments", "run_python", inputs, api.FILES, api.PDF, 30, clean_name)
    files = [("a.txt", b"a"), ("b.txt", b"b")]
    same("file_collection", files, "📄", 2)
    invalid("file_collection", files, "", 1)
    main = ("main.py", b"pass")
    same("python_inputs", [*files, main], clean_name)
    for bad in [files, [files[0], files[0], main], [("../a.txt", b"x"), main], [("main.py", b"")]]:
        invalid("python_inputs", bad, clean_name)
    same("python_result", [7, "📄" * 65537, "error", [["out.txt", "YQ=="]]], clean_name)
    for bad in [[True, "", "", []], [1, "", "", [["../a", ""]]], [1, "", "", [["x", ""]] * 51]]:
        invalid("python_result", bad, clean_name)


def test_image_job_and_output_match_request():
    for key in ["", "a" * 101, "ü", "42/"]:
        invalid("face_job", {"prompt_id": key})
    same("face_job", {"prompt_id": "job_4-2"})
    ident = "studio-test"
    for filename in ["studio-test_0123_.png", "studio-test_0.png", "studio-test_1.png\n",
                     "studio-test_0__.png", "other_1.png", "studio-test_０.png"]:
        info = {"outputs": {"4": {"images": [{"type": "output", "filename": filename}]}}}
        if filename in ("studio-test_0123_.png", "studio-test_0.png"):
            same("face_output", info, ident)
        else:
            invalid("face_output", info, ident)


def test_archive_counts_size_names_and_regular_files_only():
    from types import SimpleNamespace
    import tarfile

    book = SimpleNamespace(filename="book.FB2", file_size=7, is_dir=lambda: False)
    folder = SimpleNamespace(filename="images/", file_size=0, is_dir=lambda: True)
    image = SimpleNamespace(filename="images\\item.png", file_size=5, is_dir=lambda: False)
    members = [folder, image, book]
    same("check_package", members, 12)
    invalid("check_package", members, 11)
    invalid("check_package", [book, book], 20)
    same("fb2_entry", members, 7)
    invalid("fb2_entry", members, 6)
    invalid("fb2_entry", [folder], 10)
    assert same("zip_entries", members, 2)[0][0] == "images/item.png"
    invalid("zip_entries", members, 1)

    def entry(name, size, kind):
        return SimpleNamespace(name=name, size=size, isfile=lambda: kind == tarfile.REGTYPE,
                               isdir=lambda: kind == tarfile.DIRTYPE)

    items = [entry("folder", 0, tarfile.DIRTYPE), entry("./folder/file", 2, tarfile.REGTYPE)]
    assert same("tar_contents", items, 2, 2, lambda _: b"ok") == [("folder/file", b"ok")]
    for invalid_items in [items * 2, [entry("x", -1, tarfile.REGTYPE)], [entry("x", 5, tarfile.REGTYPE)],
                          [entry("link", 0, tarfile.SYMTYPE)]]:
        invalid("tar_contents", invalid_items, 2, 2, lambda _: b"", error=OverflowError)


def test_office_xml_preserves_runs_and_table_properties():
    from lxml import etree
    import documents

    w = documents.W
    data = f'<doc xmlns:w="{w[1:-1]}"><w:p><w:t>Один</w:t><w:delText>Два</w:delText><w:t> Три</w:t></w:p>' \
           '<w:tbl><w:tblPr/></w:tbl><w:p><w:t/></w:p></doc>'

    def process(backend, rich):
        parts = []
        root = etree.fromstring(data)
        assert backend.word_xml(root, w) == "Один Три\n"
        backend.office_edit(root, ".docx", "word/document.xml", rich,
                            lambda nodes, text: parts.append((len(nodes), text)), w, etree.SubElement)
        return parts, etree.tostring(root)

    for rich in (True, False):
        assert process(core, rich) == process(reference, rich)
    notes = f'<notes xmlns:w="{w[1:-1]}"><n w:id="7"><w:t>A</w:t><w:t>B</w:t></n></notes>'
    same("word_notes", ["word/comments.xml"], lambda _: etree.fromstring(notes), w)


def test_xml_book_and_slides():
    from xml.etree.ElementTree import fromstring

    fb2 = fromstring("<book><title-info><book-title>A</book-title><author><n> Б </n> <f>В</f></author></title-info>"
                     "<p>M<i>i</i>x</p><p>Two</p></book>")
    opf = fromstring('<book><metadata><title>A</title><creator>Z</creator></metadata><item id="a" href="b.html"/>'
                     '<itemref idref="a"/></book>')
    for backend in (reference, core):
        assert backend.book_metadata(fb2, True) == "A · Б В"
        assert backend.book_metadata(opf, False) == "A · Z"
        assert backend.fb2_text(fb2) == "Mix\nTwo"
        assert backend.epub_sections("doc/root.opf", opf) == ["doc/b.html"]
    entries = {"ppt/slides/slide2.xml": "<s><t>B</t></s>", "ppt/slides/slide1.xml": "<s><t>A</t></s>",
               "ppt/slides/_rels/slide2.xml.rels": '<r><x Type="a/notesSlide" Target="../notesSlides/n.xml"/></r>',
               "ppt/notesSlides/n.xml": "<s><t>N</t></s>"}
    for detailed in (True, False):
        same("slide_sections", list(entries), lambda p: fromstring(entries[p]), detailed)
    same("csv_sample", [["a\n\nb", "c"], ["\tx\r\n"], ["ignore"]], 2)


def test_history_page_stops_after_first_unseen_extra_and_preserves_order():
    rows = [dict(doc=i, item=item, section=section, part=str(i), model=model, created=10)
            for i, (item, section, model) in enumerate([
                ("old", "chat", "m"), ("one", "chat", "m"), ("one", "chat", "m"),
                ("one", "photo", "f"), ("two", "chat", "m"), ("old", "chat", "m"),
                ("three", "chat", "m"), ("four", "chat", "m")])]
    page, more = same("search_page", rows, {"old"}, 3)
    assert more and [row["doc"] for row in page] == [1, 3, 4]
    cursor = iter(rows)
    assert core.search_page(cursor, {"old"}, 3) == (page, True)
    assert next(cursor)["doc"] == 7
    assert same("search_groups", page, "doc") == {"chat": [1, 4], "photo": [3]}
    same("search_groups", page, "model")
    details = {1: dict(message="x", title="\n  📄\xa0пример \t", attachment="Фото.txt"),
               3: dict(title=None, thumbnail="thumb"), 4: dict(title="    ")}
    items = same("search_items", page, details, {1: "\x02x\x03"}, 5)
    assert items[0]["href"] == "chat/one?m=x" and items[0]["title"] == "📄 при…"
    assert items[1]["href"] == "photo?id=one" and items[1]["thumbnail_id"] == "thumb"
    assert items[2]["href"] == "chat/two" and items[2]["title"] == "Новый диалог"
    assert same("search_nfc", [(1, "chat", "one", "a", 1, None, 2, "е\u0308"),
                               (2, "chat", "two", "a", 1, None, 2, "ё")]) == [(1, "chat", "one", "a", 1, None, 2, "ё")]
