"""Попиксельное сравнение с Pillow и состояния повторного распознавания."""
from random import Random

from PIL import Image
import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


def test_ink_reproduces_two_pass_box_blur_including_borders():
    rng = Random(31)
    for w, h in ((99, 123), (100, 177), (180, 193), (227, 233)):
        random = rng.randbytes(w*h)
        for data in (random, bytes(p // 2 for p in random), bytes(239 if p & 1 else 221 for p in random)):
            for deskew in (True, False):
                expected = reference.scan_ink(data, (w, h), deskew)
                assert core.scan_ink(data, (w, h), deskew) == expected
    for size in ((0, 0), (600, 700), (177, 175)):
        with pytest.raises(ValueError, match="mask"):
            core.scan_ink(b"", size, True)


def test_levels_and_white_background_for_transparent_scans():
    for low, high in ((0, 1), (12, 122), (80, 175), (170, 182), (171, 218), (17, 255), (0, 255)):
        im = Image.frombytes("L", (high-low+1, 1), bytes(range(low, high+1)))
        assert core.scan_levels(im) == reference.scan_levels(im)
    for mode in ("RGB", "RGBA", "L", "LA", "P"):
        im = Image.new(mode, (5, 6))
        if mode == "P":
            im.info["transparency"] = 0
        assert core.scan_rgb(im, None) == reference.scan_rgb(im, None)


def test_review_spends_retries_only_on_new_requests_and_keeps_originals():
    def run(module):
        review = module.ScanReview(2, 250, ("truncated", "short"))
        events = []
        for text, failure, glyphs, variant, compact, answer in (
                ("", ValueError("bad"), 300, False, True, None),
                ("первая", ValueError("bad"), 12, True, False, "вторая"),
                ("первая", None, 300, False, False, "первая\n" + "слово " * 34),
                ("маленькая", None, 300, True, False, None)):
            if review.suspicious(text, failure, glyphs):
                events.append(review.retry(variant, compact, glyphs))
            events.append(review.choose(text, failure, answer, glyphs))
        events.append(review.retries)
        heading = "ВЫБОР СРОКОВ ВЫДАЧИ ПОРУЧЕНИЯ"
        events.extend(review.heading(t) for t in (None, "текст", heading, heading))
        events.append(review.page(5, "текст", "check", "Текст"))
        events.append(review.page(6, None, "failed", None))
        events.append(review.fresh)
        return events

    data = run(core)
    assert data == run(reference)
    assert data[0] is False and data[-1] == {5} and data[-5] and data[-4] is None


def test_wait_limit_ignores_own_scan_and_keeps_display_time():
    for module in (core, reference):
        initial = module.scan_wait(None, 1.5, False, 120)
        reset = module.scan_wait(initial, 121.5, True, 120)
        assert module.scan_wait(reset, 241, False, 120) == (1.5, 121.5)
        with pytest.raises(ValueError, match="2 минут"):
            module.scan_wait(reset, 241.5, False, 120)
        assert module.scan_external({"job": 2}, {"done": 4}, 4, "job")
        assert not module.scan_external({"job": 2}, {"done": 4}, 2, "job")
        pages = [dict(state="layer", media_id=None), dict(state="waiting", media_id="one")]
        assert module.scan_repeat_files(None, pages) == (["one"], [None, "one"])
        assert module.scan_repeat_files("pdf", pages) == (["pdf"], [None, "one"])
