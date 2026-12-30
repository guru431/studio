//! От допуска к записи хода до передачи браузеру или запуска серверного потока.
use crate::agent_json::json_encode;
use crate::chat_submission::{chat_api_route, chat_submit_api, rejected};
use crate::dialog_messages::{dialog_answer_sources, dialog_answer_status, dialog_browser_status};
use crate::dialog_stream_flow::dialog_cancelled_stream;
use crate::dialog_turns::browser_turn;
use crate::sqlite::{Obj, write};
use pyo3::exceptions::{PyException, PyOSError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice};

type Dict<'py> = Bound<'py, PyDict>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

fn receipt<'py>(app: &Obj<'py>, chat: &Obj<'py>, body: &Obj<'py>) -> PyResult<Option<Dict<'py>>> {
    let previous = app.call_method1("_turn_receipt", (chat, body.getattr("request_id")?, body))?;
    if previous.is_none() {
        return Ok(None);
    }
    let saved = obj!(app.py(), "replayed"=>true);
    saved.call_method1("update", (previous,))?;
    Ok(Some(saved))
}

#[pyfunction]
fn chat_turn_start<'py>(
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<(Obj<'py>, Option<Dict<'py>>)> {
    let app = uid.py().import("chat")?;
    app.getattr("operations")?.call_method1("check", (uid,))?;
    let row = app.call_method1("_chat_row", (uid, chat))?;
    let saved = receipt(&app, chat, body)?;
    if saved.is_none() {
        app.call_method1("_busy", (chat,))?;
    }
    Ok((row, saved))
}

#[pyfunction]
fn chat_turn_write<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    row: &Obj<'py>,
    body: &Obj<'py>,
    uploads: Pair<'py>,
    target: Triple<'py>,
    budget: (f64, i64),
) -> PyResult<(Option<Dict<'py>>, Option<Dict<'py>>)> {
    let py = db.py();
    let app = py.import("chat")?;
    let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let chat = row.get_item("id")?;
    app.getattr("operations")?.call_method1("check", (&uid,))?;
    app.getattr("auth")?.call_method1("recheck", (request,))?;
    if let Some(saved) = receipt(&app, &chat, body)? {
        return Ok((Some(saved), None));
    }
    let conn = target.0.clone();
    let files = uploads.1.clone();
    let route = chat_api_route(&uid, &chat, body, uploads, target)?;
    let preview = route.get_item(0)?;
    let via = route.get_item(3)?;
    let now = app.getattr("clock")?.call_method0("NOW")?;
    let answer = py.import("uuid")?.call_method0("uuid4")?.getattr("hex")?;
    let args = (
        conn,
        route.get_item(1)?,
        via.clone(),
        route.get_item(5)?.is_truthy()?,
    );
    let input = (files, route.get_item(4)?, now, answer);
    let limits = (route.get_item(2)?.extract()?, budget.0, budget.1);
    // Вторая проверка получателя, вложения и квитанция входят в один COMMIT.
    let options = write(db, false, || {
        chat_submit_api(db, &uid, row, body, args, input, limits)
    })?;
    options.set_item("cleaner_preview", preview)?;
    options.set_item("via", via)?;
    Ok((None, Some(options)))
}

/// Каталог MCP нужен только в ходу через сервер с известным окном модели.
#[pyfunction]
fn chat_turn_estimate<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    body: &Obj<'py>,
    target: Triple<'py>,
    files: &Obj<'py>,
) -> PyResult<(f64, Option<Obj<'py>>)> {
    let app = uid.py().import("chat")?;
    let (conn, model, limit) = target;
    let rate = app.call_method1("ratio", (&conn, &model))?.extract()?;
    if limit.is_none()
        || !conn.getattr("proxied")?.is_truthy()?
        || conn.getattr("cleaner")?.is_truthy()?
    {
        return Ok((rate, None));
    }
    let mut text = body.getattr("text")?;
    if body.getattr("regenerate")?.is_truthy()? {
        let last = app.call_method1("_last_user", (row.get_item("id")?,))?;
        if last.is_truthy()? {
            text = last.get_item("content")?;
        }
    }
    let operation = app
        .getattr("chat_context")?
        .call_method1("_turn_specs", (uid, row, conn, model, text, files))?;
    Ok((rate, Some(operation)))
}

/// После COMMIT прямому клиенту нужно собрать знания до выдачи JSON.
/// Поток через сервер может получить их позже, пока клиент принимает пинги.
#[pyfunction]
fn chat_turn_load<'py>(
    options: &Obj<'py>,
    refs: &Dict<'py>,
) -> PyResult<(Option<Obj<'py>>, Option<Bound<'py, PyList>>)> {
    let py = options.py();
    let app = py.import("chat")?;
    let uid = options.get_item("user_id")?;
    let id = options.get_item("chat_id")?;
    if options.get_item("search")?.is_truthy()? {
        let conn = options.get_item("conn")?;
        if !conn.getattr("proxied")?.is_truthy()? {
            let found = PyList::empty(py);
            let args = (
                uid,
                id,
                options.get_item("user_message_id")?,
                options.get_item("model")?,
                conn,
                options.get_item("system")?,
                options.get_item("limit")?,
                options.get_item("cut")?,
                PyDict::new(py),
            );
            let settings = obj!(py, "ratio"=>options.get_item("ratio")?,
                "extra"=>options.get_item("spec_size")?, "found"=>&found);
            return Ok((
                Some(app.call_method("_turn_context", args, Some(&settings))?),
                Some(found),
            ));
        }
    } else if !options.get_item("scans")?.is_truthy()? {
        let photos = app.call_method1(
            "fill_photos",
            (id, uid, options.get_item("messages")?, refs),
        )?;
        return Ok((Some(photos), None));
    }
    Ok((None, None))
}

#[pyfunction]
fn chat_turn_loaded<'py>(
    db: &Obj<'py>,
    options: &Obj<'py>,
    data: &Obj<'py>,
    found: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if !found.is_none() {
        chat_turn_sources(db, found, &options.get_item("message_id")?)?;
        return Ok(data.clone());
    }
    let app = db.py().import("chat")?;
    app.getattr("operations")?
        .call_method1("check", (options.get_item("user_id")?,))?;
    app.getattr("chat_system")?
        .call_method1("wrap", (options.get_item("system")?, data))
}

#[pyfunction]
fn chat_turn_sources(db: &Obj<'_>, found: &Obj<'_>, answer: &Obj<'_>) -> PyResult<()> {
    let py = db.py();
    let step = py
        .import("chat")?
        .call_method1("_knowledge_step", (found,))?;
    if !step.is_none() {
        let steps = PyList::new(py, [step])?;
        let tools = json_encode(&steps, false, true, false, None, None)?;
        dialog_answer_sources(db, &tools, answer)?;
    }
    Ok(())
}

#[pyfunction]
fn chat_turn_failed<'py>(chat: &Obj<'py>, answer: &Obj<'py>, exc: &Obj<'py>) -> PyResult<()> {
    let py = chat.py();
    let app = py.import("chat")?;
    let storage = exc.is_instance_of::<PyOSError>();
    let words = if storage {
        app.getattr("STORAGE")?
    } else if exc.is_instance(&app.getattr("HTTPException")?)?
        && exc.getattr("status_code")?.eq(413)?
    {
        exc.getattr("detail")?.get_item("message")?
    } else {
        py.None().into_bound(py)
    };
    let content = if words.is_truthy()? {
        words.clone()
    } else {
        "".into_pyobject(py)?.into_any()
    };
    app.getattr("chat_records")?.call_method(
        "_finish",
        (answer, chat, content, "error"),
        Some(&obj!(py, "error"=>&words)),
    )?;
    if storage {
        app.getattr("log")?.call_method1(
            "warning",
            (
                "чат %s: вложение не прочиталось (%s)",
                chat.get_item(PySlice::new(py, 0, 8, 1))?,
                exc.get_type().name()?,
            ),
        )?;
        return Err(rejected(&app, 503, "storage", words)?);
    }
    Ok(())
}

#[pyfunction]
fn chat_turn_ready<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    options: &Dict<'py>,
    messages: &Obj<'py>,
    refs: &Obj<'py>,
    remote: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let app = py.import("chat")?;
    let data = options.as_any();
    let user = data.get_item("user_message_id")?;
    let answer = data.get_item("message_id")?;
    let row = dialog_answer_status(db, &answer)?;
    if row.is_none() {
        return Err(PyErr::from_value(app.call_method0("_gone")?));
    }
    let prefix = PySlice::new(py, 0, 8, 1);
    let chat_id = data.get_item("chat_id")?.get_item(&prefix)?;
    let answer_id = answer.get_item(&prefix)?;
    let status = row.get_item("status")?;
    if !status.eq("streaming")? {
        app.getattr("log")?.call_method1(
            "info",
            (
                "чат %s: ход %s остановлен до запроса к модели",
                chat_id,
                answer_id,
            ),
        )?;
        let stream = app.call_method1("_ended", (user, answer, status))?;
        let headers = obj!(py, "Cache-Control"=>"no-store", "X-Accel-Buffering"=>"no");
        return app.call_method(
            "StreamingResponse",
            (stream,),
            Some(&obj!(py, "media_type"=>"text/event-stream","headers"=>headers)),
        );
    }
    let conn = data.get_item("conn")?;
    let via = options.call_method1("pop", ("via",))?;
    let suffix = if conn.getattr("routed")?.is_truthy()? {
        " через Cleaner"
    } else {
        ""
    };
    app.getattr("log")?.call_method1(
        "info",
        ("чат %s: ход %s, %s%s", chat_id, answer_id, via, suffix),
    )?;
    if !conn.getattr("proxied")?.is_truthy()? {
        let url = app
            .getattr("connections")?
            .call_method1("chat_url", (&conn,))?;
        let model = app
            .getattr("model_options")?
            .call_method1("api_id", (&conn, "chat", data.get_item("model")?))?;
        return Ok(browser_turn(
            (user, answer),
            &url,
            &model,
            messages,
            data.get_item("params")?.cast()?,
            data.get_item("sampling")?.cast()?,
            &data.get_item("thinking")?,
        )?
        .into_any());
    }
    options.set_item("messages", messages)?;
    options.set_item("photos", refs)?;
    options.set_item("cleaner_chat", remote)?;
    let task = app.call_method("StreamTask", (), Some(options))?;
    app.call_method1("_start_stream", (task, user, request))
}

#[pyfunction]
fn chat_browser_answer<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    message: &Obj<'py>,
    body: &Obj<'py>,
    retry: bool,
) -> PyResult<bool> {
    let app = db.py().import("chat")?;
    match dialog_browser_status(db, chat, message, body)? {
        Some("saved") => Ok(true),
        Some("new") if !retry => Ok(false),
        None if !retry => Err(PyErr::from_value(
            app.call_method1("_gone", ("такого сообщения нет",))?,
        )),
        _ => Err(rejected(&app, 409, "state", "этот ответ уже сохранён")?),
    }
}

#[pyfunction]
fn chat_cancel_tasks<'py>(streams: &Obj<'py>, shutdown: bool) -> PyResult<Vec<Obj<'py>>> {
    if shutdown {
        for task in streams.try_iter()? {
            task?.setattr("shutdown", true)?;
        }
    }
    let mut tasks = Vec::new();
    for stream in streams.try_iter()? {
        let task = stream?.getattr("task")?;
        task.call_method0("cancel")?;
        tasks.push(task);
    }
    Ok(tasks)
}

#[pyfunction]
fn chat_cancel_finish<'py>(
    streams: &Obj<'py>,
    active: &Dict<'py>,
    interrupted: &Obj<'py>,
    finish: &Obj<'py>,
    ended: &Obj<'py>,
    log: &Obj<'py>,
) -> PyResult<()> {
    let py = streams.py();
    let prefix = PySlice::new(py, 0, 8, 1);
    for stream in streams.try_iter()? {
        let stream = stream?;
        let result = dialog_cancelled_stream(&stream, interrupted, finish, ended);
        let id = stream.getattr("message_id")?;
        if active.get_item(&id)?.is_some_and(|s| s.is(&stream)) {
            active.del_item(&id)?;
        }
        if let Err(err) = result {
            if !err.is_instance_of::<PyException>(py) {
                return Err(err);
            }
            log.call_method1(
                "warning",
                (
                    "чат %s: ответ %s — итог не записан (%s)",
                    stream.getattr("chat_id")?.get_item(&prefix)?,
                    id.get_item(&prefix)?,
                    err.get_type(py).name()?,
                ),
            )?;
        }
    }
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_turn_estimate, m)?)?;
    m.add_function(wrap_pyfunction!(chat_turn_load, m)?)?;
    m.add_function(wrap_pyfunction!(chat_turn_loaded, m)?)?;
    m.add_function(wrap_pyfunction!(chat_turn_start, m)?)?;
    m.add_function(wrap_pyfunction!(chat_turn_write, m)?)?;
    m.add_function(wrap_pyfunction!(chat_turn_sources, m)?)?;
    m.add_function(wrap_pyfunction!(chat_turn_failed, m)?)?;
    m.add_function(wrap_pyfunction!(chat_turn_ready, m)?)?;
    m.add_function(wrap_pyfunction!(chat_browser_answer, m)?)?;
    m.add_function(wrap_pyfunction!(chat_cancel_tasks, m)?)?;
    m.add_function(wrap_pyfunction!(chat_cancel_finish, m)?)?;
    Ok(())
}
