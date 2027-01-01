//! Повторная проверка прав и состава группы после подтверждения удаления.
use crate::{
    agent_json::{json_decode, json_encode},
    history_sources::{recycle_daily_usage, recycle_dialog_project, recycle_record_purge},
    recycle_batch::recycle_reinstate,
    recycle_store::recycle_listing,
    service_records::service_setting,
    sqlite::Obj as V,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};
type D<'py> = Bound<'py, PyDict>;
type Four<'py> = (V<'py>, V<'py>, V<'py>, V<'py>);

#[pyfunction]
pub(super) fn recycle_kind<'py>(
    kinds: &D<'py>,
    name: &str,
    error: &V<'py>,
    gone: &V<'py>,
) -> PyResult<V<'py>> {
    match kinds.get_item(name)? {
        Some(found) => Ok(found),
        None => Err(PyErr::from_value(error.call1((404, gone))?)),
    }
}

#[pyfunction]
pub(super) fn recycle_page<'py>(
    db: &V<'py>,
    uid: i64,
    hidden: &V<'py>,
    kinds: &D<'py>,
    head: usize,
    details: bool,
    lifetime: usize,
) -> PyResult<V<'py>> {
    let py = db.py();
    let items = PyList::new(py, recycle_listing(db, uid, hidden, kinds, head)?)?;
    if details {
        Ok(obj!(py,"items"=>items,"days"=>lifetime/86400).into_any())
    } else {
        Ok(items.into_any())
    }
}

#[pyfunction]
pub(super) fn recycle_restore_item<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    name: &str,
    kind: &V<'py>,
    ident: &V<'py>,
    actions: Four<'py>,
    errors: (V<'py>, V<'py>),
) -> PyResult<usize> {
    let (check, members, access, reindex) = actions;
    check.call1((uid,))?;
    let ids = members.call1((kind, uid, ident, kind.getattr("live")?))?;
    if !ids.is_truthy()? {
        return Err(PyErr::from_value(errors.0.call1((404, errors.1))?));
    }
    if name == "chats" {
        let project = recycle_dialog_project(db, ident, uid)?;
        if project.is_truthy()? {
            access.call((uid, project), Some(&obj!(db.py(),"write"=>true)))?;
        }
    }
    recycle_reinstate(db, kind, uid.extract()?, &ids, &reindex)?;
    ids.len()
}

#[pyfunction]
pub(super) fn recycle_confirmed_group<'py>(
    kind: &V<'py>,
    uid: i64,
    ident: &V<'py>,
    members: &V<'py>,
    error: &V<'py>,
    gone: &V<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let py = kind.py();
    let confirmed = PySet::empty(py)?;
    for item in members.call1((kind, uid, ident))?.try_iter()? {
        confirmed.add(item?)?;
    }
    if confirmed.is_empty() {
        return Err(PyErr::from_value(error.call1((404, gone))?));
    }
    Ok(confirmed)
}

#[pyfunction]
pub(super) fn recycle_after_confirmation<'py>(
    kind: &V<'py>,
    uid: i64,
    ident: &V<'py>,
    confirmed: &Bound<'py, PySet>,
    check: &V<'py>,
    members: &V<'py>,
) -> PyResult<Bound<'py, PyList>> {
    check.call1((uid,))?;
    let ids = PyList::empty(kind.py());
    for item in members.call1((kind, uid, ident))?.try_iter()? {
        let item = item?;
        if confirmed.contains(&item)? {
            ids.append(item)?;
        }
    }
    Ok(ids)
}

#[pyfunction]
pub(super) fn recycle_outcome<'py>(
    done: &Bound<'py, PySet>,
    left: &Bound<'py, PySet>,
) -> PyResult<D<'py>> {
    let purged = done.call_method1("difference", (left,))?.len()?;
    let result = obj!(done.py(),"purged"=>purged);
    if !left.is_empty() {
        result.set_item("left", left.len())?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn cleanup_report<'py>(db: &V<'py>, key: &V<'py>) -> PyResult<Option<V<'py>>> {
    let row = service_setting(db, key)?;
    if row.is_truthy()? {
        Ok(Some(json_decode(&row.get_item("value")?)?))
    } else {
        Ok(None)
    }
}

#[pyfunction]
pub(super) fn cleanup_due(last: &V<'_>, now: &V<'_>, period: f64) -> PyResult<bool> {
    Ok(last.is_none()
        || now.call0()?.extract::<f64>()? - last.get_item("at")?.extract::<f64>()? >= period)
}

#[pyfunction]
pub(super) fn recycle_complete<'py>(
    db: &V<'py>,
    edge: &V<'py>,
    done: usize,
    expire: &V<'py>,
    now: &V<'py>,
    key: &V<'py>,
) -> PyResult<usize> {
    let total = done + expire.call1((edge,))?.extract::<usize>()?;
    recycle_daily_usage(db, &now.call0()?.sub(4 * 86400)?)?;
    let report = obj!(db.py(),"at"=>now.call0()?,"purged"=>total);
    let value = json_encode(&report, true, true, false, None, None)?;
    recycle_record_purge(db, key, &value)?;
    Ok(total)
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(recycle_kind, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_page, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_restore_item, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_confirmed_group, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_after_confirmation, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_outcome, m)?)?;
    m.add_function(wrap_pyfunction!(cleanup_report, m)?)?;
    m.add_function(wrap_pyfunction!(cleanup_due, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_complete, m)?)?;
    Ok(())
}
