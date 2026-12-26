"""Форматы справочников и каталогов, без сетевых обращений."""
from collections import OrderedDict
from xml.etree import ElementTree

import pytest

from studio_native import core, reference


def same(name, *args):
    expected = getattr(reference, name)(*args)
    result = getattr(core, name)(*args)
    assert result == expected
    return result


def test_daily_and_dynamic_xml():
    root = ElementTree.fromstring('<ValCurs Date="01.01.2025"><Valute ID="a"><CharCode>USD</CharCode>'
                                  '<Name>Доллар США</Name><Nominal>100</Nominal><Value>1,00</Value></Valute></ValCurs>')
    assert same("rate_snapshot", root, "доллар", False)[1]["rates"]["USD"] == {"nominal": 100, "rub": "1,00"}
    assert same("rate_snapshot", root, "доллар США", True) == (None, {"USD": "a"})
    assert same("rate_snapshot", root, "GBP", True) == ("Курс не опубликован", {})
    many = ElementTree.fromstring("<ValCurs>" + "".join(
        f'<Valute ID="{i}"><CharCode>V{i}</CharCode><Name>Курс {i}</Name></Valute>' for i in range(11)) + "</ValCurs>")
    assert same("rate_snapshot", many, "*", True) == ("За период выберите до 10 валют", {})
    dynamic = ElementTree.fromstring('<ValCurs><Record Date="a"><Nominal>100</Nominal><Value>1,00</Value></Record>'
                                     '<Record Date="b"><Nominal>1</Nominal><Value>0,02</Value></Record></ValCurs>')
    assert same("rate_history", dynamic)["change"] == "0.01"
    assert same("rate_history", root) == {"rows": []}


def test_directory_codes_and_archive_parameters():
    for value in [" 123 ", "0042", "098", "１２３", "abc", "01234"]:
        same("mts_code", value, {123: {"desc": "Ошибка"}}, {123: "HTTP", 42: "запрос"})
    assert same("archive_books", "план")[-1] == ("fl[]", "item_size")
    for configured in [None, "movies,books,unknown", "series, books,series", ""]:
        kinds = same("catalogue_categories", configured)
        same("archive_torrents", "query", "all", kinds, 15)
    for user in [{}, {"downloads_limit": "4", "downloads_today": 9}, {"downloads_limit": 8}]:
        same("catalogue_quota", user)


def test_archive_links_and_cache_expiry():
    files = [{"name": "folder/x.pdf"}, {"name": "private.pdf", "private": True}, {"name": "Книга +.PDF"}]
    assert same("archive_book_path", files, "pdf", "id").endswith("%20%2B.PDF")
    assert same("catalogue_href", ["get.php?md5=a", "/x/get.php?md5=%42"], "b") == "/x/get.php?md5=%42"
    for implementation in (core, reference):
        with pytest.raises(ValueError):
            implementation.catalogue_href(["/other.php?md5=b"], "b")
        with pytest.raises(ValueError):
            implementation.archive_book_path(files[:2], "pdf", "id")
        saved = OrderedDict(((1, i), (2 if i == 30 else 3, [])) for i in range(258))
        implementation.catalogue_expire(saved, 2)
        assert len(saved) == 255 and next(iter(saved)) == (1, 2) and (1, 30) not in saved


def test_private_records_are_never_returned():
    rows = [{"private": True, "magnet": "hidden"}, {"magnet": "link&extra"}, {"_torrent": "link"}]
    for implementation in (core, reference):
        for i in (-1, 0, 1, 4):
            with pytest.raises(ValueError):
                implementation.torrent_target(rows, i)
    assert same("torrent_target", rows, 2) == ("link", None)
    assert same("torrent_target", rows, 3) == (None, "link")
    for raw in [b"no", b"d4:infodee", b"d4:infod"]:
        same("torrent_content", raw)
