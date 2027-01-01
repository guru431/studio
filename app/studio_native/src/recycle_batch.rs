//! Take a snapshot of candidates, then recheck each row after the previous asynchronous
//! purge. No cursor or transaction is held across an await.
use crate::async_task::{Task, Value};
use crate::recycle_actions::recycle_outcome;
use crate::recycle_queries::{recycle_candidates, recycle_expired, recycle_restore};
use crate::sqlite::{Db, Obj};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet};

#[pyfunction]
pub(super) fn recycle_reactivate(db: &Obj<'_>, key: &str, ids: &Obj<'_>) -> PyResult<usize> {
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

#[pyfunction]
pub(super) fn recycle_delete_group(
    db: &Obj<'_>,
    kind: Value,
    name: String,
    uid: i64,
    ids: Py<PyList>,
) -> PyResult<Task> {
    let mut batch = RecycleBatch::new(db, kind.bind(db.py()), name, Some(uid), Some(ids), None)?;
    Ok(Task::new(move |io| async move {
        while let Some(id) = Python::attach(|py| {
            batch
                .__next__(py)
                .map(|row| row.map(|(_, id, _)| id.unbind()))
        })? {
            io.wait(|py| kind.bind(py).call_method1("purge", (uid, id)))
                .await?;
        }
        Ok(Python::attach(|py| py.None()))
    }))
}

enum Cleanup {
    User {
        uid: i64,
        check: Value,
        http_error: Value,
    },
    Expired {
        edge: f64,
        translate: Value,
        log: Value,
    },
}

fn cleanup(db: Value, kinds: &Bound<'_, PyDict>, mode: Cleanup) -> PyResult<Task> {
    let py = kinds.py();
    let kinds = kinds
        .iter()
        .map(|(name, kind)| Ok((name.extract::<String>()?, kind.unbind())))
        .collect::<PyResult<Vec<_>>>()?;
    let done = PySet::empty(py)?.unbind();
    let left = PySet::empty(py)?.unbind();
    Ok(Task::new(move |io| async move {
        let (uid, edge) = match &mode {
            Cleanup::User { uid, .. } => (Some(*uid), None),
            Cleanup::Expired { edge, .. } => (None, Some(*edge)),
        };
        let mut count = 0usize;
        for (name, kind) in kinds {
            let mut batch = Python::attach(|py| {
                RecycleBatch::new(db.bind(py), kind.bind(py), name.clone(), uid, None, edge)
            })?;
            while let Some((owner, id, key)) = Python::attach(|py| {
                batch.__next__(py).map(|row| {
                    row.map(|(owner, id, key)| (owner, id.unbind(), key.map(Bound::unbind)))
                })
            })? {
                let result = io
                    .wait(|py| {
                        match &mode {
                            Cleanup::User { check, .. } => {
                                check.call1(py, (owner,))?;
                            }
                            Cleanup::Expired {
                                edge, translate, ..
                            } if name == "translations" => {
                                return translate.bind(py).call_method(
                                    "purge",
                                    (owner, &id),
                                    Some(&obj!(py,"expires_before"=>edge)),
                                );
                            }
                            _ => {}
                        }
                        kind.bind(py).call_method1("purge", (owner, &id))
                    })
                    .await;
                Python::attach(|py| match (&mode, result) {
                    (Cleanup::User { .. }, Ok(_)) => done.bind(py).add(&key),
                    (Cleanup::User { http_error, .. }, Err(err))
                        if err.is_instance(py, http_error.bind(py)) =>
                    {
                        left.bind(py).add(&key)
                    }
                    (Cleanup::Expired { .. }, Ok(_)) => {
                        count += 1;
                        Ok(())
                    }
                    (Cleanup::Expired { log, .. }, Err(err))
                        if err.is_instance_of::<PyException>(py) =>
                    {
                        log.call_method1(
                            py,
                            "warning",
                            (
                                "корзина: %s %s — не удалено (%s)",
                                &name,
                                id.extract::<String>(py)?
                                    .chars()
                                    .take(8)
                                    .collect::<String>(),
                                err.get_type(py).name()?,
                            ),
                        )?;
                        Ok(())
                    }
                    (_, Err(err)) => Err(err),
                })?;
            }
        }
        Python::attach(|py| match mode {
            Cleanup::User { .. } => Ok(recycle_outcome(done.bind(py), left.bind(py))?
                .into_any()
                .unbind()),
            Cleanup::Expired { .. } => count.into_py_any(py),
        })
    }))
}

#[pyfunction]
pub(super) fn recycle_empty(
    db: Value,
    kinds: &Bound<'_, PyDict>,
    uid: i64,
    check: Value,
    http_error: Value,
) -> PyResult<Task> {
    cleanup(
        db,
        kinds,
        Cleanup::User {
            uid,
            check,
            http_error,
        },
    )
}

#[pyfunction]
pub(super) fn recycle_expire(
    db: Value,
    kinds: &Bound<'_, PyDict>,
    edge: f64,
    translate: Value,
    log: Value,
) -> PyResult<Task> {
    cleanup(
        db,
        kinds,
        Cleanup::Expired {
            edge,
            translate,
            log,
        },
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(recycle_delete_group, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_empty, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_expire, m)?)?;
    m.add_class::<RecycleBatch>()?;
    m.add_function(wrap_pyfunction!(recycle_reactivate, m)?)?;
    m.add_function(wrap_pyfunction!(recycle_reinstate, m)?)?;
    Ok(())
}
