//! Операции озвучки, резервирование единственного запуска и сохранение образцов голоса.
use crate::{
    audio_dispatch::speech_blocked,
    audio_pipeline::voice_probe,
    audio_updates::speech_move_chat,
    gallery_operations::watch_task,
    narration::{speech_card, speech_ready},
    phrases::speech_language,
    speech_records::voice_gateway,
    sqlite::Obj as V,
    voice_changes::voice_save_recording,
    voice_editor::voice_probe_error,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};
type Pair<'py> = (V<'py>, V<'py>);
type Triple<'py> = (V<'py>, V<'py>, V<'py>);
type Quad<'py> = (V<'py>, V<'py>, V<'py>, V<'py>);

fn fail<T>(error: &V<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    Err(PyErr::from_value(error.call1((
        status,
        obj!(error.py(),"code"=>code,"message"=>message),
    ))?))
}

#[pyfunction]
fn media_start_runner(
    runners: &V<'_>,
    key: &V<'_>,
    runner: &V<'_>,
    schedule: &V<'_>,
    release: bool,
) -> PyResult<()> {
    let previous = runners.call_method1("get", (key,))?;
    if previous.is_none() || previous.call_method0("done")?.is_truthy()? {
        let future = if let Ok(args) = key.cast::<PyTuple>() {
            runner.call1(args)?
        } else {
            runner.call1((key,))?
        };
        let task = schedule.call1((future,))?;
        runners.set_item(key, &task)?;
        if release {
            watch_task(runners, key, &task)?;
        }
    }
    Ok(())
}

#[pyfunction]
fn speech_public_card<'py>(
    row: &V<'py>,
    jobs: &V<'py>,
    position: &V<'py>,
    queued: &str,
    waiting: &V<'py>,
    mark: &V<'py>,
) -> PyResult<V<'py>> {
    let job = jobs.call_method1("get", (row.get_item("id")?,))?;
    let out = speech_card(row, &job, position, queued, waiting)?;
    let source = row.get_item("mcp_source")?;
    if source.is_truthy()? {
        let mcp = row
            .py()
            .import("mcp_sections")?
            .call_method1("public_media_source", (source,))?;
        out.set_item("mcp", mcp)?;
    }
    mark.call1((out, "speech", row))
}

#[pyfunction]
fn speech_publish<'py>(
    sid: &V<'py>,
    state: &V<'py>,
    detail: &V<'py>,
    extra: &V<'py>,
    settle: &V<'py>,
    epochs: &V<'py>,
    notify: &V<'py>,
) -> PyResult<V<'py>> {
    let (changed, dropped): Pair = settle.call1((sid, state, detail, extra))?.extract()?;
    epochs.call_method1("pop", (sid, sid.py().None()))?;
    if changed.is_truthy()? {
        notify.call1((sid, state))?;
    }
    Ok(dropped)
}

#[pyfunction]
fn speech_check_room(
    uid: i64,
    chat: &V<'_>,
    full: &V<'_>,
    maximum: usize,
    error: &V<'_>,
) -> PyResult<()> {
    if full.call1((uid, chat))?.is_truthy()? {
        return fail(
            error,
            409,
            "busy",
            &format!("в очереди уже {maximum} озвучек — дождитесь их или отмените"),
        );
    }
    Ok(())
}

#[pyfunction]
fn speech_read_language(conn: &V<'_>, text: &str) -> PyResult<Option<&'static str>> {
    Ok(conn
        .getattr("kind")?
        .eq("srvllm")?
        .then(|| speech_language(text)))
}

#[pyfunction]
fn speech_routed(uid: i64, connection_id: &V<'_>, get: &V<'_>, error: &V<'_>) -> PyResult<bool> {
    let py = get.py();
    match get.call((uid, connection_id), Some(&obj!(py,"gate"=>false))) {
        Err(e) if e.is_instance(py, error) => Ok(false),
        result => {
            let conn = result?;
            Ok(conn.getattr("cleaner")?.is_truthy()? || conn.getattr("routed")?.is_truthy()?)
        }
    }
}

#[pyfunction]
pub(super) fn speech_begin_read<'py>(
    uid: i64,
    text: &V<'py>,
    restriction: &V<'py>,
    services: Triple<'py>,
    start: Pair<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let py = text.py();
    let (default, external, voice) = services;
    let (room, enqueue) = start;
    let (conn, model): Pair = default
        .call(
            (
                uid,
                "read_mcp",
                "озвучка — инструментом MCP раздела «Аудио»",
            ),
            Some(&obj!(py,"restriction"=>restriction)),
        )?
        .extract()?;
    if restriction.is_truthy()? && external.call1((&conn,))?.is_truthy()? {
        return Err(PyErr::from_value(error.call1((409, restriction))?));
    }
    let (key, name): Pair = voice.call1((uid, &conn, &model))?.extract()?;
    room.call1((uid, py.None()))?;
    let lang = speech_read_language(&conn, text.extract()?)?;
    enqueue.call1((uid, conn, model, key, name, lang, text))
}

#[pyfunction]
pub(super) fn speech_begin_saying<'py>(
    uid: i64,
    body: &V<'py>,
    saying: &V<'py>,
    actions: Triple<'py>,
    policy: &V<'py>,
    cleaner: &V<'py>,
    error: &V<'py>,
) -> PyResult<Triple<'py>> {
    let (default, unprotected, read_voice) = actions;
    let (conn, model): Pair = default
        .call1((
            uid,
            "say_mcp",
            "для «Разговора» нужен источник озвучки через API",
        ))?
        .extract()?;
    let chat = body.getattr("chat_id")?;
    if !chat.is_none()
        && !policy
            .call_method1("api_model_trusted", (&conn,))?
            .is_truthy()?
    {
        unprotected.call1((uid, &chat))?;
    }
    cleaner.call_method(
        "refuse_dialog_speech",
        (uid, body.getattr("connection_id")?, &conn),
        Some(&obj!(body.py(),"chat_id"=>chat)),
    )?;
    let (voice, _): Pair = read_voice.call1((uid, &conn, &model))?.extract()?;
    if saying.contains(uid)? {
        return fail(error, 429, "busy", "предыдущая фраза ещё озвучивается");
    }
    saying.call_method1("add", (uid,))?;
    Ok((conn, model, voice))
}

#[pyfunction]
pub(super) fn speech_allocate_part<'py>(
    job: &V<'py>,
    mime: &str,
    temp: &V<'py>,
) -> PyResult<V<'py>> {
    let part = temp.call1((if mime == "audio/wav" { ".wav" } else { ".mp3" },))?;
    job.getattr("files")?.call_method1("append", (&part,))?;
    Ok(part)
}

fn check_gluing(uid: i64, gluing: &V<'_>, error: &V<'_>) -> PyResult<()> {
    if gluing.contains(uid)? {
        return fail(error, 429, "busy", "предыдущий mp3 чата ещё собирается");
    }
    Ok(())
}

#[pyfunction]
pub(super) fn speech_begin_join<'py>(
    uid: i64,
    rows: &V<'py>,
    gluing: &V<'py>,
    error: &V<'py>,
) -> PyResult<Bound<'py, PyList>> {
    let ready = speech_ready(rows)?;
    if ready.is_empty() {
        return fail(error, 409, "not_ready", "в чате ещё нет готовых озвучек");
    }
    check_gluing(uid, gluing, error)?;
    gluing.call_method1("add", (uid,))?;
    Ok(ready)
}

#[pyfunction]
pub(super) fn speech_begin_export<'py>(
    uid: i64,
    row: &V<'py>,
    fmt: &str,
    gluing: &V<'py>,
    services: Triple<'py>,
    error: &V<'py>,
) -> PyResult<Triple<'py>> {
    let (protected, path, temp) = services;
    let mid = row.get_item("media_id")?;
    if !mid.is_truthy()? || protected.call1((uid, &mid))?.is_truthy()? {
        return fail(error, 409, "not_ready", "выгрузка озвучки недоступна");
    }
    check_gluing(uid, gluing, error)?;
    let source = path.call1((uid, &mid))?;
    let dest = temp.call1((format!(".{fmt}"),))?;
    gluing.call_method1("add", (uid,))?;
    Ok((mid, source, dest))
}

#[pyfunction]
pub(super) fn speech_export_check(
    uid: i64,
    row: &V<'_>,
    mid: &V<'_>,
    protected: &V<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    if !row.get_item("media_id")?.eq(mid)? || protected.call1((uid, mid))?.is_truthy()? {
        return fail(error, 409, "changed", "выгрузка озвучки недоступна");
    }
    Ok(())
}

#[pyfunction]
pub(super) fn speech_trash_chat(
    db: &V<'_>,
    uid: &V<'_>,
    cid: &V<'_>,
    rows: &V<'_>,
    terminal: &V<'_>,
    actions: Pair<'_>,
    error: &V<'_>,
) -> PyResult<()> {
    if speech_blocked(rows, terminal)? {
        return fail(
            error,
            409,
            "running",
            "сначала отмените идущие озвучки чата",
        );
    }
    let (drop_waiting, now) = actions;
    drop_waiting.call((uid,), Some(&obj!(uid.py(),"chat_id"=>cid)))?;
    speech_move_chat(db, &now.call0()?, uid, cid)
}

fn too_many<T>(bad: &V<'_>, maximum: usize) -> PyResult<T> {
    Err(PyErr::from_value(bad.call1((
        "samples",
        format!("у голоса не больше {maximum} образцов"),
    ))?))
}

#[pyfunction]
pub(super) fn voice_previous_sample<'py>(
    uid: i64,
    voice_id: &V<'py>,
    sample_id: &V<'py>,
    lookup: Pair<'py>,
    maximum: usize,
    bad: &V<'py>,
) -> PyResult<V<'py>> {
    let (get, sample) = lookup;
    let voice = get.call1((uid, voice_id))?;
    let previous = if sample_id.is_truthy()? {
        sample.call1((uid, voice_id, sample_id))?
    } else {
        voice.py().None().into_bound(voice.py())
    };
    if previous.is_none() && voice.get_item("sample_count")?.ge(maximum)? {
        return too_many(bad, maximum);
    }
    Ok(previous)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn voice_commit_sample<'py>(
    db: &V<'py>,
    uid: i64,
    voice_id: &V<'py>,
    recording: Quad<'py>,
    previous: &V<'py>,
    readers: Triple<'py>,
    limits: (usize, V<'py>, V<'py>),
    errors: Pair<'py>,
) -> PyResult<V<'py>> {
    let (bad, error) = errors;
    let maximum = limits.0;
    if let Some(id) = voice_save_recording(db, uid, voice_id, recording, previous, readers, limits)?
    {
        return Ok(id);
    }
    if !previous.is_none() {
        return fail(
            &error,
            409,
            "changed",
            "образец изменён — откройте голос ещё раз",
        );
    }
    too_many(&bad, maximum)
}

#[pyfunction]
fn voice_probe_model<'py>(
    uid: i64,
    body: &V<'py>,
    sections: &V<'py>,
    links: &V<'py>,
) -> PyResult<V<'py>> {
    let mut id = body.getattr("connection_id")?;
    let mut model = body.getattr("model")?;
    if id.is_none() && !model.is_truthy()? {
        (id, model) = voice_gateway(&sections.call_method1("default", (uid, "speech"))?, links)?;
    }
    sections.call_method1("resolve", (uid, "speech", id, model))
}

#[pyfunction]
pub(super) fn voice_probe_request<'py>(
    uid: i64,
    body: &V<'py>,
    limit: usize,
    select: &V<'py>,
    probing: &V<'py>,
    bad: &V<'py>,
    error: &V<'py>,
) -> PyResult<(V<'py>, V<'py>, String)> {
    let Some(text) = voice_probe(&body.getattr("text")?, limit)? else {
        return Err(PyErr::from_value(bad.call1((
            "text",
            format!("фраза пробы — от 1 до {limit} знаков"),
        ))?));
    };
    let (conn, model): Pair = select.call1((uid, body))?.extract()?;
    if let Some(failure) = voice_probe_error(&conn, probing, uid)? {
        return Err(PyErr::from_value(error.call1((409, failure))?));
    }
    Ok((conn, model, text))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(media_start_runner, m)?)?;
    m.add_function(wrap_pyfunction!(speech_public_card, m)?)?;
    m.add_function(wrap_pyfunction!(speech_publish, m)?)?;
    m.add_function(wrap_pyfunction!(speech_check_room, m)?)?;
    m.add_function(wrap_pyfunction!(speech_read_language, m)?)?;
    m.add_function(wrap_pyfunction!(speech_routed, m)?)?;
    m.add_function(wrap_pyfunction!(speech_begin_read, m)?)?;
    m.add_function(wrap_pyfunction!(speech_begin_saying, m)?)?;
    m.add_function(wrap_pyfunction!(speech_allocate_part, m)?)?;
    m.add_function(wrap_pyfunction!(speech_begin_join, m)?)?;
    m.add_function(wrap_pyfunction!(speech_begin_export, m)?)?;
    m.add_function(wrap_pyfunction!(speech_export_check, m)?)?;
    m.add_function(wrap_pyfunction!(speech_trash_chat, m)?)?;
    m.add_function(wrap_pyfunction!(voice_previous_sample, m)?)?;
    m.add_function(wrap_pyfunction!(voice_commit_sample, m)?)?;
    m.add_function(wrap_pyfunction!(voice_probe_model, m)?)?;
    m.add_function(wrap_pyfunction!(voice_probe_request, m)?)?;
    Ok(())
}
