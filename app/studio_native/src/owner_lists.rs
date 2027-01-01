//! Apply viewer filters before returning history, model names, provider rows and notifications.
use crate::account_changes::account_history_counts;
use crate::activity_queries::takeout_media_query;
use crate::delivery_rules::ntfy_targets;
use crate::history_search::search_groups;
use crate::login_forms::oidc_token_write;
use crate::notification_plans::{job_notice, job_notice_query, ntfy_recipients};
use crate::record_access::connection_rows;
use crate::record_pages::{activity_typical, search_models};
use crate::record_visibility::{scan_origins, scope_scans};
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;

#[pyfunction]
pub(super) fn account_history_preview<'py>(
    db: &Obj<'py>,
    uid: i64,
    jobs: &Obj<'py>,
    selected: &Obj<'py>,
    summary: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let (sql, args) = account_history_counts(uid, jobs.len()?);
    let result = db
        .py()
        .get_type::<PyDict>()
        .call1((db.one(sql, args)?,))?
        .cast_into::<PyDict>()?;
    if !selected.is_none() {
        result.set_item("export", summary.call1((uid, selected))?)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn export_media_rows<'py>(
    db: &Obj<'py>,
    owner: &Obj<'py>,
    sections: Vec<String>,
    refs: &Dict<'py>,
    extras: &Dict<'py>,
    protected: &str,
) -> PyResult<List<'py>> {
    let Some((sql, count)) = takeout_media_query(sections, refs, extras, protected)? else {
        return Ok(PyList::empty(db.py()));
    };
    let args = PyTuple::new(db.py(), std::iter::repeat_n(owner, count))?;
    Ok(db.all(&sql, args)?.cast_into::<PyList>()?)
}

#[pyfunction]
pub(super) fn card_samples<'py>(
    db: &Obj<'py>,
    table: &str,
    column: Option<&str>,
    model: &Obj<'py>,
    recent: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (sql, args) = activity_typical(table, column, model, recent)?;
    db.all(&sql, args)
}

#[pyfunction]
pub(super) fn scan_source_sections<'py>(
    db: &Obj<'py>,
    uid: i64,
    id: &Obj<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let (sql, args) = scope_scans(uid, id, db.py().None().bind(db.py()))?;
    scan_origins(&db.run(&sql, args)?)
}

#[pyfunction]
pub(super) fn search_model_list<'py>(
    db: &Obj<'py>,
    owner: &Obj<'py>,
    trashed: &str,
    unchosen: &str,
    titles: &Obj<'py>,
    hidden: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let (sql, args) = search_models(owner, trashed, unchosen)?;
    let allowed = PyList::empty(db.py());
    for row in db.run(&sql, args)?.try_iter()? {
        let row = row?;
        let section = row.get_item("section")?;
        if titles.contains(&section)? && !hidden.contains(section)? {
            allowed.append(row)?;
        }
    }
    search_groups(&allowed, "model")
}

#[pyfunction]
pub(super) fn completed_job_notice<'py>(
    db: &Obj<'py>,
    table: &str,
    item: &Obj<'py>,
    now: f64,
    status: (Obj<'py>, bool),
    notices: &Dict<'py>,
    unread: &Obj<'py>,
) -> PyResult<Option<Tuple<'py>>> {
    let (sql, args) = job_notice_query(table, item, now, notices)?;
    job_notice(
        &db.one(&sql, args)?,
        table,
        item,
        &status.0,
        status.1,
        notices,
        unread,
    )
}

#[pyfunction]
pub(super) fn ntfy_devices<'py>(
    db: &Obj<'py>,
    uid: i64,
    now: f64,
    test: bool,
    digest: &Obj<'py>,
    skip: &Obj<'py>,
) -> PyResult<Option<List<'py>>> {
    let (sql, args) = ntfy_recipients(uid, now, test, digest)?;
    let rows = db.all(&sql, args)?.cast_into::<PyList>()?;
    if test && rows.is_empty() {
        return Ok(None);
    }
    Ok(Some(ntfy_targets(&rows, skip)?))
}

#[pyfunction]
pub(super) fn provider_list<'py>(
    db: &Obj<'py>,
    cols: &str,
    uid: &Obj<'py>,
    gate: (String, Tuple<'py>),
    convert: &Obj<'py>,
) -> PyResult<List<'py>> {
    let (sql, args) = connection_rows(
        cols,
        uid,
        false,
        db.py().None().bind(db.py()),
        false,
        &gate.0,
        &gate.1,
    )?;
    let result = PyList::empty(db.py());
    for row in db.run(&sql, args)?.try_iter()? {
        result.append(convert.call1((row?, uid))?)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn provider_get<'py>(
    db: &Obj<'py>,
    cols: &str,
    uid: &Obj<'py>,
    id: &Obj<'py>,
    own: bool,
    gate: (String, Tuple<'py>),
    convert: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (sql, args) = connection_rows(cols, uid, true, id, own, &gate.0, &gate.1)?;
    let row = db.one(&sql, args)?;
    if row.is_none() {
        Ok(row)
    } else {
        convert.call1((row, uid))
    }
}

#[pyfunction]
pub(super) fn cleaner_renew_workspace<'py>(
    db: &Obj<'py>,
    token: &Obj<'py>,
    session: &Obj<'py>,
    binding: &str,
    source: &Obj<'py>,
    now: f64,
    lifetime: f64,
) -> PyResult<()> {
    let client = format!("workspace:{binding}").into_pyobject(db.py())?;
    let (sql, args) =
        oidc_token_write(token, session, client.as_any(), source, now, lifetime, true)?;
    db.run(&sql, args)?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(account_history_preview, m)?)?;
    m.add_function(wrap_pyfunction!(export_media_rows, m)?)?;
    m.add_function(wrap_pyfunction!(card_samples, m)?)?;
    m.add_function(wrap_pyfunction!(scan_source_sections, m)?)?;
    m.add_function(wrap_pyfunction!(search_model_list, m)?)?;
    m.add_function(wrap_pyfunction!(completed_job_notice, m)?)?;
    m.add_function(wrap_pyfunction!(ntfy_devices, m)?)?;
    m.add_function(wrap_pyfunction!(provider_list, m)?)?;
    m.add_function(wrap_pyfunction!(provider_get, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_renew_workspace, m)?)?;
    Ok(())
}
