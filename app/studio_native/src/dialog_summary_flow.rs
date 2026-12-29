//! Граница пересказа, разрешение на отправку истории и выбор последнего сообщения для продолжения.
use crate::dialog_inputs::dialog_last_skill;
use crate::dialog_messages::{dialog_before_turn, dialog_has_answer, dialog_latest_choice};
use crate::dialog_queries_live::dialog_messages_in_order;
use crate::dialog_state::{dialog_last_user, dialog_summary_prefix};
use crate::dialog_streaming::dialog_protect;
use crate::history::summary_turns;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type List<'py> = Bound<'py, PyList>;
type Handlers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

fn skill_pair((id, text): (Obj<'_>, Obj<'_>)) -> PyResult<(String, String)> {
    Ok((id.extract()?, text.extract()?))
}

#[pyfunction]
fn dialog_summary_history<'py>(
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
fn dialog_fork_cleaner(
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
fn dialog_continue_target<'py>(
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

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_summary_history, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_summary_boundary, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_summary_api, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_summary_mcp, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_summary_material, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_fork_cleaner, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_continue_target, m)?)?;

    Ok(())
}
