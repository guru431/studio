from types import SimpleNamespace

import pytest

from studio_native import core


def test_scan_page_plans_and_partial_results(golden):
    for stage in ("жду карту", "готовлю"):
        golden(core.document_stage, stage, 65.2)
    assert core.scan_progress("a.b.pdf", 18) == ('a.b', 4)
    assert core.scan_box_rows([SimpleNamespace(text="текст", box=(1, 3, 5, 6))]) == [['текст', 1, 3, 5, 6]]
    for src in (True, False):
        for state in ("blank", "done", "failed"):
            golden(core.scan_page_ref, {"n": 12, "state": state, "media_id": None}, src)
    for result in ("", "word"):
        for failure in (None, ValueError("error")):
            golden(core.scan_attempt, result, failure, True, 2, ("part", "short"))
    for name, args in (("scan_mcp_result", ("", 4, "нет")), ("scan_mcp_result", ("a"*5, 4, "нет")),
                       ("scan_edited", (" \n ", 5)), ("scan_edited", ("я"*1001, 1000))):
        with pytest.raises(ValueError) as caught:
            getattr(core, name)(*args)
        golden.check("error_args", caught.value.args)
    assert core.scan_edited("\x1dТекст \n", 10) == 'Текст'


def test_tiff_selected_pages_and_accumulated_limit(golden):
    from PIL import Image
    image = Image.new("RGB", (4, 3))
    for limits in ((10, 4, 100), (12, 4, 20), (12, 4, 36)):
        golden(core.scan_tiff, image, [1], "x.tiff", limits, lambda im: im, lambda im: im.tobytes())
    for types in ([], ["PNG"]):
        golden(core.scan_uploads, [("x.pdf", b"pdf")], types, {"PNG": "image/png"})


def test_reader_prefers_first_proxied_non_s06(golden):
    links = [SimpleNamespace(connection=SimpleNamespace(s06=s06, proxied=proxied), models=[name])
             for name, s06, proxied in [("s", True, True), ("a", False, False), ("b", False, True)]]
    default = (links[0].connection, "s")
    assert golden(core.photo_reader, links, default)[1] == "b"
    assert golden(core.photo_reader, links[:-1], default)[1] == "a"
    assert core.photo_reader(links, None) is None
    with pytest.raises(ValueError):
        core.photo_reader(links[:1], default)
