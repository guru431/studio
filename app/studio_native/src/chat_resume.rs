//! Карточки паузы. Повтор доставки, выбор модели и однократное возобновление.
use crate::async_task::{Task, Value};
use crate::chat_submission::{rejected, streams_full};
use crate::context::photo_parts;
use crate::dialog_rules::dialog_pending_model;
use crate::dialog_store::checked_receipt;
use crate::dialog_turns::pending_signature;
use crate::pause_store::{pending_reopen, pending_save};
use crate::response::paused_turn;
use crate::sqlite::{Obj, write};
use crate::turn_acceptance::{turn_pending_current, turn_pending_input};
use crate::turn_preparation::turn_resume_options;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyString, PyTuple};

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

fn gone(app: &Obj<'_>) -> PyResult<PyErr> {
    rejected(
        app,
        409,
        "pending_gone",
        "на этот вопрос уже ответили или он больше не ждёт",
    )
}
fn changed(app: &Obj<'_>) -> PyResult<PyErr> {
    rejected(
        app,
        409,
        "connection_changed",
        "подключение или модель диалога изменились — отправьте сообщение заново",
    )
}

#[pyfunction]
#[pyo3(signature=(db, chat, pid, body, pending=None))]
fn chat_pause_receipt<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    pid: &Obj<'py>,
    body: &Obj<'py>,
    pending: Option<&Obj<'py>>,
) -> PyResult<Option<Obj<'py>>> {
    let py = db.py();
    let app = py.import("chat_pending")?;
    if let Some(card) = pending {
        let age = app
            .getattr("clock")?
            .call_method0("NOW")?
            .sub(card.get_item("created")?)?;
        if age.gt(app.getattr("PENDING_TTL_SEC")?)? {
            app.call_method1("_expire", (card,))?;
            return Err(gone(&app)?);
        }
    }
    let Some(receipt) = checked_receipt(db, chat, &body.getattr("request_id")?, || {
        Ok(Some(
            PyString::new(py, &pending_signature(pid, body)?).into_any(),
        ))
    })?
    else {
        return Ok(None);
    };
    if receipt.eq("request_conflict")? {
        return Err(rejected(
            &app,
            409,
            "request_conflict",
            "Эта отправка уже содержит другой ответ",
        )?);
    }
    if receipt.eq("request_gone")? {
        return Err(rejected(
            &app,
            409,
            "request_gone",
            "Ответ этой отправки уже заменён или удалён",
        )?);
    }
    receipt.set_item("replayed", true)?;
    Ok(Some(receipt))
}

#[pyfunction]
fn chat_pause_input<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
    pid: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let app = py.import("chat_pending")?;
    let chat = row.get_item("id")?;
    let rules = (
        app.getattr("ACTIONS")?,
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("PENDING_TTL_SEC")?.extract()?,
    );
    let result = turn_pending_input(
        db,
        pid,
        &chat,
        body,
        rules,
        (app.getattr("_expire")?, app.getattr("_payload")?),
    )?;
    if result.eq("invalid")? {
        return Err(rejected(
            &app,
            422,
            "invalid",
            "такой ответ этой карточке не подходит",
        )?);
    }
    if result.eq("choice")? {
        return Err(rejected(
            &app,
            422,
            "invalid",
            "выберите один из вариантов",
        )?);
    }
    if result.is_none() {
        return Err(gone(&app)?);
    }
    let (pending, payload, answer): Triple<'py> = result.extract()?;
    app.getattr("chat_core")?.call_method1("_busy", (&chat,))?;
    let records = app.getattr("chat_records")?;
    let conn = records.call_method1("_chat_connection", (uid, row.get_item("connection_id")?))?;
    let model = row.get_item("model")?;
    let sid = row.get_item("mcp_model_sid")?;
    if !dialog_pending_model(&payload, &model, &sid, &conn)? {
        return Err(changed(&app)?);
    }
    if sid.is_none() {
        app.getattr("cleaner_route")?
            .call_method1("refuse_forced", (&conn, "chat", &model))?;
        if conn.getattr("shared")?.is_truthy()? {
            records.call_method1("_chat_pair", (uid, conn.getattr("id")?, &model))?;
        }
    }
    Ok((pending, payload, answer, conn, model, sid)
        .into_pyobject(py)?
        .into_any())
}

#[pyfunction]
fn chat_pause_endpoint<'py>(
    payload: &Obj<'py>,
    item: &Obj<'py>,
    tool: &Obj<'py>,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = payload.py();
    let app = py.import("chat_pending")?;
    let endpoint = app
        .getattr("chat_records")?
        .call_method1("_mcp_chat_endpoint", (item,))?
        .cast_into::<PyTuple>()?;
    let target = endpoint.get_slice(2, endpoint.len());
    let saved = payload.call_method1("get", ("mcp_model_target",))?;
    let expected = if saved.is_truthy()? {
        py.get_type::<PyTuple>().call1((saved,))?
    } else {
        PyTuple::empty(py).into_any()
    };
    if !target.eq(expected)?
        || !app
            .getattr("mcp_sections")?
            .call_method1("chat_controls", (tool,))?
            .get_item("mcp_ok")?
            .is_truthy()?
    {
        return Err(changed(&app)?);
    }
    Ok(target)
}

#[pyfunction]
fn chat_pause_reopen<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    pending: &Obj<'py>,
    body: &Obj<'py>,
) -> PyResult<Triple<'py>> {
    let py = db.py();
    let app = py.import("chat_pending")?;
    let core = app.getattr("chat_core")?;
    let chat = row.get_item("id")?;
    let fresh = core.call_method1("_chat_row", (uid, &chat))?;
    let upstream = app.getattr("upstream")?;
    let checks = (
        app.getattr("chat_records")?.getattr("_chat_pair")?,
        app.getattr("connections")?.getattr("token")?,
        upstream.getattr("ConnectionChanged")?,
        upstream.getattr("UpstreamRefused")?,
    );
    if !turn_pending_current(uid, &fresh, row, conn, checks)? {
        return Err(changed(&app)?);
    }
    let max = app
        .getattr("chat_limits")?
        .getattr("USER_STREAMS")?
        .extract()?;
    let controls = (
        app.getattr("clock")?.getattr("NOW")?,
        core.getattr("_busy")?,
        max,
    );
    let Some(reopened) = pending_reopen(
        db,
        uid,
        &chat,
        pending,
        body,
        app.getattr("RESOLVE")?.extract()?,
        controls,
    )?
    else {
        return Err(gone(&app)?);
    };
    if reopened.eq("streams")? {
        return Err(streams_full(&app, max)?);
    }
    let (mid, message, user_mid): Triple<'py> = reopened.extract()?;
    let sid = row.get_item("mcp_model_sid")?;
    let tools =
        if fresh.get_item("web")?.is_truthy()? && !fresh.get_item("protected_used")?.is_truthy()? {
            app.getattr("web")?.call_method(
                "tools_for",
                (conn,),
                Some(&obj!(py,"mcp_model"=>!sid.is_none())),
            )?
        } else {
            PyList::empty(py).into_any()
        };
    let ids = app
        .getattr("mcp_sources")?
        .call_method1("dialog_servers", (uid, &fresh, conn))?;
    let fields = obj!(py,"user_id"=>uid,"chat_id"=>chat,"message_id"=>mid,"conn"=>conn,"model"=>row.get_item("model")?,"tools"=>tools,"mcp_model_sid"=>sid,"mcp_ids"=>ids,"user_message_id"=>user_mid);
    Ok((fields.into_any(), message, fresh))
}

#[pyfunction]
fn chat_pause_stream<'py>(
    saved: Triple<'py>,
    payload: &Bound<'py, PyDict>,
    response: Triple<'py>,
    selection: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let py = payload.py();
    let app = py.import("chat_pending")?;
    let (fields, message, row) = saved;
    let (target, tool, limit) = selection;
    let conn = fields.get_item("conn")?;
    let model = fields.get_item("model")?;
    let handlers = (
        app.getattr("chat_records")?.getattr("reasoning_options")?,
        app.getattr("profiles")?.getattr("request_params")?,
    );
    let options = turn_resume_options(
        &message,
        payload,
        response,
        &row,
        (conn.clone(), model.clone(), tool.clone()),
        handlers,
    )?;
    options.update(fields.cast::<PyDict>()?.as_mapping())?;
    options.set_item("mcp_model_target", target)?;
    options.set_item("mcp_model_tool", tool)?;
    options.set_item("limit", limit)?;
    let ratio = if conn.is_none() {
        app.getattr("chat_limits")?.getattr("DEFAULT_RATIO")?
    } else {
        app.getattr("chat_core")?
            .call_method1("ratio", (conn, model))?
    };
    let known = if fields.get_item("tools")?.is_truthy()? {
        app.getattr("chat_context")?
            .call_method1("_known_links", (fields.get_item("chat_id")?,))?
    } else {
        PyDict::new(py).into_any()
    };
    options.set_item("ratio", ratio)?;
    options.set_item("known", known)?;
    options.set_item(
        "mcp_explicit",
        app.getattr("mcp_client")?.call_method1(
            "present",
            (fields.get_item("user_id")?, row.get_item("mcp_ids")?),
        )?,
    )?;
    app.getattr("chat_stream")?
        .call_method("StreamTask", (), Some(&options))
}

/// Повторно проверяем подтверждение после ожидания каталога и окна модели.
/// До фиксации карточки нет await, второй ответ увидит ту же квитанцию.
#[pyfunction]
fn chat_pause_commit<'py>(
    db: &Obj<'py>,
    request: &Obj<'py>,
    row: &Obj<'py>,
    pid: &Obj<'py>,
    body: &Obj<'py>,
    context: (Obj<'py>, Obj<'py>, Bound<'py, PyDict>, Obj<'py>),
    selection: Triple<'py>,
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let app = py.import("chat_pending")?;
    let uid = request.getattr("state")?.getattr("user")?.getattr("id")?;
    let chat = row.get_item("id")?;
    let (conn, card, payload, answer) = context;
    app.getattr("auth")?.call_method1("recheck", (request,))?;
    app.getattr("operations")?.call_method1("check", (&uid,))?;
    if let Some(receipt) = chat_pause_receipt(db, &chat, pid, body, Some(&card))? {
        return Ok(receipt);
    }
    let saved = write(db, false, || {
        chat_pause_reopen(db, &uid, row, &conn, &card, body)
    })?;
    let id = saved.0.get_item("message_id")?;
    let prefix = PySlice::new(py, 0, 8, 1);
    let action = body.getattr("action")?;
    app.getattr("log")?.call_method1(
        "info",
        (
            "чат %s: ответ %s — продолжение после паузы %s (%s)",
            chat.get_item(&prefix)?,
            id.get_item(&prefix)?,
            pid.get_item(prefix)?,
            &action,
        ),
    )?;
    let stream = chat_pause_stream(
        saved,
        &payload,
        (card.get_item("kind")?, action, answer),
        selection,
    )?;
    let user = stream.getattr("user_message_id")?;
    let user = if user.is_truthy()? {
        user
    } else {
        PyString::new(py, "").into_any()
    };
    py.import("chat")?
        .call_method1("_start_stream", (stream, user, request))
}

#[pyfunction]
fn chat_pause<'py>(
    task: &Obj<'py>,
    kind: &Obj<'py>,
    call: &Obj<'py>,
    view: &Bound<'py, PyDict>,
) -> PyResult<Obj<'py>> {
    let py = task.py();
    let app = py.import("chat_pending")?;
    let id = py.import("uuid")?.call_method0("uuid4")?.getattr("hex")?;
    // Фото в снимке паузы хранятся ссылками. При продолжении прочитаем их заново.
    let refs = photo_parts(
        py,
        task.getattr("messages")?.cast()?,
        task.getattr("photos")?.cast()?,
        None,
    )?;
    let payload = paused_turn(task, call, view, &refs, &app.getattr("_target")?)?;
    let handlers = (
        app.getattr("security")?.getattr("encrypt")?,
        app.getattr("clock")?.getattr("NOW")?,
        app.getattr("waiting_step")?,
    );
    pending_save(
        &py.import("state")?.getattr("DB")?,
        &id,
        task,
        kind,
        &payload,
        view,
        handlers,
    )?;
    let chat = task.getattr("chat_id")?;
    app.call_method1("notify", (task.getattr("user_id")?, &chat))?;
    let prefix = PySlice::new(py, 0, 8, 1);
    app.getattr("log")?.call_method1(
        "info",
        (
            "чат %s: ответ %s — пауза %s (%s)",
            chat.get_item(&prefix)?,
            task.getattr("message_id")?.get_item(&prefix)?,
            id.get_item(prefix)?,
            kind,
        ),
    )?;
    Ok(id)
}

#[pyfunction]
fn chat_answer_pending(chat: Value, pid: Value, body: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, row, replay) = Python::attach(|py| -> PyResult<_> {
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            let row = py
                .import("chat_core")?
                .call_method1("_chat_row", (&uid, &chat))?;
            let db = py.import("state")?.getattr("DB")?;
            let replay = chat_pause_receipt(&db, chat.bind(py), pid.bind(py), body.bind(py), None)?;
            Ok((uid.unbind(), row.unbind(), replay.map(Bound::unbind)))
        })?;
        if let Some(replay) = replay {
            return Ok(replay);
        }
        let (pending, payload, answer, conn, model, sid) = Python::attach(|py| {
            let db = py.import("state")?.getattr("DB")?;
            chat_pause_input(&db, uid.bind(py), row.bind(py), pid.bind(py), body.bind(py))?
                .extract::<(Value, Value, Value, Value, Value, Option<Value>)>()
        })?;
        let (target, tool, limit) = if let Some(sid) = sid {
            let checked = io
                .wait(|py| {
                    py.import("mcp_sections")?
                        .call_method1("check_chat_model", (&uid, &sid, &model))
                })
                .await?;
            let (target, tool) = Python::attach(|py| -> PyResult<_> {
                let item = checked.bind(py).get_item(0)?;
                let tool = checked.bind(py).get_item(1)?;
                let target = chat_pause_endpoint(payload.bind(py), &item, &tool)?;
                Ok((target.into_any().unbind(), tool.unbind()))
            })?;
            let limit = io
                .wait(|py| {
                    py.import("mcp_sections")?
                        .call_method1("chat_model_window", (&uid, &sid, &model))
                })
                .await?;
            (target, tool, limit)
        } else {
            let limit = io
                .wait(|py| {
                    py.import("chat_context")?.call_method(
                        "model_window",
                        (&conn, &model),
                        Some(&obj!(py, "sending"=>true)),
                    )
                })
                .await?;
            Python::attach(|py| (py.None(), py.None(), limit))
        };
        Python::attach(|py| {
            let db = py.import("state")?.getattr("DB")?;
            let context = (
                conn.into_bound(py),
                pending.into_bound(py),
                payload.into_bound(py).cast_into()?,
                answer.into_bound(py),
            );
            let selection = (
                target.into_bound(py),
                tool.into_bound(py),
                limit.into_bound(py),
            );
            chat_pause_commit(
                &db,
                request.bind(py),
                row.bind(py),
                pid.bind(py),
                body.bind(py),
                context,
                selection,
            )
            .map(Bound::unbind)
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_pause, m)?)?;
    m.add_function(wrap_pyfunction!(chat_answer_pending, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pause_commit, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pause_receipt, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pause_input, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pause_endpoint, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pause_reopen, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pause_stream, m)?)?;
    Ok(())
}
