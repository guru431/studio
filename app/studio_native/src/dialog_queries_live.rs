//! Выборка диалогов, подготовка истории, оценка контекста и запись идущего ответа.
use crate::dialog_library::personal_project_query;
use crate::dialog_mutations::{dialog_history_query, dialog_patch_query, draft_query};
use crate::dialog_output::attachment_groups;
use crate::dialog_queries::{dialog_attachments_query, dialog_list_query, dialog_scans_query};
use crate::dialog_rows::{dialog_list, pending_scans};
use crate::dialog_state::dialog_summary_prefix;
use crate::pause_store::pending_reminders;
use crate::share_activity::pending_queries;
use crate::sqlite::{Db, Obj};
use crate::turn::spec_tokens;
use crate::turn_controls::turn_checkpoint;
use crate::turn_history::Checks;
use crate::turn_history::TurnHistory;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type Four<'py> = (Obj<'py>, Obj<'py>, Obj<'py>, Obj<'py>);

#[pyfunction]
pub(super) fn dialog_message_files<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    page: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let Some((sql, args)) = dialog_attachments_query(chat, page)? else {
        return Ok(PyDict::new(db.py()));
    };
    attachment_groups(&db.run(&sql, args)?)
}

#[pyfunction]
pub(super) fn dialog_messages_in_order<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    variants: bool,
) -> PyResult<List<'py>> {
    let (sql, args) = dialog_history_query(chat, variants)?;
    Ok(db.all(&sql, args)?.cast_into::<PyList>()?)
}

#[pyfunction]
pub(super) fn dialog_turn_snapshot<'py>(
    db: &Obj<'py>,
    chat: &Obj<'py>,
    upto: &Obj<'py>,
    model: Option<&str>,
    checks: Checks,
    template: &Obj<'py>,
    formatters: (Py<PyAny>, Py<PyAny>),
) -> PyResult<TurnHistory> {
    let atts = dialog_message_files(db, chat, &db.py().None().into_bound(db.py()))?;
    let rows = dialog_messages_in_order(db, chat, false)?;
    let head = match dialog_summary_prefix(db, chat, &rows, upto, template)? {
        Some((text, _, index, _)) => Some((text.extract::<String>()?, index)),
        None => None,
    };
    TurnHistory::new(rows, atts, upto.extract()?, model, checks, head, formatters)
}

#[pyfunction]
pub(super) fn dialog_pending_scans<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    uploads: &Obj<'py>,
    target: &Obj<'py>,
    removed: &Obj<'py>,
    pending: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (sql, args) = dialog_scans_query(chat, target)?;
    let ids = pending_scans(uploads, &db.run(&sql, args)?, removed)?;
    pending.call1((uid, ids))
}

#[pyfunction]
pub(super) fn dialog_visible_list<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    projects: &Obj<'py>,
    now: f64,
    ttl: f64,
    alive: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    projects.call_method1("expire", (now,))?;
    let (sql, args) = dialog_list_query(projects, uid, now, ttl)?;
    dialog_list(
        &db.run(&sql, args)?,
        uid,
        &projects.getattr("inbox")?,
        alive,
    )
}

#[pyfunction]
pub(super) fn dialog_apply_patch<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    chat: &Obj<'py>,
    changes: &Dict<'py>,
    load: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if !changes.is_empty() {
        let (sql, args) = dialog_patch_query(chat, changes)?;
        db.run(&sql, args)?;
    }
    load.call1((uid, chat))
}

#[pyfunction]
pub(super) fn dialog_personal_project<'py>(db: &Obj<'py>, task: &Obj<'py>) -> PyResult<Obj<'py>> {
    let (sql, args) = personal_project_query(task.getattr("user_id")?, task.getattr("chat_id")?);
    let row = db.one(sql, args)?;
    if row.is_none() {
        return Err(PyValueError::new_err(()));
    }
    row.get_item(0)
}

#[pyfunction]
pub(super) fn dialog_expire_pending<'py>(
    db: &Obj<'py>,
    now: f64,
    ttl: f64,
    expire: &Obj<'py>,
) -> PyResult<()> {
    // The caller owns the transaction that resolves cards and updates tool steps.
    let ((sql, args), _) = pending_queries(now, ttl);
    for row in db.all(sql, args)?.try_iter()? {
        expire.call1((row?,))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_dispatch_reminders<'py>(
    db: &Obj<'py>,
    sent: &Dict<'py>,
    timing: (f64, f64, usize),
    ttl: f64,
    push: &Obj<'py>,
) -> PyResult<()> {
    let (_, (sql, args)) = pending_queries(timing.0, ttl);
    pending_reminders(sent, &db.all(sql, args)?, timing, push)
}

#[pyfunction]
pub(super) fn dialog_checkpoint<'py>(
    db: &Obj<'py>,
    task: &Obj<'py>,
    now: f64,
    every: f64,
) -> PyResult<()> {
    if let Some(write) = turn_checkpoint(task, now, every)? {
        db.call_method1("execute", write.cast::<PyTuple>()?)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn dialog_estimate_uploads<'py>(
    db: &Obj<'py>,
    uid: &Obj<'py>,
    ids: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let Some((sql, args)) = draft_query(uid, ids, true)? else {
        return Ok(PyList::empty(db.py()).into_any());
    };
    db.all(&sql, args)
}

#[pyfunction]
pub(super) fn dialog_estimate_context<'py>(
    snapshot: Four<'py>,
    target: Pair<'py>,
    window: (Obj<'py>, f64, Obj<'py>),
    settings: Pair<'py>,
    modules: Four<'py>,
    handlers: Triple<'py>,
) -> PyResult<Dict<'py>> {
    let (uid, row, body, atts) = snapshot;
    let (conn, model) = target;
    let (limit, rate, specs) = window;
    let (default_images, guess) = settings;
    let (chat, context, knowledge, skills) = modules;
    let (base, role, images) = handlers;
    let spec = spec_tokens(&specs, rate)?;
    let cap = if conn.is_none() {
        default_images
    } else {
        images.call1((&conn, &model))?
    };
    let profiled = if conn.is_none()
        || conn.getattr("proxied")?.is_truthy()?
        || !conn.getattr("shared")?.is_truthy()?
    {
        conn.clone()
    } else {
        uid.py().None().into_bound(uid.py())
    };
    let system = base.call1((
        &uid,
        profiled,
        role.call1((&uid, row.get_item("role_id")?))?,
        row.get_item("project_id")?,
    ))?;
    let enabled = conn.is_none() || !conn.getattr("cleaner")?.is_truthy()?;
    let id = row.get_item("id")?;
    let block = if enabled
        && knowledge
            .call_method1("chat_kbs", (&uid, &id))?
            .is_truthy()?
    {
        guess.clone()
    } else {
        PyString::new(uid.py(), "").into_any()
    };
    let text = skills.call_method1(
        "preview",
        (&uid, body.getattr("text")?, body.getattr("skill_id")?),
    )?;
    let history = chat.call_method1("_turn_history", (id, "", model, cap))?;
    let limits = context.call_method1("_excerpt_limits", (&limit, rate, spec))?;
    let tokens = history.call_method1(
        "estimate",
        (system, limits, (block, guess), (text, atts), enabled),
    )?;
    Ok(obj!(uid.py(),"tokens"=>tokens,"limit"=>limit))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(dialog_message_files, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_messages_in_order, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_turn_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_pending_scans, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_visible_list, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_apply_patch, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_personal_project, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_expire_pending, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_dispatch_reminders, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_checkpoint, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_estimate_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(dialog_estimate_context, m)?)?;
    Ok(())
}
