//! Граница пересказа, разрешение на отправку истории и выбор последнего сообщения для продолжения.
use crate::async_task::{Io, Task, Value};
use crate::chat_submission::rejected;
use crate::dialog_inputs::dialog_last_skill;
use crate::dialog_messages::{dialog_before_turn, dialog_has_answer, dialog_latest_choice};
use crate::dialog_queries_live::dialog_messages_in_order;
use crate::dialog_state::{dialog_last_user, dialog_summary_prefix};
use crate::dialog_streaming::dialog_protect;
use crate::history::summary_turns;
use crate::project_content::content_summary;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyTuple};

type List<'py> = Bound<'py, PyList>;
type Handlers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn skill_pair((id, text): (Obj<'_>, Obj<'_>)) -> PyResult<(String, String)> {
    Ok((id.extract()?, text.extract()?))
}

#[pyfunction]
pub(super) fn dialog_summary_history<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    upto: &Obj<'py>,
    turns: &List<'py>,
    ids: &List<'py>,
    keep: bool,
    template: &Obj<'py>,
) -> PyResult<(List<'py>, String, Option<String>)> {
    let rows = dialog_messages_in_order(db, chat, false)?;
    let applied = match dialog_summary_prefix(db, chat, &rows, upto, template)? {
        Some((head, summary, index, skill)) => Some((
            head.extract()?,
            summary.extract()?,
            index,
            skill.map(skill_pair).transpose()?,
        )),
        None => None,
    };
    let skill = if keep {
        None
    } else {
        let mut edge = upto.clone();
        if !ids.is_empty() {
            let last = ids.get_item(ids.len() - 1)?;
            if last.is_truthy()? {
                edge = last.get_item(-1)?;
            }
        }
        dialog_last_skill(db, chat, &edge)?
            .map(skill_pair)
            .transpose()?
    };
    summary_turns(turns, ids, applied, skill)
}

#[pyfunction]
fn dialog_summary_boundary<'py>(db: &Obj<'py>, row: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let chat = row.get_item("id")?;
    let last = dialog_last_user(db, &chat)?;
    if last.is_none() {
        return Ok(None);
    }
    let before = dialog_before_turn(
        db,
        &chat,
        &last.get_item("created")?,
        &last.get_item("rowid")?,
    )?;
    if before.is_none() {
        return Ok(None);
    }
    let id = before.get_item("id")?;
    Ok((!id.eq(row.get_item("summary_upto")?)?).then_some(id))
}

#[pyfunction]
fn dialog_summary_api<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    original: Option<(Obj<'py>, Obj<'py>)>,
    records: &Obj<'py>,
    recipient: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let cid = row.get_item("connection_id")?;
    let model = row.get_item("model")?;
    if let Some((before, expected)) = &original {
        if !cid.eq(before.getattr("id")?)? || !model.eq(expected)? {
            return Ok(py.None().into_bound(py));
        }
    }
    let conn = records.call_method1("_chat_connection", (uid, cid))?;
    if let Some((before, expected)) = &original {
        if conn.is_none()
            || !recipient
                .call1((&conn, expected))?
                .eq(recipient.call1((before, expected))?)?
        {
            return Ok(py.None().into_bound(py));
        }
    } else {
        if conn.is_none() {
            return "no_connection".into_bound_py_any(py);
        }
        if !conn.getattr("proxied")?.is_truthy()? || conn.getattr("cleaner")?.is_truthy()? {
            return "no_compact".into_bound_py_any(py);
        }
        if !model.is_truthy()? {
            return "no_model".into_bound_py_any(py);
        }
    }
    records.call_method1("_admit", (uid, &conn, &model))?;
    if !records
        .call_method1("_consent_free", (&conn, &model))?
        .is_truthy()?
    {
        let target = recipient.call1((&conn, &model))?;
        if records
            .call_method1("_transcript_consent", (row.get_item("id")?, target, model))?
            .get_item(0)?
            .is_truthy()?
        {
            return Err(PyErr::from_value(
                records.call_method1("_external", (conn,))?,
            ));
        }
    }
    Ok(conn)
}

#[pyfunction]
fn dialog_summary_mcp<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    fresh: &Obj<'py>,
    target: &Obj<'py>,
    tool: &Obj<'py>,
    checks: (Obj<'py>, Obj<'py>, Obj<'py>),
) -> PyResult<Option<&'static str>> {
    let (server, records, attachments) = checks;
    let sid = row.get_item("mcp_model_sid")?;
    let model = row.get_item("model")?;
    let current = server.call1((uid, &sid))?;
    if !fresh.get_item("mcp_model_sid")?.eq(sid)?
        || !fresh.get_item("model")?.eq(&model)?
        || !records
            .call_method1("_mcp_chat_endpoint", (current,))?
            .eq(target)?
    {
        return Ok(Some("changed"));
    }
    let id = row.get_item("id")?;
    records.call_method1("_check_mcp_history", (tool, attachments.call1((&id,))?))?;
    Ok(records
        .call_method1("_transcript_consent", (id, target, model))?
        .get_item(0)?
        .is_truthy()?
        .then_some("external"))
}

#[pyfunction]
fn dialog_summary_material<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    task: &Obj<'py>,
    upto: &Obj<'py>,
    keep: bool,
    handlers: Handlers<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let py = db.py();
    let (chat, knowledge, plan_for, too_big, server) = handlers;
    let id = task.getattr("chat_id")?;
    let ids = PyList::empty(py);
    let excerpts = knowledge.call_method1(
        "heads",
        (knowledge.call_method1("big_attachments", (&id,))?,),
    )?;
    let composed = chat.call_method(
        "compose",
        (&id, upto, task.getattr("model")?, 0),
        Some(&obj!(py,"excerpts"=>excerpts,"ids"=>&ids)),
    )?;
    let request = chat.call_method(
        "_for_summary",
        (&id, upto, composed, ids),
        Some(&obj!(py,"keep_skill"=>keep)),
    )?;
    let turns = request.get_item(0)?;
    if !turns.is_truthy()? {
        return Ok(None);
    }
    let seed = request.get_item(1)?;
    let ratio = task.getattr("ratio")?;
    let limit = task.getattr("limit")?;
    let kwargs = obj!(py,"mcp_tool"=>task.getattr("mcp_model_tool")?,"seed"=>&seed);
    let plan = plan_for.call((&turns, &limit, &ratio), Some(&kwargs))?;
    if plan.is_none() {
        let estimate = chat.call_method1("estimate_tokens", (&turns, ratio))?;
        return Err(PyErr::from_value(too_big.call1((estimate, limit))?));
    }
    let sid = task.getattr("mcp_model_sid")?;
    if !sid.is_none()
        && server
            .call1((uid, sid))?
            .get_item("protected")?
            .is_truthy()?
    {
        dialog_protect(db, &id, &py.None().into_bound(py))?;
    }
    Ok(Some((plan, seed, turns).into_bound_py_any(py)?))
}

#[pyfunction]
pub(super) fn dialog_fork_cleaner(
    uid: &Obj<'_>,
    conn_id: &Obj<'_>,
    get: &Obj<'_>,
    denied: &Obj<'_>,
) -> PyResult<bool> {
    let py = uid.py();
    if conn_id.is_none() {
        return Ok(false);
    }
    let conn = match get.call((uid, conn_id), Some(&obj!(py,"gate"=>false))) {
        Ok(conn) => conn,
        Err(e) if e.matches(py, denied)? => return Ok(false),
        Err(e) => return Err(e),
    };
    Ok(conn.getattr("cleaner")?.is_truthy()? || conn.getattr("routed")?.is_truthy()?)
}

#[pyfunction]
pub(super) fn dialog_continue_target<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    row: &Obj<'py>,
    through: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let id = row.get_item("id")?;
    if dialog_has_answer(db, &id)?.is_none() {
        return Ok(db.py().None().into_bound(db.py()));
    }
    if through
        .call1((uid, row.get_item("connection_id")?))?
        .is_truthy()?
    {
        return false.into_bound_py_any(db.py());
    }
    dialog_latest_choice(db, &id)
}

#[pyfunction]
fn chat_summary_connection<'py>(uid: &Obj<'py>, row: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = uid.py().import("chat_summary")?;
    let conn = dialog_summary_api(
        uid,
        row,
        None,
        &app.getattr("chat_records")?,
        &app.getattr("connections")?.getattr("chat_recipient")?,
    )?;
    if conn.eq("no_connection")? {
        return Err(rejected(
            &app,
            409,
            "no_connection",
            "выберите подключение диалога",
        )?);
    }
    if conn.eq("no_compact")? {
        return Err(PyErr::from_value(app.call_method1(
            "HTTPException",
            (409, app.getattr("NO_COMPACT")?),
        )?));
    }
    if conn.eq("no_model")? {
        return Err(rejected(&app, 409, "no_model", "выберите модель диалога")?);
    }
    Ok(conn)
}

#[pyfunction]
fn chat_summary_task<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    limit: &Obj<'py>,
    target: &Obj<'py>,
    tool: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let app = py.import("chat_summary")?;
    let chat = row.get_item("id")?;
    let model = row.get_item("model")?;
    let sid = row.get_item("mcp_model_sid")?;
    if sid.is_none() && limit.is_none() {
        return Err(rejected(
            &app,
            409,
            "no_limit",
            "предел контекста модели неизвестен — сжимать не нужно",
        )?);
    }
    let core = app.getattr("chat_core")?;
    app.getattr("operations")?.call_method1("check", (uid,))?;
    core.call_method1("_busy", (&chat,))?;
    let fresh = core.call_method1("_chat_row", (uid, &chat))?;
    let records = app.getattr("chat_records")?;
    let opts = obj!(py,"user_id"=>uid,"chat_id"=>chat,"message_id"=>"","model"=>&model,"messages"=>PyList::empty(py),"limit"=>limit,"listening"=>false);
    if sid.is_none() {
        let recipient = app.getattr("connections")?.getattr("chat_recipient")?;
        let current = dialog_summary_api(
            uid,
            &fresh,
            Some((conn.clone(), model.clone())),
            &records,
            &recipient,
        )?;
        if current.is_none() {
            return Err(rejected(
                &app,
                409,
                "changed",
                "Модель диалога изменилась — отправьте запрос заново",
            )?);
        }
        opts.set_item("conn", &current)?;
        opts.set_item("ratio", core.call_method1("ratio", (&current, &model))?)?;
        if app
            .getattr("sections")?
            .call_method1("is_local", (&current, &model))?
            .is_truthy()?
        {
            opts.set_item("thinking", false)?;
        }
    } else {
        let client = app.getattr("mcp_client")?;
        let checks = (
            client.getattr("row")?,
            records,
            core.getattr("_attachments")?,
        );
        match dialog_summary_mcp(uid, row, &fresh, target, tool, checks)? {
            Some("changed") => {
                return Err(PyErr::from_value(client.call_method1(
                    "refused",
                    ("Модель диалога изменилась — повторите сжатие", "changed"),
                )?));
            }
            Some("external") => {
                return Err(rejected(
                    &app,
                    409,
                    "external",
                    "Подтвердите отправку расшифровки этой модели в чате",
                )?);
            }
            _ => {}
        }
        if limit.is_none() {
            return Err(rejected(
                &app,
                409,
                "no_limit",
                "Предел контекста модели MCP неизвестен",
            )?);
        }
        let endpoint = target.cast::<PyTuple>()?;
        opts.set_item("conn", py.None())?;
        opts.set_item("mcp_model_sid", sid)?;
        opts.set_item("mcp_model_target", endpoint.get_slice(2, endpoint.len()))?;
        opts.set_item("mcp_model_tool", tool)?;
    }
    let now = app.getattr("clock")?.call_method0("NOW")?;
    opts.set_item(
        "deadline",
        now.add(app.getattr("chat_limits")?.getattr("STREAM_TOTAL_SEC")?)?,
    )?;
    app.getattr("chat_stream")?
        .call_method("StreamTask", (), Some(&opts))
}

#[pyfunction]
fn chat_summary_result<'py>(
    task: &Obj<'py>,
    summary: &Obj<'py>,
    words: &Obj<'py>,
    keep: bool,
    seed: &Obj<'py>,
    turns: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if !summary.is_none() {
        return if keep {
            Ok(summary.clone())
        } else {
            task.call_method1("_retain_summary", (summary, seed, turns))
        };
    }
    let py = task.py();
    let app = py.import("chat_summary")?;
    let limits = app.getattr("chat_limits")?;
    let id = task
        .getattr("chat_id")?
        .get_item(pyo3::types::PySlice::new(py, 0, 8, 1))?;
    limits
        .getattr("log")?
        .call_method1("info", ("чат %s: пересказ не составлен", id))?;
    if words.eq(limits.getattr("SUMMARY_BUSY")?)? {
        return Err(rejected(
            &app,
            503,
            "card",
            limits.getattr("SUMMARY_BUSY")?,
        )?);
    }
    let message = if words.is_truthy()? {
        words.clone()
    } else {
        limits.getattr("SUMMARY_FAILED")?
    };
    Err(rejected(&app, 502, "upstream", message)?)
}

async fn summary_task(io: &Io, uid: &Value, row: &Value) -> PyResult<Value> {
    let (model, sid) = Python::attach(|py| -> PyResult<_> {
        let row = row.bind(py);
        py.import("chat_core")?
            .call_method1("_busy", (row.get_item("id")?,))?;
        Ok((
            row.get_item("model")?.unbind(),
            row.get_item("mcp_model_sid")?.extract::<Option<Value>>()?,
        ))
    })?;
    let (conn, limit, target, tool) = if let Some(sid) = sid {
        let result = io
            .wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("check_chat_model", (uid, &sid, &model))
            })
            .await?;
        let (target, tool) = Python::attach(|py| -> PyResult<_> {
            let item = result.bind(py).get_item(0)?;
            let target = py
                .import("chat_records")?
                .call_method1("_mcp_chat_endpoint", (item,))?;
            Ok((target.unbind(), result.bind(py).get_item(1)?.unbind()))
        })?;
        let limit = io
            .wait(|py| {
                py.import("mcp_sections")?
                    .call_method1("chat_model_window", (uid, &sid, model))
            })
            .await?;
        (Python::attach(|py| py.None()), limit, target, tool)
    } else {
        let conn = Python::attach(|py| {
            chat_summary_connection(uid.bind(py), row.bind(py)).map(Bound::unbind)
        })?;
        let limit = io
            .wait(|py| {
                py.import("chat_context")?.call_method(
                    "model_window",
                    (&conn, model),
                    Some(&obj!(py, "sending"=>true)),
                )
            })
            .await?;
        Python::attach(|py| (conn, limit, py.None(), py.None()))
    };
    Python::attach(|py| {
        chat_summary_task(
            uid.bind(py),
            row.bind(py),
            conn.bind(py),
            limit.bind(py),
            target.bind(py),
            tool.bind(py),
        )
        .map(Bound::unbind)
    })
}

fn nothing(app: &Obj<'_>) -> PyResult<PyErr> {
    rejected(app, 409, "nothing", app.getattr("NOTHING_TO_COMPACT")?)
}

#[pyfunction]
fn chat_summarize_dialog(uid: Value, row: Value, upto: Value, keep: bool, request: Value) -> Task {
    Task::new(move |io| async move {
        let task = summary_task(&io, &uid, &row).await?;
        let (id, material) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_summary")?;
            if !request.is_none(py) {
                app.getattr("auth")?.call_method1("recheck", (&request,))?;
            }
            let handlers = (
                app.getattr("chat_core")?,
                app.getattr("knowledge")?,
                app.getattr("chat_summary_plan")?.getattr("_summary_plan")?,
                app.getattr("chat_context")?.getattr("_too_big")?,
                app.getattr("mcp_client")?.getattr("row")?,
            );
            let db = py.import("state")?.getattr("DB")?;
            let Some(material) = dialog_summary_material(
                &db,
                uid.bind(py),
                task.bind(py),
                upto.bind(py),
                keep,
                handlers,
            )?
            else {
                return Err(nothing(&app)?);
            };
            let id = task.getattr(py, "chat_id")?;
            py.import("chat_limits")?
                .getattr("COMPACTING")?
                .call_method1("add", (&id,))?;
            Ok((id, material.unbind()))
        })?;
        let result = io
            .wait(|py| {
                let plan = material.bind(py).get_item(0)?;
                task.bind(py).call_method1(
                    "_summarize",
                    (
                        plan.get_item(0)?,
                        plan.get_item(1)?,
                        material.bind(py).get_item(1)?,
                    ),
                )
            })
            .await;
        Python::attach(|py| {
            py.import("chat_limits")?
                .getattr("COMPACTING")?
                .call_method1("discard", (id,))?;
            let result = result?.into_bound(py);
            let material = material.bind(py);
            chat_summary_result(
                task.bind(py),
                &result.get_item(0)?,
                &result.get_item(1)?,
                keep,
                &material.get_item(1)?,
                &material.get_item(2)?,
            )
            .map(Bound::unbind)
        })
    })
}

#[pyfunction]
fn chat_compact_dialog(chat: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, row, before) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("chat_summary")?;
            let core = app.getattr("chat_core")?;
            let uid = request
                .bind(py)
                .getattr("state")?
                .getattr("user")?
                .getattr("id")?;
            let row = core.call_method1("_chat_row", (&uid, &chat))?;
            core.call_method1("_busy", (&chat,))?;
            let Some(before) = dialog_summary_boundary(&py.import("state")?.getattr("DB")?, &row)?
            else {
                return Err(nothing(&app)?);
            };
            Ok((uid.unbind(), row.unbind(), before.unbind()))
        })?;
        let summary = io
            .wait(|py| {
                py.import("chat_summary")?.call_method(
                    "summarize_dialog",
                    (&uid, row, &before),
                    Some(&obj!(py,"request"=>request)),
                )
            })
            .await?;
        let estimate = io
            .wait(|py| {
                let app = py.import("chat_summary")?;
                app.getattr("operations")?.call_method1("check", (&uid,))?;
                let core = app.getattr("chat_core")?;
                let row = core.call_method1("_chat_row", (&uid, &chat))?;
                let db = py.import("state")?.getattr("DB")?;
                let clock = py.import("clock")?.getattr("NOW")?;
                if !content_summary(
                    &db,
                    chat.bind(py),
                    before.bind(py),
                    summary.bind(py),
                    &clock,
                )? {
                    return Err(rejected(
                        &app,
                        409,
                        "busy",
                        "диалог изменился во время сжатия — сожмите заново",
                    )?);
                }
                let prefix = PySlice::new(py, 0, 8, 1);
                app.getattr("chat_limits")?.getattr("log")?.call_method1(
                    "info",
                    (
                        "чат %s: пересказ сохранён до %s",
                        chat.bind(py).get_item(&prefix)?,
                        before.bind(py).get_item(prefix)?,
                    ),
                )?;
                app.call_method1("_estimated", (uid, row, core.call_method0("EstimateIn")?))
            })
            .await?;
        Python::attach(|py| {
            let result = obj!(py, "summary_upto"=>before);
            result.call_method1("update", (estimate,))?;
            Ok(result.into_any().unbind())
        })
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(chat_summarize_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(chat_compact_dialog, m)?)?;
    m.add_function(wrap_pyfunction!(chat_summary_connection, m)?)?;
    m.add_function(wrap_pyfunction!(chat_summary_task, m)?)?;
    m.add_function(wrap_pyfunction!(chat_summary_result, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_summary_history, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_summary_boundary, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_summary_api, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_summary_mcp, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_summary_material, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_fork_cleaner, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_continue_target, m)?)?;

    Ok(())
}
