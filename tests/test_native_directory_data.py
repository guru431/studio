"""Форматы справочников и каталогов, без сетевых обращений."""
from collections import OrderedDict
from xml.etree import ElementTree

import pytest

from studio_native import core


def test_daily_and_dynamic_xml(golden):
    root = ElementTree.fromstring('<ValCurs Date="01.01.2025"><Valute ID="a"><CharCode>USD</CharCode>'
                                  '<Name>Доллар США</Name><Nominal>100</Nominal><Value>1,00</Value></Valute></ValCurs>')
    assert golden(core.rate_snapshot, root, "доллар", False)[1]["rates"]["USD"] == {"nominal": 100, "rub": "1,00"}
    assert core.rate_snapshot(root, "доллар США", True) == (None, {"USD": "a"})
    assert core.rate_snapshot(root, "GBP", True) == ("Курс не опубликован", {})
    many = ElementTree.fromstring("<ValCurs>" + "".join(
        f'<Valute ID="{i}"><CharCode>V{i}</CharCode><Name>Курс {i}</Name></Valute>' for i in range(11)) + "</ValCurs>")
    assert core.rate_snapshot(many, "*", True) == ("За период выберите до 10 валют", {})
    dynamic = ElementTree.fromstring('<ValCurs><Record Date="a"><Nominal>100</Nominal><Value>1,00</Value></Record>'
                                     '<Record Date="b"><Nominal>1</Nominal><Value>0,02</Value></Record></ValCurs>')
    assert golden(core.rate_history, dynamic)["change"] == "0.01"
    assert core.rate_history(root) == {"rows": []}


def test_directory_codes_and_archive_parameters(golden):
    for value in [" 123 ", "0042", "098", "１２３", "abc", "01234"]:
        golden(core.mts_code, value, {123: {"desc": "Ошибка"}}, {123: "HTTP", 42: "запрос"})
    assert golden(core.archive_books, "план")[-1] == ("fl[]", "item_size")
    for configured in [None, "movies,books,unknown", "series, books,series", ""]:
        kinds = golden(core.catalogue_categories, configured)
        golden(core.archive_torrents, "query", "all", kinds, 15)
    for user in [{}, {"downloads_limit": "4", "downloads_today": 9}, {"downloads_limit": 8}]:
        golden(core.catalogue_quota, user)


def test_archive_links_and_cache_expiry(golden):
    files = [{"name": "folder/x.pdf"}, {"name": "private.pdf", "private": True}, {"name": "Книга +.PDF"}]
    assert golden(core.archive_book_path, files, "pdf", "id").endswith("%20%2B.PDF")
    assert core.catalogue_href(["get.php?md5=a", "/x/get.php?md5=%42"], "b") == "/x/get.php?md5=%42"
    with pytest.raises(ValueError):
        core.catalogue_href(["/other.php?md5=b"], "b")
    with pytest.raises(ValueError):
        core.archive_book_path(files[:2], "pdf", "id")
    saved = OrderedDict(((1, i), (2 if i == 30 else 3, [])) for i in range(258))
    core.catalogue_expire(saved, 2)
    assert len(saved) == 255 and next(iter(saved)) == (1, 2) and (1, 30) not in saved


def test_private_records_are_never_returned(golden):
    rows = [{"private": True, "magnet": "hidden"}, {"magnet": "link&extra"}, {"_torrent": "link"}]
    for i in (-1, 0, 1, 4):
        with pytest.raises(ValueError):
            core.torrent_target(rows, i)
    assert core.torrent_target(rows, 2) == ("link", None)
    assert core.torrent_target(rows, 3) == (None, "link")
    for raw in [b"no", b"d4:infodee", b"d4:infod"]:
        golden(core.torrent_content, raw)
