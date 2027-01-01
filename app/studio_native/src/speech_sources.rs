//! Приём озвучки, чтение сообщений, документы расшифровки и сохранённые образцы.
use crate::{
    activity::transcript_view,
    agent_json::json_decode,
    audio_dispatch::{speech_edit_error, transcript_display, transcript_file_query},
    audio_execution::speech_commit_edit,
    audio_history::audio_settle,
    audio_pipeline::dub_settings,
    audio_queue::speech_insert,
    audio_wire::{dub_locked, dub_target_matches},
    content_delivery::{reading_origin, reading_voice},
    document_flows::document_mcp_model,
    narration::{speech_input, speech_queue, speech_service_voice},
    section_tools::dub_sources,
    speech_history::{speech_source_refusal, transcript_response},
    sqlite::{Db, Obj as V},
    voice_editor::voice_live_draft,
    voice_samples::voice_draft_info,
};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyTuple};
type D<'py> = Bound<'py, PyDict>;
type Pair<'py> = (V<'py>, V<'py>);
type Triple<'py> = (V<'py>, V<'py>, V<'py>);
type Speech<'py> = (
    V<'py>,
    V<'py>,
    V<'py>,
    V<'py>,
    V<'py>,
    V<'py>,
    V<'py>,
    V<'py>,
);

fn fail<T>(error: &V<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    Err(PyErr::from_value(error.call1((
        status,
        obj!(error.py(),"code"=>code,"message"=>message),
    ))?))
}

#[pyfunction]
fn audio_owned<'py>(
    db: &V<'py>,
    query: &V<'py>,
    message: &str,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let row = db
        .call_method1("execute", query.cast::<PyTuple>()?)?
        .call_method0("fetchone")?;
    if row.is_none() {
        return fail(error, 404, "gone", message);
    }
    Ok(row)
}

#[pyfunction]
fn speech_text_input(raw: &V<'_>, limit: usize, error: &V<'_>) -> PyResult<String> {
    match speech_input(raw, limit)? {
        Some(text) => Ok(text),
        None => fail(
            error,
            422,
            "text",
            &format!("текст — от 1 до {limit} знаков"),
        ),
    }
}

#[pyfunction]
fn speech_voice_name<'py>(
    uid: i64,
    conn: &V<'py>,
    model: &V<'py>,
    voice: &V<'py>,
    lookup: &V<'py>,
    presets: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    if conn.getattr("kind")?.eq("srvllm")? {
        return lookup.call1((uid, voice))?.get_item("name");
    }
    let resolve = || speech_service_voice(presets.call1((conn, model))?.cast()?, voice);
    let py = conn.py();
    match resolve() {
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            fail(error, 422, "voice", &e.value(py).str()?.to_cow()?)
        }
        result => result,
    }
}

#[pyfunction]
fn speech_from_mcp<'py>(
    uid: i64,
    body: &V<'py>,
    chat: &V<'py>,
    text: &V<'py>,
    choice: Triple<'py>,
    check: Triple<'py>,
    validate: &V<'py>,
) -> PyResult<Speech<'py>> {
    let (selection, source, limit) = choice;
    let (lookup, active, room) = check;
    let selected = selection.getattr("voice_id")?;
    let (voice, name) = if selected.is_truthy()? {
        let name = lookup.call1((uid, &selected))?.get_item("name")?;
        (selected, name)
    } else {
        let value = body.getattr("voice")?.call_method0("strip")?;
        (value.clone(), value)
    };
    let model = document_mcp_model(&source)?;
    active.call1((uid,))?;
    room.call1((uid, chat))?;
    let text = if text.is_truthy()? {
        text.clone()
    } else {
        validate.call1((body.getattr("text")?, &limit))?
    };
    let none = body.py().None().into_bound(body.py());
    Ok((
        text,
        none,
        model,
        voice,
        name,
        body.getattr("language")?,
        source,
        limit,
    ))
}

#[pyfunction]
fn speech_from_model<'py>(
    uid: i64,
    body: &V<'py>,
    chat: &V<'py>,
    text: &V<'py>,
    resolve: &V<'py>,
    check: Triple<'py>,
    limit: &V<'py>,
) -> PyResult<Speech<'py>> {
    let (validate, voice_name, room) = check;
    let (conn, model): Pair = resolve
        .call1((
            uid,
            "speech",
            body.getattr("connection_id")?,
            body.getattr("model")?,
        ))?
        .extract()?;
    let text = if text.is_truthy()? {
        text.clone()
    } else {
        validate.call1((body.getattr("text")?, limit.call1((&conn,))?))?
    };
    let voice = body.getattr("voice")?.call_method0("strip")?;
    let name = voice_name.call1((uid, &conn, &model, &voice))?;
    room.call1((uid, chat))?;
    let none = body.py().None().into_bound(body.py());
    let language = if conn.getattr("kind")?.eq("srvllm")? {
        body.getattr("language")?
    } else {
        none.clone()
    };
    let maximum = limit.call1((&conn,))?;
    Ok((text, conn, model, voice, name, language, none, maximum))
}

/// Валидация до открытия сессии MCP и повторное чтение чата после ожидания.
/// Снимок не содержит HTTP-запроса, курсора SQLite или объекта сессии MCP.
#[pyclass(module = "studio_native._core")]
pub(super) struct SpeechSubmission {
    uid: i64,
    edit: Option<String>,
    body: Py<PyAny>,
    chat: Py<PyAny>,
    text: Py<PyAny>,
    selection: Py<PyAny>,
    #[pyo3(get)]
    pub(super) source: Py<PyAny>,
}

#[pymethods]
impl SpeechSubmission {
    #[new]
    pub(super) fn new(
        uid: i64,
        body: &V<'_>,
        request: &V<'_>,
        edit: Option<String>,
    ) -> PyResult<Self> {
        let py = body.py();
        let app = py.import("speeches")?;
        app.getattr("operations")?.call_method1("check", (uid,))?;
        let chosen = body.getattr("chat_id")?;
        let (chat, text) = if let Some(id) = &edit {
            let row = app.call_method1("_row", (uid, id))?;
            if let Some(error) = speech_edit_error(&row, &chosen, &app.getattr("TERMINAL")?)? {
                return Err(PyErr::from_value(app.call_method1("HTTPException", error)?));
            }
            (row.get_item("chat_id")?, py.None())
        } else {
            if chosen.is_truthy()? {
                app.call_method1("_chat_rows", (uid, &chosen))?;
            }
            let text = speech_text_input(
                &body.getattr("text")?,
                app.getattr("LONG_MAX")?.extract()?,
                &app.getattr("HTTPException")?,
            )?;
            (chosen, text.into_pyobject(py)?.into_any().unbind())
        };
        let mcp = py.import("mcp_sections")?;
        let selection = mcp.call_method1("media_source_header", (request,))?;
        let source = if selection.is_truthy()? {
            mcp.call_method1("pin_media_source", (uid, "speech", &selection))?
                .unbind()
        } else {
            py.None()
        };
        Ok(Self {
            uid,
            edit,
            body: body.clone().unbind(),
            chat: chat.unbind(),
            text,
            selection: selection.unbind(),
            source,
        })
    }

    pub(super) fn submit<'py>(&self, db: &V<'py>, limit: &V<'py>) -> PyResult<V<'py>> {
        let py = db.py();
        let app = py.import("speeches")?;
        let operations = app.getattr("operations")?;
        let uid = self.uid;
        let chat = self.chat.bind(py);
        let body = self.body.bind(py);
        let text = self.text.bind(py);
        let checked = if self.selection.bind(py).is_truthy()? {
            speech_from_mcp(
                uid,
                body,
                chat,
                text,
                (
                    self.selection.bind(py).clone(),
                    self.source.bind(py).clone(),
                    limit.clone(),
                ),
                (
                    app.getattr("voices")?.getattr("_row")?,
                    operations.getattr("check")?,
                    app.getattr("_room")?,
                ),
                &app.getattr("_text_of")?,
            )?
        } else {
            speech_from_model(
                uid,
                body,
                chat,
                text,
                &app.getattr("sections")?.getattr("resolve")?,
                (
                    app.getattr("_text_of")?,
                    app.getattr("_voice_name")?,
                    app.getattr("_room")?,
                ),
                &app.getattr("part_max")?,
            )?
        };
        let first = if let Some(id) = &self.edit {
            let row = app.call_method1("_row", (uid, id))?;
            speech_commit_edit(
                db,
                uid.into_pyobject(py)?.as_any(),
                &row,
                checked.into_pyobject(py)?.as_any(),
                (
                    app.getattr("TERMINAL")?,
                    app.getattr("KEPT")?,
                    app.getattr("QUEUED")?,
                ),
                (
                    app.getattr("clock")?.getattr("NOW")?,
                    app.getattr("EPOCHS")?,
                    operations.getattr("capture")?,
                ),
                &app.getattr("HTTPException")?,
            )?;
            app.call_method1("kick", (uid,))?;
            id.into_pyobject(py)?.into_any()
        } else {
            let row = if chat.is_truthy()? {
                Some(app.call_method1("_chat_rows", (uid, chat))?.get_item(0)?)
            } else {
                None
            };
            let (text, conn, model, voice, name, language, source, maximum) = checked;
            let kwargs = obj!(py, "source"=>source, "limit"=>maximum);
            app.call_method(
                "_enqueue",
                (uid, conn, model, voice, name, language, text, row),
                Some(&kwargs),
            )?
        };
        app.call_method1("_out", (app.call_method1("_row", (uid, first))?,))
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn speech_enqueue<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    engine: Triple<'py>,
    sample: Triple<'py>,
    text: &str,
    limit: usize,
    chat: &V<'py>,
    queue: (V<'py>, f64, f64),
    adapters: Triple<'py>,
    error: &V<'py>,
) -> PyResult<(V<'py>, usize)> {
    let (conn, model, source) = engine;
    let (voice, name, language) = sample;
    let (queued, now, step) = queue;
    let (new_id, epochs, capture) = adapters;
    let Some(plan) = speech_queue(text, limit, source.is_truthy()?, chat, now, step, &new_id)?
    else {
        return fail(
            error,
            413,
            "too_big",
            "Слишком много частей озвучки для выбранного инструмента",
        );
    };
    let (sql, rows) = speech_insert(
        &plan, uid, &conn, &model, &voice, &name, &language, &queued, &source,
    )?;
    let first = rows.get_item(0)?.get_item(0)?;
    for fields in rows {
        db.run(sql, &fields)?;
        epochs.set_item(fields.get_item(0)?, capture.call1((uid,))?)?;
    }
    Ok((first, plan.len()))
}

#[pyfunction]
fn speech_chat_rows<'py>(db: &V<'py>, uid: i64, chat: &V<'py>, error: &V<'py>) -> PyResult<V<'py>> {
    let rows=db.all("SELECT * FROM speeches WHERE user_id = ? AND chat_id = ? AND deleted IS NULL ORDER BY created, rowid",(uid,chat))?;
    if !rows.is_truthy()? {
        return fail(error, 404, "gone", "такого чата озвучки нет");
    }
    Ok(rows)
}

#[pyfunction]
fn speech_read_voice<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    conn: &V<'py>,
    model: &V<'py>,
    order: &str,
    voices: Pair<'py>,
    error: &V<'py>,
) -> PyResult<Pair<'py>> {
    if let Some(choice) = reading_voice(db, uid, conn, model, order, &voices.0, &voices.1)? {
        return Ok(choice);
    }
    let words = if conn.getattr("kind")?.eq("srvllm")? {
        "голосов пока нет — добавьте голос в настройках раздела «Аудио»"
    } else {
        "сначала озвучьте текст голосом этого сервиса"
    };
    fail(error, 409, "voice", words)
}

#[pyfunction]
fn speech_default<'py>(
    uid: i64,
    code: &str,
    message: &V<'py>,
    restriction: &V<'py>,
    services: Triple<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let py = message.py();
    let (resolve, servers, external) = services;
    match resolve.call1((uid, "speech", py.None(), py.None())) {
        Err(e)
            if e.is_instance(py, error)
                && e.value(py)
                    .getattr("detail")?
                    .call_method1("get", ("code",))?
                    .eq("no_model")? =>
        {
            let active = servers.call((uid,), Some(&obj!(py,"enabled_only"=>true)))?;
            match speech_source_refusal(&active, restriction, code, message, &external)? {
                None => Err(e),
                Some(refusal) => Err(PyErr::from_value(error.call1((409, refusal))?)),
            }
        }
        result => result,
    }
}

#[pyfunction]
fn speech_restriction<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    origin: &V<'py>,
    protect: &V<'py>,
    cleaner: &V<'py>,
    lookup: Pair<'py>,
    error: &V<'py>,
) -> PyResult<Option<D<'py>>> {
    if origin.getattr("kind")?.eq("chat")? {
        protect.call1((uid, origin.getattr("id")?))?;
    }
    let Some(code) = reading_origin(
        db,
        uid,
        origin,
        &cleaner.getattr("dialog_routed")?,
        &lookup.0,
        &lookup.1,
    )?
    else {
        return Ok(None);
    };
    let py = db.py();
    let message = match code {
        "protected" => return fail(error, 409, "protected", "Защищённый источник MCP"),
        "cleaner_dialog" => cleaner.getattr("DIALOG_SPEECH")?,
        "cleaner_ocr" => cleaner.getattr("OCR_PRIVATE")?,
        _ => {
            "перевод сделан через Cleaner, а модель речи внешняя — выберите внутреннюю модель речи"
                .into_pyobject(py)?
                .into_any()
        }
    };
    Ok(Some(obj!(py,"code"=>code,"message"=>message)))
}

#[pyfunction]
pub(super) fn transcript_card<'py>(
    db: &V<'py>,
    row: &V<'py>,
    segments: &V<'py>,
    jobs: &D<'py>,
    label: &str,
    view: Triple<'py>,
    public: &V<'py>,
) -> PyResult<D<'py>> {
    let (edits, detail, waiting) = view;
    let edits = edits.call1((row,))?;
    let stage = transcript_display(row, jobs, &detail, &waiting)?;
    let card = transcript_view(row, &stage, &edits, label)?;
    let mcp = row.get_item("mcp_source")?;
    if mcp.is_truthy()? {
        card.set_item("mcp", public.call1((mcp,))?)?;
    }
    if !segments.is_none() {
        let (sql, args) = transcript_file_query(row, false)?;
        transcript_response(&card, segments, db.all(sql, args)?.cast()?)?;
    }
    Ok(card)
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn transcript_finish(
    db: &V<'_>,
    id: &V<'_>,
    status: &str,
    detail: &str,
    now: f64,
    extra: &D<'_>,
    caches: Triple<'_>,
    notify: &V<'_>,
) -> PyResult<()> {
    let (changed, _) = audio_settle(db, id, status, detail, now, extra, None)?;
    for cache in [caches.0, caches.1, caches.2] {
        cache.call_method1("pop", (id, db.py().None()))?;
    }
    if changed {
        notify.call1(("transcripts", id))?;
    }
    Ok(())
}

#[pyfunction]
fn voice_saved_draft<'py>(
    uid: &V<'py>,
    token: &V<'py>,
    decrypt: &V<'py>,
    invalid: &V<'py>,
    now: &V<'py>,
    alive: &V<'py>,
    referenced: &V<'py>,
) -> PyResult<Option<V<'py>>> {
    if token.len()? > 512 {
        return Ok(None);
    }
    let py = token.py();
    let parse = || {
        let value = decrypt.call1((token.call_method1("encode", ("ascii",))?,))?;
        voice_draft_info(&json_decode(&value)?, uid, &now.call0()?)
    };
    let draft = match parse() {
        Ok(Some(pair)) => pair.into_pyobject(py)?.into_any(),
        Ok(None) => return Ok(None),
        Err(e)
            if e.is_instance(py, invalid)
                || e.is_instance_of::<PyTypeError>(py)
                || e.is_instance_of::<PyValueError>(py) =>
        {
            return Ok(None);
        }
        Err(e) => return Err(e),
    };
    voice_live_draft(draft, uid.extract()?, alive, referenced)
}

const BAD_DUB: &str = "Проверьте параметры озвучки видео";

#[pyfunction]
fn dub_request<'py>(
    uid: i64,
    options: (&str, &str, f64),
    restricted: &V<'py>,
    choices: &V<'py>,
    adapters: Triple<'py>,
    error: &V<'py>,
) -> PyResult<D<'py>> {
    let (mode, mix, volume) = options;
    let (active, trusted, read_voice) = adapters;
    if !restricted.is_none() && dub_locked(restricted, true)? {
        return fail(error, 423, "screen_locked", "студия заперта");
    }
    if !dub_settings(mode, mix, volume) {
        return fail(error, 422, "dub", BAD_DUB);
    }
    active.call1((uid,))?;
    let py = restricted.py();
    let (sources, conn, model) = match dub_sources(mode, choices, &trusted) {
        Ok(values) => values,
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            return fail(error, 409, "dub", &e.value(py).str()?.to_cow()?);
        }
        Err(e) => return Err(e),
    };
    let voice = read_voice.call1((uid, conn, model))?.get_item(0)?;
    Ok(obj!(py,"sources"=>sources,"mode"=>mode,"mix"=>mix,"volume"=>volume,"voice"=>voice))
}

#[pyfunction]
fn dub_connection<'py>(
    job: &V<'py>,
    kind: &str,
    active: &V<'py>,
    resolve: &V<'py>,
    trusted: &V<'py>,
    error: &V<'py>,
) -> PyResult<Pair<'py>> {
    let uid = job.getattr("user_id")?;
    active.call1((&uid,))?;
    let (id, name, url): Triple = job
        .getattr("dubbing")?
        .get_item("sources")?
        .get_item(kind)?
        .extract()?;
    let (conn, model): Pair = resolve.call1((uid, kind, &id, &name))?.extract()?;
    let target = (id, name, url).into_pyobject(job.py())?;
    if !trusted.call1((&conn,))?.is_truthy()? || !dub_target_matches(&conn, &model, &target)? {
        return fail(error, 409, "dub", BAD_DUB);
    }
    Ok((conn, model))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<SpeechSubmission>()?;
    m.add_function(wrap_pyfunction!(audio_owned, m)?)?;
    m.add_function(wrap_pyfunction!(speech_text_input, m)?)?;
    m.add_function(wrap_pyfunction!(speech_voice_name, m)?)?;
    m.add_function(wrap_pyfunction!(speech_from_mcp, m)?)?;
    m.add_function(wrap_pyfunction!(speech_from_model, m)?)?;
    m.add_function(wrap_pyfunction!(speech_enqueue, m)?)?;
    m.add_function(wrap_pyfunction!(speech_chat_rows, m)?)?;
    m.add_function(wrap_pyfunction!(speech_read_voice, m)?)?;
    m.add_function(wrap_pyfunction!(speech_default, m)?)?;
    m.add_function(wrap_pyfunction!(speech_restriction, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_card, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_finish, m)?)?;
    m.add_function(wrap_pyfunction!(voice_saved_draft, m)?)?;
    m.add_function(wrap_pyfunction!(dub_request, m)?)?;
    m.add_function(wrap_pyfunction!(dub_connection, m)?)?;
    Ok(())
}
