from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def same(name, *args):
    result = getattr(core, name)(*args)
    assert result == getattr(reference, name)(*args), (name, args)
    return result


def test_template_across_nodes_and_sorted_missing_keys():
    for lib in (core, reference):
        nodes = [ET.fromstring("<t>До {{Д</t>"), ET.fromstring("<t>ата}} после</t>")]
        fields, found = {"Дата": "число"}, set()
        lib.fill_nodes(nodes, "".join(n.text for n in nodes), fields, found, False)
        assert [node.text for node in nodes] == ["До число", " после"]
        assert lib.filled_document(found, fields, False, b"file") == b"file"
        assert lib.filled_document(found, {}, True, b"") == ["Дата"]
        with pytest.raises(ValueError, match="А, Б"):
            lib.filled_document(found | {"Б", "А"}, fields, False, b"")
        with pytest.raises(ValueError, match="нужны поля"):
            lib.filled_document(set(), {}, True, b"")


def test_layout_replay_preserves_spaces_and_rejects_wrong_units():
    for lib in (core, reference):
        node = ET.fromstring("<t> test </t>")
        reader = lib.LayoutEditor(".docx", None)
        reader([node], node.text)
        assert reader.finish(b"") == [{"source": "test", "box": {"layout": ".docx"}}]
        for pairs, error in (([], StopIteration), ([("other", "ok")], ValueError),
                             ([("test", "ok"), ("extra", "text")], ValueError)):
            editor = lib.LayoutEditor(".docx", pairs)
            with pytest.raises(error):
                editor([node], " test ")
                editor.finish(b"")
        node.text = " test "
        editor = lib.LayoutEditor(".docx", [("test", " хорошо")])
        editor([node], node.text)
        assert editor.finish(b"x") == b"x"
        assert node.text == " хорошо "


def test_pdf_and_srt_units():
    layer = SimpleNamespace(count_rects=lambda: 2, get_rect=lambda i: (0, 0, i, 8),
                            get_text_bounded=lambda *rect: " слово ")
    for lib in (core, reference):
        reader = lib.LayoutEditor(".pdf", None)
        reader.page(layer, None, None)
        assert reader.finish(b"") == [{"source": "слово", "box": {"layout": ".pdf"}}]
        ops = []
        canvas = SimpleNamespace(setFillColorRGB=lambda *a: None, setFont=lambda *a: None,
                                 rect=lambda *a, **k: None, drawString=lambda *a: ops.append(a))
        lib.LayoutEditor(".pdf", [("слово", "word")]).page(layer, canvas, lambda *args: 1)
        assert ops == [(0., 3.7, "word")]
        editor = lib.LayoutEditor(".srt", [("One", "Раз")])
        assert editor.finish(editor.subtitles("1\n00:00:01,000 --> 00:00:02,000\nOne\n", True, str)).decode().endswith("One\nРаз\n")
    for pages in ([("одна", False), ("", False), ("другая", False)], [("", True)]):
        same("translation_layer", pages)
    parts = [{"n": 2, "source": "ещё"}, {"n": 3, "source": "текст"}]
    same("translation_batch", parts, 6)
    same("translation_sources", parts)
