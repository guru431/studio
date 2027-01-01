//! От допуска к записи хода до передачи браузеру или запуска серверного потока.
use crate::agent_json::json_encode;
use crate::async_task::{Io, Task, Value};
use crate::chat_submission::{
    chat_api_input, chat_api_route, chat_mcp_post, chat_submit_api, rejected,
};
use crate::dialog_messages::{dialog_answer_sources, dialog_answer_status, dialog_browser_status};
use crate::dialog_stream_flow::dialog_cancelled_stream;
use crate::dialog_turns::{browser_answer_fields, browser_turn};
use crate::sqlite::{Obj, write};
use crate::turn::spec_tokens;
use pyo3::exceptions::{PyException, PyOSError, PyRuntimeError};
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
pub(super) fn chat_cancel_tasks<'py>(
    streams: &Obj<'py>,
    shutdown: bool,
) -> PyResult<Vec<Obj<'py>>> {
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
pub(super) fn chat_cancel_finish<'py>(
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

#[pyfunction]
fn chat_start_stream<'py>(
    task: &Obj<'py>,
    user_mid: &Obj<'py>,
    request: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = task.py();
    let app = py.import("chat")?;
    app.getattr("STREAMS")?
        .set_item(task.getattr("message_id")?, task)?;
    task.setattr(
        "task",
        py.import("asyncio")?
            .call_method1("create_task", (task.call_method0("run")?,))?,
    )?;
    let digest = request.getattr("state")?.getattr_opt("digest")?;
    app.call_method1("_EventStream", (task, user_mid, digest))
}

/// Проверка модели и окна предшествует записи. Повторный допуск и
/// идемпотентность обеспечиваются chat_mcp_post после обоих ожиданий.
#[pyfunction]
fn chat_create_mcp_turn(uid: Value, row: Value, body: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (sid, model) = Python::attach(|py| -> PyResult<_> {
            let row = row.bind(py);
            Ok((
                row.get_item("mcp_model_sid")?.unbind(),
                row.get_item("model")?.unbind(),
            ))
        })?;
        let checked = io
            .wait(|py| {
                let files = body.getattr(py, "attachment_ids")?.is_truthy(py)?;
                py.import("mcp_sections")?.call_method(
                    "check_chat_model",
                    (&uid, &sid, &model),
                    Some(&obj!(py, "attachments"=>files)),
                )
            })
            .await?;
        let limit = io
            .wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("chat_model_window", (&uid, &sid, &model))
            })
            .await?;
        Python::attach(|py| {
            let pair = checked.bind(py);
            chat_mcp_post(
                &py.import("state")?.getattr("DB")?,
                request.bind(py),
                row.bind(py),
                body.bind(py),
                &pair.get_item(0)?,
                &pair.get_item(1)?,
                limit.extract(py)?,
            )
            .map(Bound::unbind)
        })
    })
}

async fn load_turn(io: &Io, options: &Py<PyDict>, refs: &Py<PyDict>) -> PyResult<Value> {
    let (operation, found) = Python::attach(|py| {
        chat_turn_load(options.bind(py).as_any(), refs.bind(py))
            .map(|(op, found)| (op.map(Bound::unbind), found.map(Bound::unbind)))
    })?;
    let Some(operation) = operation else {
        return Python::attach(|py| {
            options
                .bind(py)
                .as_any()
                .get_item("messages")
                .map(Bound::unbind)
        });
    };
    let messages = io.wait(|py| Ok(operation.into_bound(py))).await?;
    Python::attach(|py| {
        let db = py.import("state")?.getattr("DB")?;
        let found = found.map_or_else(|| py.None(), Py::into_any);
        chat_turn_loaded(
            &db,
            options.bind(py).as_any(),
            messages.bind(py),
            found.bind(py),
        )
        .map(Bound::unbind)
    })
}

#[pyfunction]
fn chat_create_turn(chat: Value, body: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, row, replay) = Python::attach(|py| -> PyResult<_> {
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            let (row, old) = chat_turn_start(&uid, chat.bind(py), body.bind(py))?;
            Ok((uid.unbind(), row.unbind(), old.map(Bound::unbind)))
        })?;
        if let Some(replay) = replay {
            return Ok(replay.into_any());
        }
        let mcp =
            Python::attach(|py| row.bind(py).get_item("mcp_model_sid").map(|v| !v.is_none()))?;
        if mcp {
            return io
                .wait(|py| {
                    py.import("chat")?
                        .call_method1("create_mcp_turn", (uid, row, body, request))
                })
                .await;
        }
        let (conn, model, edit, files, routed) = Python::attach(|py| -> PyResult<_> {
            let (conn, model, edit, files) =
                chat_api_input(uid.bind(py), row.bind(py), body.bind(py))?;
            let routed = conn.getattr("routed")?.is_truthy()?;
            Ok((
                conn.unbind(),
                model.unbind(),
                edit.unbind(),
                files.unbind(),
                routed,
            ))
        })?;
        // Недоступный Cleaner не должен оставлять в базе сообщение пользователя.
        let remote = if routed {
            io.wait(|py| {
                py.import("cleaner_route")?
                    .call_method1("context", (&conn, "chat", &chat))
            })
            .await?
        } else {
            Python::attach(|py| py.None())
        };
        let limit = io
            .wait(|py| {
                py.import("chat_context")?.call_method(
                    "model_window",
                    (&conn, &model),
                    Some(&obj!(py, "sending"=>true)),
                )
            })
            .await?;
        let (rate, estimate) = Python::attach(|py| {
            let target = (
                conn.clone_ref(py).into_bound(py),
                model.clone_ref(py).into_bound(py),
                limit.clone_ref(py).into_bound(py),
            );
            chat_turn_estimate(
                uid.bind(py),
                row.bind(py),
                body.bind(py),
                target,
                files.bind(py),
            )
            .map(|(rate, estimate)| (rate, estimate.map(Bound::unbind)))
        })?;
        let tokens = if let Some(estimate) = estimate {
            let specs = io.wait(|py| Ok(estimate.into_bound(py))).await?;
            Python::attach(|py| spec_tokens(specs.bind(py), rate))? as i64
        } else {
            0
        };
        let (replay, options) = Python::attach(|py| -> PyResult<_> {
            let db = py.import("state")?.getattr("DB")?;
            let target = (
                conn.into_bound(py),
                model.into_bound(py),
                limit.into_bound(py),
            );
            let uploads = (edit.into_bound(py), files.into_bound(py));
            let (replay, options) = chat_turn_write(
                &db,
                request.bind(py),
                row.bind(py),
                body.bind(py),
                uploads,
                target,
                (rate, tokens),
            )?;
            Ok((replay.map(Bound::unbind), options.map(Bound::unbind)))
        })?;
        if let Some(replay) = replay {
            return Ok(replay.into_any());
        }
        let options = options.ok_or_else(|| PyRuntimeError::new_err("missing turn parameters"))?;
        let refs = Python::attach(|py| PyDict::new(py).unbind());
        let loaded = load_turn(&io, &options, &refs).await;
        Python::attach(|py| {
            let options = options.bind(py);
            let messages = match loaded {
                Ok(messages) => messages,
                Err(err) => {
                    // После COMMIT даже отмена во время чтения фото должна освободить диалог.
                    let answer = options.as_any().get_item("message_id")?;
                    chat_turn_failed(chat.bind(py), &answer, err.value(py).as_any())?;
                    return Err(err);
                }
            };
            let db = py.import("state")?.getattr("DB")?;
            chat_turn_ready(
                &db,
                request.bind(py),
                options,
                messages.bind(py),
                refs.bind(py),
                remote.bind(py),
            )
            .map(Bound::unbind)
        })
    })
}

/// Идемпотентная доставка прямого ответа. После записи файлов другая вкладка
/// уже могла сохранить тот же ответ, тогда достаточно сверить содержимое.
#[pyfunction]
pub(super) fn chat_put_answer(
    chat: Value,
    message: Value,
    body: Value,
    request: Value,
    guard: Value,
) -> Task {
    Task::new(move |io| async move {
        let pending = Python::attach(|py| -> PyResult<_> {
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            let app = py.import("chat")?;
            app.call_method1("_chat_row", (&uid, &chat))?;
            let db = py.import("state")?.getattr("DB")?;
            if chat_browser_answer(&db, chat.bind(py), message.bind(py), body.bind(py), false)? {
                return Ok(None);
            }
            let options = browser_answer_fields(body.bind(py))?;
            options.set_item("guard", guard)?;
            let args = (
                uid,
                &message,
                &chat,
                body.getattr(py, "content")?,
                body.getattr(py, "status")?,
            );
            Ok(Some(
                app.call_method("_finish_answer", args, Some(&options))?
                    .unbind(),
            ))
        })?;
        if let Some(operation) = pending {
            let finished = io.wait(|py| Ok(operation.into_bound(py))).await?;
            Python::attach(|py| -> PyResult<()> {
                if finished.is_truthy(py)? {
                    let prefix = PySlice::new(py, 0, 8, 1);
                    py.import("chat")?.getattr("log")?.call_method1(
                        "info",
                        (
                            "чат %s: ответ %s от браузера — %s",
                            chat.bind(py).get_item(&prefix)?,
                            message.bind(py).get_item(prefix)?,
                            body.getattr(py, "status")?,
                        ),
                    )?;
                } else {
                    let db = py.import("state")?.getattr("DB")?;
                    chat_browser_answer(&db, chat.bind(py), message.bind(py), body.bind(py), true)?;
                }
                Ok(())
            })?;
        }
        Python::attach(|py| {
            Ok(
                obj!(py, "id"=>message, "status"=>body.getattr(py, "status")?)
                    .into_any()
                    .unbind(),
            )
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_create_mcp_turn, m)?)?;
    m.add_function(wrap_pyfunction!(chat_create_turn, m)?)?;
    m.add_function(wrap_pyfunction!(chat_start_stream, m)?)?;
    m.add_function(wrap_pyfunction!(chat_put_answer, m)?)?;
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
