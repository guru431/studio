//! Синхронные этапы подготовки хода. Между ожиданиями сервер заново проверяет права и выбранного получателя.
use crate::context::estimate_tokens;
use crate::dialog_mutations::{cleaner_documents, dialog_last_query};
use crate::dialog_rows::{append_user, pending_table, turn_check};
use crate::dialog_turns::turn_parameters;
use crate::sqlite::{Db, Obj};
use crate::turn::system_messages;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Handlers<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);
type Budget = (Option<i64>, f64, i64, i64);
type Estimate<'py> = (Obj<'py>, Obj<'py>, f64, usize);

#[pyfunction]
pub(super) fn turn_edit_target<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
    user_turn: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let edit = body.getattr("edit")?;
    if edit.is_none() {
        return Ok(None);
    }
    if body.getattr("regenerate")?.is_truthy()? {
        return Ok(Some(PyString::new(db.py(), "invalid").into_any()));
    }
    let target = user_turn.call1((chat, edit.getattr("id")?))?;
    let (sql, args) = dialog_last_query(chat, false)?;
    let last = db.one(&sql, args)?;
    if last.get_item("id")?.eq(edit.getattr("last_id")?)? {
        Ok(Some(target))
    } else {
        Ok(Some(PyString::new(db.py(), "stale").into_any()))
    }
}

#[pyfunction]
pub(super) fn turn_validate_uploads<'py>(
    body: &Obj<'py>,
    attachments: &Obj<'py>,
    saved: &Obj<'py>,
    maximum: usize,
    routed: bool,
) -> PyResult<Option<&'static str>> {
    if let Some(reason) = turn_check(body, attachments, saved, maximum)? {
        return Ok(Some(reason));
    }
    if routed {
        for row in attachments.try_iter()?.chain(saved.try_iter()?) {
            if row?.get_item("kind")?.eq("image")? {
                return Ok(Some("cleaner_images"));
            }
        }
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn turn_cleaner_preview<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    body: &Obj<'py>,
    attachments: &List<'py>,
    choice: Triple<'py>,
    handlers: Handlers<'py>,
) -> PyResult<Obj<'py>> {
    let py = db.py();
    let (model, conn, edit) = choice;
    let (maximum, skill, files, history) = handlers;
    if cleaner_documents(attachments)?.is_none() {
        return Ok(PyString::new(py, "scan").into_any());
    }
    let repeat = body.getattr("regenerate")?.is_truthy()?;
    let (sql, args) = dialog_last_query(chat, repeat)?;
    let last = db.one(&sql, args)?;
    if repeat && last.is_none() {
        return Ok(PyString::new(py, "empty").into_any());
    }
    let limit = maximum.call1((conn,))?;
    let messages = if !last.is_none() && edit.is_none() {
        history
            .call_method1("compose", (chat, last.get_item("id")?, &model, &limit))?
            .cast_into::<PyList>()?
    } else {
        PyList::empty(py)
    };
    let text = skill.call1((uid, body, &edit))?.get_item(0)?;
    if !edit.is_none() {
        let kept = files.call1((
            body.getattr("edit")?,
            history.call_method1("_attachments", (chat,))?,
        ))?;
        let options = obj!(py,"replacement"=>(text,kept.add(attachments)?));
        return history.call_method(
            "compose",
            (chat, edit.get_item("id")?, model, limit),
            Some(&options),
        );
    }
    if !repeat {
        let content = history.call_method1("_content", (text, attachments))?;
        append_user(&messages, &content)?;
        history.call_method1("_cap_images", (&messages, limit))?;
    }
    Ok(messages.into_any())
}

#[pyfunction]
pub(super) fn turn_profile_settings<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    model: &Obj<'py>,
    handlers: Handlers<'py>,
) -> PyResult<Obj<'py>> {
    let py = uid.py();
    let (role, base, parameters, options) = handlers;
    // Прямое общее подключение не раскрывает браузеру профиль администратора.
    let none = py.None().into_bound(py);
    let profiled =
        if conn.getattr("proxied")?.is_truthy()? || !conn.getattr("shared")?.is_truthy()? {
            conn
        } else {
            &none
        };
    let system = base.call1((
        uid,
        profiled,
        role.call1((uid, row.get_item("role_id")?))?,
        row.get_item("project_id")?,
    ))?;
    let profile = if profiled.is_none() {
        PyDict::new(py)
    } else {
        parameters.call1((profiled, model))?.cast_into::<PyDict>()?
    };
    let (thinking, reasoning) = options.call1((conn, model, row))?.extract::<Pair<'py>>()?;
    let raw = if conn.getattr("cleaner")?.is_truthy()? {
        none
    } else {
        row.get_item("sampling")?
    };
    let (sampling, params) = turn_parameters(&profile, &raw, reasoning.cast::<PyDict>()?, true)?;
    Ok((system, thinking, sampling, params)
        .into_pyobject(py)?
        .into_any())
}

#[pyfunction]
pub(super) fn turn_source_tools<'py>(
    uid: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    enabled: bool,
    protected: &Obj<'py>,
    web: &Obj<'py>,
    sources: &Obj<'py>,
) -> PyResult<Pair<'py>> {
    let py = uid.py();
    let empty = || PyList::empty(py).into_any();
    if !enabled {
        return Ok((empty(), empty()));
    }
    let offered =
        || -> PyResult<bool> { Ok(row.get_item("web")?.is_truthy()? && !protected.is_truthy()?) };
    if conn.is_none() {
        let ids = sources.call1((uid, row, conn))?;
        let kinds = if offered()? {
            web.call((conn,), Some(&obj!(py,"mcp_model"=>true)))?
        } else {
            empty()
        };
        Ok((kinds, ids))
    } else {
        let kinds = if offered()? && !conn.getattr("cleaner")?.is_truthy()? {
            web.call1((conn,))?
        } else {
            empty()
        };
        Ok((kinds, sources.call1((uid, row, conn))?))
    }
}

#[pyfunction]
pub(crate) fn turn_budget_check<'py>(
    system: &str,
    messages: &List<'py>,
    conn: &Obj<'py>,
    limits: Budget,
    mcp: bool,
    summarize: &Obj<'py>,
) -> PyResult<(List<'py>, Option<i128>)> {
    let py = messages.py();
    let (limit, ratio, extra, reserve) = limits;
    let wrapped = system_messages(system, messages)?;
    let tokens = estimate_tokens(py, &wrapped, ratio)? as i128 + i128::from(extra);
    let mut over = None;
    if let Some(limit) = limit.filter(|size| tokens > i128::from(*size) - i128::from(reserve)) {
        let options = obj!(py,"mcp_model"=>mcp);
        if !summarize
            .call((conn, &wrapped, limit, ratio, extra), Some(&options))?
            .is_truthy()?
        {
            over = Some(tokens);
        }
    }
    Ok((wrapped, over))
}

#[pyfunction]
pub(super) fn turn_web_consent<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    row: &Obj<'py>,
    confirmed: bool,
    now: &Obj<'py>,
    tools: Pair<'py>,
    needs: &Obj<'py>,
) -> PyResult<bool> {
    let (kinds, ids) = tools;
    if !kinds.contains("search")? && !ids.is_truthy()? {
        return Ok(true);
    }
    if confirmed {
        db.run("UPDATE chats SET web_consent = ? WHERE id = ?", (now, chat))?;
        return Ok(true);
    }
    Ok(!needs
        .call1((chat, row.get_item("web_consent")?))?
        .is_truthy()?)
}

#[pyfunction]
pub(super) fn turn_tools_for_estimate<'py>(
    specs: List<'py>,
    conn: &Obj<'py>,
    row: &Obj<'py>,
    attachments: &Obj<'py>,
    source: Triple<'py>,
    limits: Estimate<'py>,
    handlers: Pair<'py>,
) -> PyResult<List<'py>> {
    let (uid, model, text) = source;
    let (blocked, now, interval, maximum) = limits;
    let (make, builtins) = handlers;
    let key = (conn.getattr("id")?, model);
    let stamp = now.call0()?;
    let last = blocked.call_method1("get", (key, f64::NEG_INFINITY))?;
    if stamp.sub(last)?.ge(interval)? {
        let protected = row.get_item("protected_used")?.is_truthy()?;
        let pending = !conn.getattr("cleaner")?.is_truthy()?
            && !conn.getattr("routed")?.is_truthy()?
            && !protected
            && pending_table(attachments, maximum)?;
        let params = obj!(specs.py(),"user_id"=>uid,"chat_id"=>row.get_item("id")?,"user_text"=>text,
             "conn"=>conn,"protected"=>protected,"estimating"=>true,"pending_table"=>pending);
        let task = make.call((), Some(&params))?;
        specs.call_method1("extend", (builtins.call1((task,))?,))?;
    }
    Ok(specs)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(turn_edit_target, m)?)?;
    m.add_function(wrap_pyfunction!(turn_validate_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(turn_cleaner_preview, m)?)?;
    m.add_function(wrap_pyfunction!(turn_profile_settings, m)?)?;
    m.add_function(wrap_pyfunction!(turn_source_tools, m)?)?;
    m.add_function(wrap_pyfunction!(turn_budget_check, m)?)?;
    m.add_function(wrap_pyfunction!(turn_web_consent, m)?)?;
    m.add_function(wrap_pyfunction!(turn_tools_for_estimate, m)?)?;
    Ok(())
}
