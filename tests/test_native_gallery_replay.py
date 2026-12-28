"""История галереи, повтор по сохранённому адресу и приватность результата."""
from types import SimpleNamespace as Record

from studio_native import core, reference


def same(name, *args):
    value = getattr(core, name)(*args)
    assert value == getattr(reference, name)(*args)
    return value


def test_photo_replay_checks_saved_operation_address_and_mask_again():
    local = Record(id=1, kind="srvllm", proxied=True)
    links = [Record(connection=conn) for conn in (Record(kind="openai"), local, Record(kind="srvllm", proxied=False))]
    assert same("photo_gateways", links) == [local]
    route = same("photo_route", (1, "https://example.test", "модель"), "remote", "fast")
    row = dict(id="r", model="m", user_id=3, route=route, mask_media_id="mask", created=10., strength=None,
               kind="edit", size="100x100", source_media_id="photo", prompt="one", seed=0)
    target = same("photo_restart_target", row, lambda *_: [{"kind": "upscale"}], lambda _: [local],
                  lambda *_: "fast", None)
    assert target == (local, "m", 2)
    assert same("photo_restart_job", row, target, lambda *_: "other", None, "again") is None
    assert same("photo_restart_job", row, target, lambda *_: route, lambda *_: False, "again") is None
    job = same("photo_restart_job", row, target, lambda *_: route, lambda *_: True, "again")
    assert job["resumed"] and job["upscale_scale"] == 2 and job["source_media_id"] == "photo"
    saved = dict(row, state="working", detail="again", media_id=None)
    view = same("photo_list_entry", saved, [{}], {"r": Record(started=14.)}, 21.)
    assert view["elapsed"] == 7 and view["connection_id"] == 1
    regular = same("photo_restart_target", row, lambda *_: [{"kind": "edit"}], None, None,
                   lambda uid, section, saved, model: (local, model))
    assert regular == (local, "m", None)


def test_photo_shutdown_and_delivery_are_scoped_by_owner_and_kind():
    for backend in (core, reference):
        jobs = [Record(state="queued", resumed=flag, prompt="text", image=b"image", mask=b"mask") for flag in (True, False)]
        saved = []
        backend.photo_shutdown(jobs, "interrupted", "again", lambda: 10., saved.append)
        assert [j.detail for j in saved] == ["interrupted", "again"]
        assert all(j.image is None and j.mask is None and j.prompt == "" for j in jobs)
        job = Record(user_id=3, kind="translation", state="done", delivered_at=None, description="text", truncated=False)
        words = {"translation": ("готово", "выдано")}
        assert not backend.photo_text_view(job, 4, "translation", None, words)[0]
        assert not backend.photo_text_view(job, 3, "description", None, words)[0]
        assert job.delivered_at is None
        assert backend.photo_text_view(job, 3, "translation", lambda: 2., words)[1]["text"] == "text"
        assert job.delivered_at == 2.


def test_shared_gallery_feed_preserves_order_and_filters_hidden_entries():
    native = [{"id": "a", "created": 10}, {"id": "c", "created": 12}]
    remote = [{"id": "b", "created": 11}]

    def render(row, **options):
        return {**row, **options}

    for newer in (False, True):
        same("gallery_row", 2, "id", newer)
        result = same("video_feed", native, remote, {"a": 2, "c": 1}, 2, newer, render, render)
        assert [v["id"] for v in result["items"]] == (["b", "a"] if newer else ["c", "b"])
        assert all(not v["with_chain"] for v in result["items"])
        same("photo_feed", native, [], 1, newer, render)
    for result in ("f.media_id IS NOT NULL", None):
        query = same("gallery_feed_sql", ("a", "b"), result)
        assert "mcp_gallery_trash" in query and "g.user_id = j.user_id" in query
    assert same("video_partial", "row", "done", "active") is None
    assert same("video_partial", "row", "failed", "active")[1] == ("row",)
    for error in (TimeoutError(), ValueError()):
        code, detail = same("video_unreachable", error, TimeoutError, 60)
        assert code in (502, 504)
        same("video_lost", detail, True, "not found", "manual")
        same("video_repeat_note", detail)
