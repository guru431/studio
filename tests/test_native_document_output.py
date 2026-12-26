"""Почтовые форматы, экспорт таблиц и история расшифровок."""
from email.message import EmailMessage
from io import BytesIO
import json
from types import SimpleNamespace

import pytest

import documents
import exports
from studio_native import core, reference


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected
    return result


def test_mail_alternatives_and_nested_attachments():
    msg = EmailMessage()
    msg["Subject"] = "Тема"
    msg.set_content("<p>Отчёт</p>", subtype="html")
    msg.add_attachment(b"", maintype="text", subtype="plain", filename="../данные.txt")
    nested = EmailMessage()
    nested.set_content("Письмо")
    msg.add_attachment(nested)
    body, files = same("mime_mail", msg, documents.clean_name)
    assert "Отчёт" in body and "<p>" not in body
    assert files[0] == ("1-данные.txt", b"") and files[1][1].endswith(b"\n")
    msg = EmailMessage()
    msg.set_content("Первый")
    msg.add_alternative("<b>Второй</b>", subtype="html")
    assert "Первый" in same("mime_mail", msg, documents.clean_name)[0]


def test_outlook_strings_html_and_date():
    folder = "__attach_version1.0_00001"
    fields = {
        "__properties_version1.0": bytes(32) + (0x00390040).to_bytes(4, "little") + bytes(4) + (150).to_bytes(8, "little"),
        "__substg1.0_0C1A001E": "Тест\0".encode("cp1251"),
        "__substg1.0_0037001F": "Тема\0".encode("utf-16-le"),
        "__substg1.0_10130102": b"<p>body</p>",
        folder + "/__substg1.0_3704001E": b"file.txt",
        folder + "/__substg1.0_37010102": b"data",
    }
    ole = SimpleNamespace(exists=fields.__contains__, openstream=lambda k: BytesIO(fields[k]),
                          listdir=lambda: [k.split("/") for k in fields])
    body, files = same("outlook_mail", ole, documents.clean_name)
    assert "From: Тест" in body and "1601-01-01T00:00:00.000015+00:00" in body and body.endswith("body")
    assert files == [("1-file.txt", b"data")]


def test_workbook_order_and_csv_index():
    grid = exports._grid([[("А", 2, 1, True)], [("Я", 1, 1, False), ("1", 1, 1, False)]])
    for function, label in [("write_workbook", "Table {}"), ("write_csv_tables", "Счёт")]:
        expected, actual = {}, {}
        args = [grid, grid], label, [(1, "Тест"), (4, "")], True
        getattr(reference, function)(*args, expected.__setitem__)
        getattr(core, function)(*args, actual.__setitem__)
        assert list(actual.items()) == list(expected.items())
        assert list(actual)[-1] == ("index.csv" if function == "write_csv_tables" else "xl/worksheets/sheet3.xml")


def test_slide_images_charge_each_name_once():
    for implementation in (core, reference):
        sizes = {}
        x, y, w, h = implementation.slide_picture(sizes, "image", 500, 500, (2000, 1000))
        assert w == 4.4 and h == 2.2 and x + w/2 == 10.2 and y + h/2 == 4.15
        implementation.slide_picture(sizes, "image", 499, 500, (1000, 2000))
        with pytest.raises(ValueError):
            implementation.slide_picture(sizes, "other", 2, 500, (40, 100))


def test_transcript_source_and_attachment_roles():
    row = dict(id="abc", user_id=4, status="completed", server_id=11, server="Источник", tool="speech")
    files = [dict(id="doc", mime="text/plain"), dict(id="first", mime="audio/mp3", download_name="Тема.mp3"),
             dict(id="second", mime="audio/wav", download_name="Другой.wav")]
    saved = {"turns": [{"speaker": "N", "text": "Первая"}, {"speaker": "N", "text": " вторая "}]}
    item = same("legacy_transcript", row, saved, True, files, 200)
    assert item["playback"] == "first" and item["attachments"] == [("abc", 4, "doc"), ("abc", 4, "second")]
    assert item["text"] == "Первая вторая" and item["speakers"] == 1 and item["source"]["protected"] is True
    assert same("legacy_transcript", row, {}, False, [], 200)["state"] == "error"
    assert same("legacy_transcript", dict(row, status="cancelled"), {"text": "Итог"}, True, [], 200)["state"] == "cancelled"


def test_speaker_names_use_casefold_and_stop_at_limit():
    rows = [{"edits": json.dumps({"names": {"1": "Ёж", "2": "A"}})},
            {"edits": json.dumps({"names": {"1": "ёж", "2": "В"}})}, {"edits": "broken"}]
    assert same("speaker_names", rows, 3) == ["Ёж", "A", "В"]
    same("transcript_edits", None)
    same("transcript_edits", '{"speakers":{"1":"B"},"names":null,"speaker_count":2}')
    assert same("transcript_name", "%00и%CC%86✨.mp3", 2) == "й✨"
    for seconds in (None, True, 9, 20, 200):
        same("transcript_limits", 100, {"max_seconds": seconds}, 10, "ru")
