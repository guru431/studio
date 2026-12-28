"""Подготовка входных файлов и защиты при выдаче «Медиа»."""
import pytest

from studio_native import core, reference


def same(fn, *args):
    out = getattr(core, fn)(*args)
    assert out == getattr(reference, fn)(*args)
    return out


def test_private_preview_and_chat_records():
    types = {".mp3": "audio/mpeg"}
    for name in ("б.МР3", "тест.MP3", "archive.dat", "фото.png"):
        for preview in (True, False):
            same("library_response", name, preview, types)
        same("media_transcribe_type", name, types, {".png": "image/png"})
    for index in (-1, 0, 1, None, 2**80):
        same("media_result_name_at", ["путь/к/файлу.txt"], index)
    same("media_chat_record", "id", "chat", 7, "файл", "audio/mp3", 9, "mid", 2.)


def test_input_limits_and_replacement():
    files = {"a": {"path": "папка/файл", "size": 1}}
    same("library_source_list", files, 1)
    assert same("media_upload_limit", 8, 1, 1, True, [1, 2]) == 5
    assert same("media_upload_limit", 8, 1, 1, False, [1, 2]) is None
    for job in ({"kind": "edit"}, {"kind": "edit", "sources": ["a"]},
                {"kind": "download", "download": {"cookies": True}}, {"kind": "doctor-edit"}):
        same("media_required_input", job)
    for name, args in (("library_change_name", ("mkdir", "a/b", [])),
                       ("library_change_name", ("delete", "", [])), ("library_source_list", ({}, 2)),
                       ("library_source_list", (files, 0))):
        with pytest.raises(ValueError) as expected:
            getattr(reference, name)(*args)
        with pytest.raises(ValueError) as result:
            getattr(core, name)(*args)
        assert result.value.args == expected.value.args


def test_media_confirmation_and_cache():
    for confirmed in (False, True):
        for key in ("STUDIO_PLAYLIST_MAX_ITEMS", "STUDIO_PLAYLIST_CONFIRM_ITEMS", "STUDIO_CLIP_MAX_SECONDS"):
            same("media_confirm", {"urls": ["a", "b"]}, confirmed, {key: "1"})
    worker = {"versions": {"ffmpeg": "1"}}
    for mode in ("configured", "direct"):
        same("media_resume_error", {"proxy": mode, "translate": True}, worker, lambda: None)
    for module in (core, reference):
        cache = {}
        assert module.media_release_cache(cache, worker, "ffmpeg", 10., "2")["latest"] == "2"
        assert module.media_release_cache(cache, worker, "ffmpeg", 309., None)["installed"] == "1"
        assert module.media_release_cache(cache, worker, "ffmpeg", 310., None) is None
