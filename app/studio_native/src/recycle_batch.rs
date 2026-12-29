//! Take a snapshot of candidates, then recheck each row after the previous asynchronous
//! purge. No cursor or transaction is held across an await.
use crate::recycle_queries::{recycle_candidates, recycle_expired, recycle_restore};
use crate::sqlite::{Db, Obj};
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::PyList;

#[pyfunction]
fn recycle_reactivate(db: &Obj<'_>, key: &str, ids: &Obj<'_>) -> PyResult<usize> {
    let rows = db.run(
        "UPDATE mcp_servers SET enabled = 1 WHERE protected = 1 AND enabled = 0 \
        AND id IN (SELECT value FROM json_each(?))",
        (ids,),
    )?;
    db.run("DELETE FROM settings WHERE key = ?", (key,))?;
    rows.getattr("rowcount")?.extract()
}

#[pyfunction]
pub(super) fn recycle_reinstate<'py>(
    db: &Obj<'py>,
    kind: &Obj<'py>,
    uid: i64,
    ids: &Obj<'py>,
    index: &Obj<'py>,
) -> PyResult<()> {
    let restoring = kind.getattr("restoring")?;
    if !restoring.is_none() {
        restoring.call1((uid, ids))?;
    }
    let (sql, args) = recycle_restore(kind, uid, ids)?;
    db.run(&sql, args)?;
    let source = kind.getattr("search")?;
    if !source.is_none() {
        for id in ids.try_iter()? {
            index.call1((&source, id?))?;
        }
    }
    Ok(())
}

#[pyclass]
struct RecycleBatch {
    db: Py<PyAny>,
    rows: Py<PyList>,
    offset: usize,
    name: String,
    group: String,
    uid: Option<i64>,
    edge: Option<f64>,
    only: bool,
    recheck: String,
}

type Entry<'py> = (i64, Obj<'py>, Option<Obj<'py>>);

#[pymethods]
impl RecycleBatch {
    #[new]
    #[pyo3(signature=(db,kind,name,uid,*,only=None,edge=None))]
    fn new(
        db: &Obj<'_>,
        kind: &Obj<'_>,
        name: String,
        uid: Option<i64>,
        only: Option<Py<PyList>>,
        edge: Option<f64>,
    ) -> PyResult<Self> {
        let table = kind.getattr("table")?.extract::<String>()?;
        let specific = only.is_some();
        let (rows, recheck) = if let Some(edge) = edge {
            let ((sql, args), guard) = recycle_expired(kind, edge)?;
            (db.all(&sql, args)?.cast_into::<PyList>()?.unbind(), guard)
        } else {
            let owner =
                uid.ok_or_else(|| pyo3::exceptions::PyValueError::new_err("missing owner"))?;
            let rows = if let Some(ids) = only {
                ids
            } else {
                let (sql, args) = recycle_candidates(kind, owner)?;
                db.all(&sql, args)?.cast_into::<PyList>()?.unbind()
            };
            (
                rows,
                format!(
                    "SELECT 1 FROM {table} WHERE id = ? AND user_id = ? AND deleted IS NOT NULL"
                ),
            )
        };
        Ok(Self {
            db: db.clone().unbind(),
            rows,
            offset: 0,
            name,
            group: kind.getattr("group")?.extract()?,
            uid,
            edge,
            only: specific,
            recheck,
        })
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<Entry<'py>>> {
        let rows = self.rows.bind(py);
        let db = self.db.bind(py);
        while self.offset < rows.len() {
            let row = rows.get_item(self.offset)?;
            self.offset += 1;
            let id = if self.only {
                row.clone()
            } else {
                row.get_item("id")?
            };
            if let Some(edge) = self.edge {
                if !db.one(&self.recheck, (&id, edge))?.is_none() {
                    return Ok(Some((row.get_item("user_id")?.extract()?, id, None)));
                }
                continue;
            }
            if db.one(&self.recheck, (&id, self.uid))?.is_none() {
                continue;
            }
            let key = if self.only {
                None
            } else if self.group.is_empty() {
                Some((&self.name, &id).into_bound_py_any(py)?)
            } else {
                let group = row.get_item(&self.group)?;
                let owner = if group.is_truthy()? { &group } else { &id };
                Some((&self.name, owner, row.get_item("deleted")?).into_bound_py_any(py)?)
            };
            if let Some(uid) = self.uid {
                return Ok(Some((uid, id, key)));
            }
        }
        Ok(None)
    }
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<RecycleBatch>()?;
    m.add_function(wrap_pyfunction!(recycle_reactivate, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_reinstate, m)?)?;
    Ok(())
}
