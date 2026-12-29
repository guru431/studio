"""Подготовка входных файлов и защиты при выдаче «Медиа»."""
import pytest

from studio_native import core


def test_private_preview_and_chat_records(golden):
    types = {".mp3": "audio/mpeg"}
    for name in ("б.МР3", "тест.MP3", "archive.dat", "фото.png"):
        for preview in (True, False):
            golden(core.library_response, name, preview, types)
        golden(core.media_transcribe_type, name, types, {".png": "image/png"})
    for index in (-1, 0, 1, None, 2**80):
        golden(core.media_result_name_at, ["путь/к/файлу.txt"], index)
    golden(core.media_chat_record, "id", "chat", 7, "файл", "audio/mp3", 9, "mid", 2.)


def test_input_limits_and_replacement(golden):
    files = {"a": {"path": "папка/файл", "size": 1}}
    assert core.library_source_list(files, 1) == {'items': [{'id': 'a', 'name': 'файл', 'path': 'папка/файл', 'size': 1}]}
    assert core.media_upload_limit(8, 1, 1, True, [1, 2]) == 5
    assert core.media_upload_limit(8, 1, 1, False, [1, 2]) is None
    for job in ({"kind": "edit"}, {"kind": "edit", "sources": ["a"]},
                {"kind": "download", "download": {"cookies": True}}, {"kind": "doctor-edit"}):
        golden(core.media_required_input, job)
    for name, args in (("library_change_name", ("mkdir", "a/b", [])),
                       ("library_change_name", ("delete", "", [])), ("library_source_list", ({}, 2)),
                       ("library_source_list", (files, 0))):
        with pytest.raises(ValueError) as caught:
            getattr(core, name)(*args)
        golden.check("error_args", caught.value.args)


def test_media_confirmation_and_cache(golden):
    for confirmed in (False, True):
        for key in ("STUDIO_PLAYLIST_MAX_ITEMS", "STUDIO_PLAYLIST_CONFIRM_ITEMS", "STUDIO_CLIP_MAX_SECONDS"):
            golden(core.media_confirm, {"urls": ["a", "b"]}, confirmed, {key: "1"})
    worker = {"versions": {"ffmpeg": "1"}}
    for mode in ("configured", "direct"):
        golden(core.media_resume_error, {"proxy": mode, "translate": True}, worker, lambda: None)
    cache = {}
    assert core.media_release_cache(cache, worker, "ffmpeg", 10., "2")["latest"] == "2"
    assert core.media_release_cache(cache, worker, "ffmpeg", 309., None)["installed"] == "1"
    assert core.media_release_cache(cache, worker, "ffmpeg", 310., None) is None
