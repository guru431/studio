"""Чтение страниц без обратных вызовов, бюджет архива и список обработчиков."""
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def _same(function, *args):
    value = getattr(core, function)(*args)
    assert value == getattr(reference, function)(*args)
    return value


class _Object(dict):
    def get_object(self):
        return self

    def extract_text(self):
        return self.get("text", "")


def test_pdf_selection_stops_at_budget_and_checks_nested_resources():
    image = _Object({"/Subtype": "/Image"})
    resources = _Object({"/XObject": _Object(a=image)})
    form = _Object({"/Subtype": "/Form", "/Resources": resources})
    scan = _Object({"/Resources": _Object({"/XObject": _Object(a=form)})})
    pages = [_Object(text=" и\u0306 "), _Object(), scan]
    assert _same("pdf_page_layers", pages, 1, None, False) == ["й", "", ""]
    assert _same("pdf_page_layers", pages, 1, 2, False) == [("й", False), ("", False), ("", True)]
    assert _same("pdf_page_layers", pages, 1, 2, True)[1] == ("", True)
    assert _same("pdf_page_layers", [pages[0], object()], 0, 5, True) is None
    assert _same("document_text", "pdf", ["A", "", "B"], 4, ValueError, "empty", "limit") == "A\n\nB"
    _same("document_text", "docx", "и\u0306", 1, ValueError, "empty", "limit")


def test_members_and_parts():
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("a", "123")
        archive.writestr("word/document.xml", "<d><p><t>Hello</t></p></d>")
        archive.writestr("ppt/slides/slide2.xml", "<d><t>Next</t></d>")
    with ZipFile(data) as archive:
        assert _same("document_member", archive, "a", 3, ValueError, "broken") == b"123"
        for api in (core, reference):
            with pytest.raises(ValueError, match="broken"):
                api.document_member(archive, "a", 2, ValueError, "broken")
        _same("office_word", archive, True, "", ElementTree.fromstring)
        _same("office_slide_text", archive, True, ElementTree.fromstring)
    _same("office_mail_text", "Mail", [("one", b"first"), ("two", b"second")])


def test_document_handlers_are_fixed():
    for kind in ("text", "kb_pdf", "fb2", "pdf_scan_pages", "pdf_layer_pages", "files", "pdf"):
        _same("document_handler", kind)
    for api in (core, reference):
        with pytest.raises(ValueError):
            api.document_handler("unknown")
