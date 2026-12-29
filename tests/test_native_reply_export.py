from pathlib import Path

from docx import Document
from docx.shared import Mm
from markdown_it.tree import SyntaxTreeNode
import pytest

from studio_native import core


def test_native_word_body_preserves_runs_tables_and_checked_relationships(golden):
    import chat_documents

    text = (
        "# Итог\n\n"
        "Абзац **жирный** *курсив* ~~убрать~~ & <test> \"текст\"   \nперенос.\n\n"
        "1. [**Ссылка**](https://example.test/a?x=1&b=2) и [без адреса](relative)\n"
        "2. [скрытая](https://user@example.test/)\n"
        "   - вложенный\n\n"
        "> Реплика `код`\n\n"
        "| А | Б | В |\n|---|---|---|\n| 100 ₽ | 😄 | *1* |\n\n"
        "---\n\n```\nx\ty\n1<2 & 2>1\n```\n"
    )

    def render(api):
        document = Document()
        section = document.sections[0]
        section.page_width = Mm(210)
        section.left_margin = section.right_margin = Mm(20)
        api.reply_word_body(document, SyntaxTreeNode(chat_documents.PARSER.parse(text)).children)
        links = [relation.target_ref for relation in document.part.rels.values() if relation.is_external]
        return document._element.body.xml, links

    actual = golden.check("result", render(core))
    assert actual[1] == ["https://example.test/a?x=1&b=2"]
    assert core.reply_remaining_formats({"pdf", "docx"}, [("text.PDF",), ("other",)]) == {"docx"}


def test_print_allowlist_and_environment(golden):
    tags = {"pre", "p"}, {"align", "style"}, {"text-align:center"}
    assert core.chat_print_tag("p", [("style", "text-align:center")], *tags) is None
    for tag, attrs in (("img", []), ("p", [("onclick", "")]), ("p", [("style", "background: url(a)")])):
        with pytest.raises(ValueError, match="pdf"):
            core.chat_print_tag(tag, attrs, *tags)
    assert core.chat_print_html("A<pre>Б</pre>") == 'A<pre style="white-space:pre-wrap;overflow-wrap:anywhere">Б</pre>'
    env = {"LANG": "test", "MD2PDF_BROWSER": "local", "OTHER": "private"}
    for browser in (None, Path("offline")):
        result = golden(core.chat_pdf_env, env, Path("tmp"), 45, browser)
        assert "OTHER" not in result


def test_archive_token_lifetime_per_owner_and_byte_count():
    def held(api):
        archives = {"a": (1, "id", "ru", 5.), "b": (2, "c", "en", 3.), "c": (2, "d", "en", 4.)}
        api.chat_archive_create(archives, "d", 1, "id", "ru", 10., (6., 1))
        assert not api.chat_archive_lookup(archives, "d", 2, 10., 6.)
        assert not api.chat_archive_lookup(archives, "d", 1, 17., 6.)
        assert api.chat_archive_lookup(archives, "d", 1, 16., 6.)
        return list(archives.items())
    assert held(core) == [('c', (2, 'd', 'en', 4.0)), ('d', (1, 'id', 'ru', 10.0))]
    assert core.chat_archive_size(b"xx", [("a", "path", 20), ("b", None, None)]) == 22
    before = core.chat_archive_crc(b"abc", 0)
    assert before == 891568578
    import zlib
    assert core.chat_archive_crc(b"def", before) == zlib.crc32(b"abcdef")
