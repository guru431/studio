"""Контракты обработки заданий медиа, расшифровок и сверки со шлюзом."""
from pathlib import PurePosixPath
from types import SimpleNamespace

from lxml import html

import audio_worker
import speech
import transcripts
import web
import web_page
from studio_native import core


def create(entries, path, size, created):
    key = f"new-{len(entries)}"
    entries[key] = dict(path=path, size=size, created=created)
    return key


def test_publish_preserves_legacy_slots_and_orders_file_links(golden):
    entries = {"orig": dict(path="old.webm", size=2, created=4)}
    files = [None, (PurePosixPath("old.webm"), 2, 1, "orig"), (PurePosixPath("часть/тест.mp4"), 7, 9, None),
             (PurePosixPath("часть/тест (2).mp4"), 6, 12, None), (PurePosixPath("часть/тест.mp4"), 2, 10, "lost"),
             (PurePosixPath("часть/тест.mp4"), 1, 0, None)]
    ids, copies = golden(core.library_publish, entries, files, 41, None, create, track=True)
    assert ids[:2] == [None, "orig"] and copies == [2, 3, 4, 5]
    assert entries[ids[-1]] == dict(path="часть/тест (4).mp4", size=1, created=41, modified=0)
    golden(core.library_publish, {}, files[2:], 40, 15, create, track=True)
    golden(core.library_publish, entries, [(PurePosixPath("old.webm/test.mp4"), 1, 2, None)], 40, 10, create, track=True)
    for path in ["b..c", ".name", ".имя.😀.ts", "dir/a.b.c"]:
        golden(core.library_publish, {}, [(PurePosixPath(path), 1, 3, None)] * 4, 42, 4, create, track=True)

    # Начиная с Python 3.14 pathlib считает конечную точку суффиксом.
    path = PurePosixPath("a.")
    entries = {}
    ids, copies = core.library_publish(entries, [(path, 1, 3, None)] * 4, 42, 4, create)
    assert ids == ["new-0", "new-1", "new-2", "new-3"] and copies == [0, 1, 2, 3]
    names = ["a.", "a (2).", "a (3).", "a (4)."] if path.suffix else ["a.", "a. (2)", "a. (3)", "a. (4)"]
    assert entries == {key: dict(path=name, size=1, created=42, modified=3) for key, name in zip(ids, names)}


def test_library_change_archive_and_resume_skip_removed_assets(golden):
    entries = {"old": dict(path="фото", size=None, created=1),
               "d": dict(path="фото/d", size=None, created=2),
               "f": dict(path="фото/d/☃.jpeg", size=4, created=3)}
    golden(core.library_change, entries, None, "mkdir", "", "", "", "new", 10, create, track=True)
    golden(core.library_change, entries, None, "mkdir", "", "", "", "new", 11, create, track=True)
    batch = core.library_selected(entries, ["d"])
    assert golden(core.library_archive, batch, "фото", track=True) == [("d/", None, 2), ("d/☃.jpeg", "f", 3)]
    golden(core.library_change, entries, batch, "move", "new-3", "new/", "фото", "", 12, create, track=True)
    assert entries["f"]["path"] == "new/d/☃.jpeg"
    assert entries["old"]["modified"] == entries["new-3"]["modified"] == 12
    assert golden(core.completed_downloads, [[1, "b", "gone"], [2, "c", "f"], [3, "d", "f"]],
                [[1, "b", "f"], [2, "c", "other"]], entries | {"other": {}}, track=True) == [
        [2, "c", "other"], [3, "d", "f"], [1, "b", "f"]]
    golden(core.library_change, entries, batch, "delete", "", "", "new", "", 13, create, track=True)
    assert set(entries) == {"old", "new-3"}
    for name in ["", "file.ts", "видео 😀 \r\n.ts", '"\\ \x7f:%~', "a/b?#;"]:
        golden(core.media_disposition, name, track=True)


def test_audio_worker_checks_types_inputs_and_dubbing(golden):
    def check(operation, count, options, *, name="job-ab_1"):
        golden(core.check_audio_job, name, operation, count, options, audio_worker.TYPES,
               audio_worker.PARTS_MAX, track=True)

    check("wav", 1, dict(start=None, length=1.5))
    check("cut", 1, dict(start=None, length=1.5))
    check("cut", 1, dict(start=0, length=1, extra=True))
    check("cut", 1, dict(start=0.1, length=float("inf")))
    check("cut", 1, dict(start=False, length=1))
    for value in [False, True, 0, 0.499, float("nan"), 2.001, "1"]:
        check("speech-mp3", 1, dict(speed=value))
    check("speech-wav", 1, dict(speed=2))
    check("concat_video", 1, {})
    check("concat_video", 2, {})
    check("join", audio_worker.PARTS_MAX + 1, {})
    check("probe", True, {})
    check("probe", 2, {})
    for name in [None, "job-x.", "job-é", "job-__", "job-a\n", "other-x"]:
        check("probe", 1, {}, name=name)
    dub = dict(mix="add", volume=0, duration=500, cues=[[1, 499, 1.]])
    check("dub", 3, dub)
    check("dub", 4, dub)


def test_long_recording_skips_empty_parts_and_keeps_raw_turn_indices(golden):
    plan = golden(core.recording_parts, 14400.25, 3600, transcripts.MARKER, track=True)
    assert len(plan) == 5 and plan[-1][0] + plan[-1][1] == 14400.25
    segments = [speech.Segment(0, 1, "X", "а"), speech.Segment(1, 2, "X", "б"),
                speech.Segment(2, 3, None, "в")]
    turns, raw = golden(core.recording_turns, segments, plan[0][0], plan[0][3], 0, track=True)
    assert [r["turn"] for r in raw] == [0, 0, 1]
    assert golden(core.recording_turns, [], plan[1][0], plan[1][3], len(turns), track=True) == ([], [])
    extra, shifted = golden(core.recording_turns, segments, plan[2][0], plan[2][3], len(turns), track=True)
    assert [r["turn"] for r in shifted] == [3, 3, 4]
    assert extra[0][-1] == plan[2][3]
    for minutes in (False, True):
        golden(core.recording_result, [speech.Segment(*row) for row in turns + extra], minutes, track=True)


def test_caption_timing_and_shortening_respect_word_boundaries(golden):
    for text in ["  ", "длинная " * 15, "ДЛЯ\tТОГО чтобы --> В настоящее ВРЕМЯ",
                 "яв настоящее время, в настоящее время_ и в настоящее время!", "☃\x1cскажи"]:
        for duration in [10, 500, 1500, 8000]:
            golden(core.dub_line, text, duration, 100, track=True)
    for length in [0.0001, 0.12345, 2.71828, 120., 120.01, float("nan")]:
        for next_start in [None, 450, 600, 8000]:
            golden(core.dub_timing, 500, 6000, next_start, length, track=True)


def test_recognition_routes_fields_and_retry(golden):
    for kind, s06 in [("srvllm", False), ("openai", True), ("openai", False)]:
        for options in [{}, {"api_id": "f-diarize"}, {"format": "asr_lite", "capabilities": ["dictation_ru"]}]:
            golden(core.diarizes, kind, s06, "m", options, track=True)
            for language in [None, "ru", "en"]:
                for dictation in (True, False):
                    denied = kind == "srvllm" and "capabilities" in options and language == "en"
                    plan = golden(core.asr_plan, kind, s06, "m", options, language,
                                  dictation, speech.ASR_QUERY, track=True)
                    assert (plan is None) == denied


def test_video_matching_needs_exact_gateway_identifiers_and_parameters(golden):
    video_id = "video_" + "f0" * 12
    for identifier in [video_id, video_id + "\n", video_id.upper(), video_id[:-1], 42, None]:
        golden(core.video_identifier, identifier, track=True)
    for prompt in ["", "снег"]:
        form = golden(core.video_form, "m", 7, "standard", True, 41, prompt, track=True)
        row = dict(id=video_id, seed=41, seconds=7, quality="standard", smooth=True, created_at=100,
                   prompt=prompt, prompt_source="given" if prompt else "auto")
        for key, value in [("smooth", 1), ("created_at", 99), ("created_at", True), ("model", None),
                           ("id", video_id + "x"), ("seconds", 5), ("quality", "high"), ("seed", 42),
                           ("prompt_source", "auto" if prompt else "given")]:
            assert golden(core.video_candidates, [None, {}, row, dict(row, **{key: value})], form, 100., track=True) == [row]
    for answer in [{}, {"progress": True, "detail": " ", "seed": False},
                   {"status": "active", "progress": 10**60, "detail": " готово ", "prompt_source": "auto", "seed": 0}]:
        golden(core.video_initial, answer, {"active", "queued"}, 123, track=True)


def test_speech_sample_and_named_voices_have_disjoint_payloads(golden):
    voice = (b"example", "отрывок")
    golden(core.tts_plan, True, "m", {}, "текст", voice, "English", track=True)
    _, fields, mime = golden(core.tts_plan, True, "m", {"route": "/speech/demo"}, "текст", voice, "English", track=True)
    assert mime == "audio/wav" and fields == {"text": "текст", "ref_text": "отрывок", "language": "English"}
    for opts in [{}, dict(api_id="api", format="named_wav")]:
        _, fields, _ = golden(core.tts_plan, False, "m", opts, "текст", "v", "English", track=True)
        assert "language" not in fields and "ref_text" not in fields


def test_photo_series_forms_and_releases(golden):
    series = SimpleNamespace(count=4, vary="strength", strength_to=0.25)
    options = dict(capabilities=["seed", "strength"], image_sizes={"s": "custom"})
    for edit in [True, False]:
        golden(core.photo_series, None, 0.9, edit, "srvllm", options, track=True)
        plan = golden(core.photo_series, series, 0.9, edit, "srvllm", options, track=True)
        assert (plan is not None) == edit
        for option in [options, {}, dict(capabilities=[])]:
            job = SimpleNamespace(image=b"image" if edit else None, options=option, gateway_model="id",
                                  prompt="тест", size="s", seed=3, strength=0.7)
            for sizes in [None, {}, {"s": "size"}]:
                fields = golden(core.photo_payload, job, sizes, track=True)
                assert type(fields["n"]) is (str if edit else int)
                if sizes is not None:
                    assert not {"seed", "strength"}.intersection(fields)
    for end in [None, 0.89]:
        series.strength_to = end
        golden(core.photo_series, series, 0.9, True, "srvllm", options, track=True)
    models = dict(a=dict(release_id="same"), b=dict(release_id="same"),
                  c=dict(format="description", release_id="text"), d={})
    assert golden(core.photo_slots, models, track=True) == {"same": "a"}


def test_photo_description_and_job_visibility(golden):
    for data in [None, b"YWJj"]:
        golden(core.photo_description, "m", "текст", data, "описание", "перевести ", 100, track=True)
    for choice in [None, {}, {"message": "?"}, dict(message={"content": " тест "}, finish_reason="length")]:
        golden(core.photo_text, dict(choices=[choice]), track=True)
    jobs = [SimpleNamespace(id=str(i), finished_at=end, delivered_at=delivered, kind="description", state="done",
                            started=0, detail="готово", description="private")
            for i, (end, delivered) in enumerate([(None, None), (1, 2), (3, 10), (9, 9.5), (10, None)])]
    expired, delivered = golden(core.photo_expired, jobs, 12, 4, 2, track=True)
    assert expired == ["1"] and delivered == [jobs[3]]
    out = golden(core.photo_text_jobs, jobs, 3, {"description": "Описание"}, {"done": "done"}, "/stop/{}", track=True)
    assert [i["id"] for i in out] == ["0", "2", "3", "4"] and out[0]["cancel"] == "/stop/0"
    assert all("description" not in item for item in out)


def test_source_chain_stops_at_cycle_and_hides_missing_files_without_mutating_snapshot(golden):
    local = {"base": [{"image_id": "a", "media_id": "source"}]}
    remote = {"b": dict(source_media_id="base", chain=[{"image_id": "b", "mcp_job_id": "job", "media_id": "old"}]),
              "c": dict(source_media_id="b", chain=[{"video_id": "c", "media_id": None}])}
    chain = golden(core.source_chain, "c", local.get, remote.get, 5, track=True)
    assert chain[0] == local["base"][0]
    live = {("media", "source"), ("mcp", "b"), ("video", "c")}
    visible = golden(core.visible_chain, chain, lambda kind, key: (kind, key) in live, track=True)
    assert [row["gone"] for row in visible] == [True, False, False]
    assert visible[0]["media_id"] == "source" and all("media_id" not in row for row in visible[1:])
    assert chain[1]["media_id"] == "old"
    remote["b"]["source_media_id"] = "c"
    for limit in [0, 1, 5]:
        golden(core.source_chain, "c", local.get, remote.get, limit, track=True)


def test_web_tool_arguments_limits_and_source_order(golden):
    for kinds in [[], ["youtube"], ["search"], ["page", "search", "youtube"]]:
        golden(core.web_specs, kinds, web._SPECS, 500, track=True)
    for kind in web.KINDS:
        name, _, param, _ = web._SPECS[kind]
        for value in [" x ", " \x1c", ["foo"], "мы😀🌏"]:
            golden(core.web_request, name, kind, param, {param: value}, 3, track=True)
        golden(core.web_request, name, kind, param, None, 3, track=True)
    for n in [None, False, 0, 1, 5, 6, 40_000, 40_001, 10**60, 3.0, "1"]:
        for page in [True, False]:
            golden(core.read_limit, dict(read_top=n), True, page, 40_000, track=True)
        golden(core.read_limit, dict(max_chars=n), False, True, 40_000, track=True)
    golden(core.ddgs_results, [None, {}, {"href": "https://example.test", "body": "текст", "extra": 1}], track=True)
    assert golden(core.research_text, "поиск", ["я😀x", None, ""], 2, track=True).startswith("поиск\n\n[1] я😀\n\n[2]")


def test_reader_handles_nested_tables_ignored_elements_and_markup_tails(golden):
    for page in ["<p>А<br>B</p><p>C</p>", "<title>  заголовок  </title><nav>нет</nav><main>да</main>",
                 "<article><h2>Один</h2><table><thead><tr><th>Name<th>Value</thead><tbody><tr><td>А<td>B"
                 "<tr><td>Таблица<td><table><tr><td>форма<tr><td>поле</table></tbody></table>хвост</article>",
                 "<nav>тест</nav><div role='main'><ul><li>список</li></ul></div>лишнее"]:
        tree = html.document_fromstring(page)
        golden.check("html_source", core.html_source(tree, web_page.IGNORED))


def test_subtitles_preserve_track_preference_and_reject_invalid_names(golden):
    cmd = ["yt-dlp", "--no-playlist"]
    info = {"language": "en", "subtitles": {"ru": []}, "automatic_captions": {"en-orig": []}}
    for language, fallback in [("ru", False), ("", False), ("de", True)]:
        golden(core.subtitle_request, info, language, fallback, True, cmd, "tmp/id", "url", track=True)
    golden(core.subtitle_request, {}, "", True, True, cmd, "tmp/id", "url", track=True)
    golden(core.subtitle_request, {}, "en", False, True, cmd, "tmp/id", "url", track=True)
    for key in ["a/b", "--all", "a" * 42, "a\n"]:
        golden(core.subtitle_request, {"subtitles": {key: []}}, "", False, True, cmd, "tmp/id", "url", track=True)


def test_worker_service_counts_and_confirmed_results_only_after_interruption(golden):
    proxy = "https://proxy.example.test"
    assert golden(core.service_urls, {"asr": 2, "remote": 1}, proxy, track=True)["remote"] == proxy + "/studio-remote/0/v1"
    for bad in [True, -1, 101, 2.0, "2", None]:
        golden(core.service_urls, {"asr": bad}, proxy, track=True)
    paths = [(PurePosixPath(f"out/{n}.mp4"), f"{n}.mp4") for n in range(3)]
    finished = {paths[0][0]: (1, "archive"), paths[2][0]: None}
    for interrupted in [True, False]:
        files, downloads = golden(core.finished_outputs, paths, finished, interrupted, track=True)
        assert ("1.mp4" in files) is not interrupted
        assert "2.mp4" in files and downloads == {"0.mp4": (1, "archive")}


def test_media_terminal_state_and_results_page_keep_asset_alignment(golden):
    files = [str(n) for n in range(125)]
    for failed, reason in [(True, ""), (True, "cancelled"), (False, "quota"), (False, "")]:
        rows = [dict(name="clip", audio=80, video=98, merge=32)]
        status = dict(retry=2, transfers=rows)
        golden(core.finish_media, status, rows, files, failed, reason, 4., track=True)
        assert "retry" not in status and status["file_count"] == 125 and len(status["files"]) == 100
        assert rows[0]["audio"] == (100 if status["state"] == "done" else 80)
    names = ["a", "b", "c", "d"]
    keys = ["a-key", None, "c-key", "deleted"]
    entries = {"a-key": {}, "c-key": {}}
    for changes in [[], ["inherited"], ["inherited"] * 4]:
        golden(core.result_archive, names, changes, keys, entries, track=True)
        golden(core.result_archive, names, changes, None, None, track=True)
    assert golden(core.result_archive, names, ["inherited"], keys, entries, track=True) == [("c", "c-key")]
    for log in ["", "a\n\nb\r\n", "\u2028".join(names * 9)]:
        golden(core.media_details, dict(files=names, assets=keys, log=log), track=True)


def test_section_default_and_priority_of_the_connection_selected_by_the_user(golden):
    links = [SimpleNamespace(connection=SimpleNamespace(id=n), models=models)
             for n, models in enumerate([("a", "m"), ("b", "m")], 1)]
    chosen = golden(core.section_default, links, {"connection_id": 2, "model": "m"}, track=True)
    assert chosen[0].id == 2
    for selected in [chosen, None]:
        for connection in [None, 1, 2, 3]:
            for model in ["a", "b", "m", "other", None]:
                if connection is not None or model is not None:
                    golden(core.section_pair, links, selected, connection, model, track=True)
    golden(core.section_default, links, {"connection_id": 2, "model": "gone"}, track=True)
    golden(core.checked_models, [" ☃ ", "рус"], 3, 2, track=True)
    for ids in [["xy", " xy"], [1], ["a\x00b"], ["\ud800"], ["long"], ["1", "2", "3"]]:
        golden(core.checked_models, ids, 3, 2, track=True)


def test_section_fields_do_not_disclose_unselected_models_or_probe_routes(golden):
    options = dict(a=dict(label="a!", capabilities=["seed", "dictation_ru"], api_id="wire",
                          voices={"1": "голос"}, image_sizes={"s": "size"}),
                   b=dict(format="video_native", fixed_seconds=3, capabilities=["strength"]),
                   hidden=dict(format="description", capabilities=["translate", "describe"], label="private"),
                   extra=dict(format="upscale_restore"), plus=dict(format="upscale_fast"))
    models = ("a", "b", "unlisted")
    assert golden(core.section_catalog, options, options, track=True) == ["a", "b"]
    golden(core.slot_models, ["a", "wire", "remote", "other"], options, {"y": {"api_id": "wire"}, "other": {}}, track=True)
    for section in ["chat", "speech", "photo", "video", "dictation", "transcribe"]:
        for kind, proxied, s06 in [("srvllm", True, False), ("openai", True, True), ("openai", False, False)]:
            fields = golden(core.section_fields, section, models, options, kind, proxied, s06, track=True)
            assert fields["model_labels"] == {"a": "a!"} and "private" not in repr(fields)
    checked = [{"id": name, "caps": [{"name": "text", "route": "private"}]} for name in models]
    caps = golden(core.section_caps, checked, models, options, track=True)
    assert caps["a"] == options["a"]["capabilities"] and caps["unlisted"] == ["text"]


def test_card_entries_keep_order_and_exclude_translations_waiting_for_scans(golden):
    def collect(engine):
        rows = []

        def append(section, key, conn, kind, model, phase, since, role=None):
            rows.append((section, key, conn, kind, model, phase, since, role))

        def jobs(*stages):
            return {i: SimpleNamespace(stage=stage, stage_at=i, conn="gw", ocr_conn="scan", model="m")
                    for i, stage in enumerate(stages)}

        photos = {"i": SimpleNamespace(finished_at=None, state="working", kind="edit", model="m", started=1, conn="gw")}
        videos = [(dict(id="v", model="m", state="in_progress", created=12), "gw")]
        stages = (jobs("распознаю", "жду карту"), jobs("жду карту · 1", "озвучиваю · 2"),
                  jobs("готовлю страницы", "распознаю"), jobs("готовлю", "скан 1", "распознаю снимок", "перевожу"))
        chats = {"c": SimpleNamespace(card_wait=(4, 7), conn="gw", model="m")}
        engine.card_jobs(photos, videos, stages, chats, ({"translation"}, "очередь", "очередь", "скан "),
                         lambda: 25, append)
        return rows

    golden.check("collect", collect(core))
