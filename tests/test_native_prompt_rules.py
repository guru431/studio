"""Контракты каталога шаблонов, имён руководств и импортов PWA."""
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_prompt_revisions_and_required_fields():
    for version in (None, "00000000", "99999999"):
        assert core.prompt_version(version) == reference.prompt_version(version)
    for version in ("", "1234567", "123456789", "12345678\n", "１２３４５６７８", "../a/b/c"):
        for impl in (reference, core):
            with pytest.raises(ValueError, match="invalid version"):
                impl.prompt_version(version)
    for names in ([], ["ocr.00000003.json", "ocr.00000009.json"], ["ocr.99999999.json"]):
        assert core.prompt_history(names) == reference.prompt_history(names)
    fields = ("max_chars", "length", "text")
    required = ("text", "max_chars")
    assert core.prompt_fields(fields, required) == reference.prompt_fields(fields, required)


def test_guide_names_and_sections():
    for title, name in (("  Заголовок ", "Текст"), (" \t", "А\x00Б\u00a0В"), ([], 2),
                        ("\x00", "Другое"), ("  🚲\u200b🛴 \n", ""), ("\ud800X", "")):
        item = {"title": title, "name": name, "uri": "guide://user"}
        assert core.guide_name(item, 3) == reference.guide_name(item, 3)
    servers = [None, {"sid": 4}, None, {"sid": 1}]
    titles = ["Дубль", "Дубль", "Справка"]
    assert core.guide_index(titles, servers) == reference.guide_index(titles, servers)


def test_static_targets_keep_local_order():
    source = ('import "./same.js";\nimport "../other.js";\nimport "/static/js/abs.js";\n'
              'import "https://example.org/ext.js";\nimport "/skip";\nimport("./lazy.js");')
    assert core.static_targets(source) == reference.static_targets(source) == [
        (False, "./same.js"), (False, "../other.js"), (True, "js/abs.js")]
