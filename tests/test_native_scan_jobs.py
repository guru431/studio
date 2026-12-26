"""Страницы OCR от повторной попытки до разметки PDF."""
from studio_native import core, reference


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected
    return result


def test_scan_upload_and_reprocessing():
    for value in [" 23\t", "023", "+123", "１", "9"*19, "9"*20, ""]:
        same("document_integer", value, 19)
    for files in [[("t", b"II*\x00")], [("t", b"MM\x00*")], [("x", b"%PDF-")],
                  [("text.PDF", b"x")], [("photo.jpg", b"jpeg")]]:
        same("scan_input", files)
    pages = same("scan_waiting", range(2, 4), ["m1", "m2"])
    assert same("scan_waiting", [1], None)[0]["media_id"] is None
    pages += [{"n": 4, "state": "layer", "text": "уже есть"}]
    ready, rows = same("scan_rows", "id", 1, pages)
    assert ready == 1 and rows[-1] == ("id", 1, 4, None, "layer", "уже есть")
    pages[0].update(state="failed")
    assert same("scan_retry", pages[:2]) == ([2, 3], 1)
    repeated = same("scan_repeat", pages)
    assert repeated[0]["state"] == "waiting" and repeated[-1]["text"] == "уже есть"


def test_scan_layer_uses_flow_for_user_edits():
    flow = 1000, 50, 25, 9
    page = {"state": "done", "text": "# Заголовок\nслова", "recognized": None, "boxes": '[["старое",1,2,3,4]]'}
    assert same("scan_layer_lines", page, flow) == [("старое", (1, 2, 3, 4))]
    page["recognized"] = "старое"
    assert same("scan_layer_lines", page, flow)[0][0] == "Заголовок"
    assert not same("scan_layer_lines", {"state": "waiting"}, flow)


def test_scan_text_pages_and_corrections():
    pages = [dict(n=1, state="done", text="Итог", detail=None, media_id=None, edited=0),
             dict(n=2, state="done", text="правка", detail="?", media_id="id", edited=1)]
    assert same("scan_items", pages)[1]["edited"] is True
    assert same("scan_text", pages) == "Итог\n\nправка"
    blocks = [{"type": "text", "text": "  A"}, {"type": "text", "text": 1}, {"type": "text", "text": "Б "}]
    assert same("scan_mcp_text", blocks) == "A\nБ"
    assert same("scan_short", "<b>A&amp;Б</b>", 250, 250)
    line = "Укажите ваш почтовый адрес."
    pages = [dict(n=i, text=line, detail=None, recognized=None) for i in range(1, 4)]
    pages[0].update(text=line.replace("почтовый", "пoчтовый"), detail="short")
    assert same("scan_corrections", pages, {1}, ("short",), "check") == [(line, "short", 1)]
    pages[2]["recognized"] = "до правки"
    assert same("scan_corrections", pages, {1}, ("short",), "check") == []
