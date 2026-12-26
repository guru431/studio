"""Состав и порядок полей JSON влияют на контрольные суммы записей выгрузки."""
import json

import pytest

from studio_native import core, reference

pytestmark = pytest.mark.skipif(core is reference, reason="Сначала запустите app/studio_native/build.py")


class Files(dict):
    def __init__(self):
        super().__init__(main="files/1.png", hidden="private", extra="files/2.bin")
        self.reads = []

    def get(self, key):
        self.reads.append(key)
        return None if key == "hidden" else super().get(key)


def same(name, *args):
    files = next((arg for arg in args if isinstance(arg, Files)), None)
    expected = getattr(reference, "takeout_" + name)(*args)
    if files is not None:
        reads, files.reads = files.reads, []
    result = getattr(core, "takeout_" + name)(*args)
    if files is not None:
        assert files.reads == reads
    encoded = json.dumps(result, indent=1, ensure_ascii=False)
    assert encoded == json.dumps(expected, indent=1, ensure_ascii=False)
    assert "private" not in encoded
    return result


def test_settings_profile_and_personal_rows():
    user = dict(login="a", name="Имя", theme=None, screen_lock=1, memory_on=0, views='{"photo":2}',
                translate_tone="plain", password="private")
    data = dict(connections=[dict(id=4, name="A", kind="api", base_url="", token="private")],
                links=[dict(section="chat", connection_id=4, models='["a"]')],
                defaults=[dict(section="chat", connection_id=4, model="a")],
                presets=[dict(user_id="private", params="{}", name="X"), dict(params="{broken")],
                roles=[dict(name="role", user_id="private")], skills=[dict(user_id="private", position=1)],
                glossary=[dict(term="word", translation="слово")])
    result = same("settings", user, data, [{"text": "note"}])
    assert [r["params"] for r in result["presets"]] == [{}, "{broken"]


def test_chat_files_and_protected_metadata():
    files = Files()
    chat = dict(id="c", title="T", model=None, created=0, updated=1, project_id=None, protected_used=0)
    message = dict(id="m", role="user", content="C", status="done", model=None, created=1,
                   tools=None, reasoning=None, reasoning_sec=0.1, todo="{bad", skill='{"name":"s"}')
    attachment = dict(id="a", message_id="m", kind="txt", name="x", chars=2, text="aa", media_id="main")
    media = dict(id=1, name="M", mime="audio/wav", size=5, created=1, media_id="hidden")
    result = same("chat", chat, files, [attachment, dict(attachment, id="b", media_id="missing")],
                  [message, dict(message, id="n", tools="broken")], [media])
    assert files.reads == ["main", "missing", "hidden"]
    assert result["messages"][1]["attachments"] == []
    files = Files()
    result = same("chat", dict(chat, protected_used=1), files, [attachment], [message], [media])
    assert result["protected"] and not files.reads and not result["messages"] and not result["media"]


def test_media_gallery_and_speech():
    row = dict(id=1, kind="photo", model="m", prompt="p", size="1", seed=5, strength=0.2, state="done",
               detail="", created=0, finished=1, media_id="main", source_media_id="hidden", mask_media_id=None,
               prompt_source="", seconds=4, quality=2, smooth=1, progress=1, extra="private")
    for section in ("images", "videos"):
        item, = same(section, [(row, ["X"])], Files())
        assert item["source_file"] is None
    same("speeches", [dict(row, chat_id=3, chat_created=1, voice="v", voice_name="", text="t", duration=3)], Files())


def test_section_rows_with_children_and_missing_links():
    row = dict(id="x", model="m", name="d", state="", detail=None, created=0, finished=2, source_media_id="hidden",
               duration=5, speakers=2, listen_media_id="main", result_media_id=None, edits="[]", legacy_result='{"n":1}')
    extra = dict(transcript_id="x", media_id="extra", download_name="f")
    items = same("transcripts", [row, dict(row, id="y", legacy_result=None)], Files(),
                 [extra, dict(extra, media_id="missing")])
    assert len(items[0]["files"]) == 1 and "result" not in items[1]
    for impl in (core, reference):
        with pytest.raises(json.JSONDecodeError):
            impl.takeout_transcripts([dict(row, legacy_result="{")], {}, [])
    page = dict(n=1, state="done", text="T", recognized="TT", detail="", media_id="main", scan_id="x")
    same("scans", [dict(row, origin="pdf")], Files(), [page, dict(page, n=2)])
    voice = dict(row, ref_text="T", media_id="main")
    same("voices", [voice], Files(), [dict(voice, id="sample", voice_id="x", media_id="hidden")])
    trans = dict(row, kind="photo", source_lang="ru", target_lang="en", detected_lang=None, result_lang="en",
                 source="", text="")
    part = dict(page, translation_id="x", photo=True, source="T", box="[0,0,1,1]")
    same("translations", [trans, dict(trans, id="y", kind="text")], Files(),
         [part, dict(part, translation_id="y", photo=False, source="private")])


def test_knowledge_overlap_unicode_missing_and_discontinuous_chunks():
    base = dict(id="x", name="Книги", created=0)
    docs = [dict(base, kb_id="x", id=i, chars=3, state="done") for i in range(4)]
    chunks = [dict(doc_id=i, n=n, text=t) for i in (0, 1) for n, t in [(1, "Я🚀"), (i + 2, "🚀Б")]]
    chunks.append(dict(doc_id=2, n=1, text="a"))
    item, empty = same("knowledge", [base, dict(base, id="y")], docs, chunks, 1)
    assert not empty["documents"]
    assert [d["extraction"] for d in item["documents"]] == ["complete", "partial", "partial", "unavailable"]


def test_event_fields_do_not_include_credentials():
    row = dict(id=5, created=0, updated=1, kind="login", detail="", device="browser", session="s", ip="",
               count=1, first=0, agent_id="a", agent_name="A", project="p", session_id="s", state="closed",
               engine="cli", user_id="private", secret="private")
    for section in ("code_chats", "agent_events", "security_events"):
        same(section, [row])
