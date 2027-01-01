//! Connection setup, read-only factories and isolated snapshots. Keep the application's
//! sqlite3 module and its registered functions on every handle.
use crate::history_queries::history_cursor;
use crate::operator_store::operator_promote;
use crate::sqlite::{Db, Obj};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyString};

fn configure<'py>(sqlite: &Bound<'py, PyModule>, db: Obj<'py>, writer: bool) -> PyResult<Obj<'py>> {
    let py = db.py();
    let setup = || -> PyResult<()> {
        db.setattr("row_factory", sqlite.getattr("Row")?)?;
        let fold = py.get_type::<PyString>().getattr("casefold")?;
        db.call_method(
            "create_function",
            ("casefold", 1, fold),
            Some(&obj!(py,"deterministic"=>true)),
        )?;
        if writer {
            db.run("PRAGMA journal_mode=WAL", ())?;
            db.run("PRAGMA foreign_keys=ON", ())?;
        }
        Ok(())
    };
    if let Err(e) = setup() {
        db.call_method0("close")?;
        return Err(e);
    }
    Ok(db)
}

#[pyfunction]
fn database_connect<'py>(path: &Obj<'py>, cached: &Obj<'py>) -> PyResult<Obj<'py>> {
    let py = path.py();
    let sqlite = py.import("sqlite3")?;
    let kwargs = obj!(py,"check_same_thread"=>false,"isolation_level"=>py.None(),"cached_statements"=>cached);
    let db = sqlite.call_method("connect", (path,), Some(&kwargs))?;
    configure(&sqlite, db, true)
}

#[pyclass]
struct DatabaseReader {
    target: Py<PyAny>,
    memory: bool,
}

#[pymethods]
impl DatabaseReader {
    #[new]
    fn new(db: &Obj<'_>) -> PyResult<Self> {
        let location = db.one("PRAGMA database_list", ())?.get_item(2)?;
        if !location.is_truthy()? {
            return Ok(Self {
                target: db.clone().unbind(),
                memory: true,
            });
        }
        // pathlib encodes platform paths, including literal '?' and '#' in filenames.
        let path = db
            .py()
            .import("pathlib")?
            .getattr("Path")?
            .call1((location,))?;
        let uri = path.call_method0("as_uri")?.add("?mode=ro")?;
        Ok(Self {
            target: uri.unbind(),
            memory: false,
        })
    }

    fn __call__<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        let ctx = py.import("contextlib")?;
        let target = self.target.bind(py);
        if self.memory {
            return ctx.call_method1("nullcontext", (target,));
        }
        let sqlite = py.import("sqlite3")?;
        let db = sqlite.call_method("connect", (target,), Some(&obj!(py,"uri"=>true)))?;
        ctx.call_method1("closing", (configure(&sqlite, db, false)?,))
    }
}

#[pyfunction]
fn database_history<'py>(
    db: &Obj<'py>,
    projection: (&str, &str, &str),
    uid: i64,
    extra: &Obj<'py>,
    cursor: (Obj<'py>, Obj<'py>, Obj<'py>),
    limit: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let (before, before_id, after) = cursor;
    let (sql, args) = history_cursor(projection, uid, extra, &before, &before_id, &after, limit)?;
    db.run(&sql, args)
}

fn database_error(py: Python<'_>, message: &str) -> PyResult<()> {
    Err(PyErr::from_value(
        py.import("sqlite3")?
            .getattr("DatabaseError")?
            .call1((message,))?,
    ))
}

#[pyfunction]
pub(super) fn database_integrity(db: &Obj<'_>) -> PyResult<()> {
    let results = db.all("PRAGMA integrity_check", ())?;
    if results.len()? != 1 || !results.get_item(0)?.eq(("ok",))? {
        return database_error(db.py(), "backup integrity check failed");
    }
    Ok(())
}

#[pyfunction]
pub(super) fn database_snapshot(
    source: &Obj<'_>,
    destination: &Obj<'_>,
    schema: Option<i64>,
) -> PyResult<()> {
    source.call_method1("backup", (destination,))?;
    // The exported database is a single file, independent of the WAL and shared memory.
    destination.run("PRAGMA journal_mode=DELETE", ())?;
    if let Some(version) = schema {
        if destination
            .one("PRAGMA user_version", ())?
            .get_item(0)?
            .ne(version)?
        {
            return database_error(source.py(), "schema changed during backup");
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn operator_update_admin<'py>(
    db: &Obj<'py>,
    uid: i64,
    reset: &Obj<'py>,
) -> PyResult<bool> {
    db.run("BEGIN", ())?;
    let result = operator_promote(db, uid, reset).and_then(|promoted| {
        if promoted {
            db.run("COMMIT", ())?;
        }
        Ok(promoted)
    });
    if !matches!(result, Ok(true)) && db.getattr("in_transaction")?.is_truthy()? {
        db.run("ROLLBACK", ())?;
    }
    result
}

#[pyfunction]
pub(super) fn database_seal_copy(db: &Obj<'_>, report: &Obj<'_>) -> PyResult<()> {
    if report.get_item("problems")?.is_truthy()? {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "verification failed",
        ));
    }
    db.run("PRAGMA journal_mode=DELETE", ())?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(database_seal_copy, m)?)?;
    m.add_class::<DatabaseReader>()?;
    m.add_function(wrap_pyfunction!(database_connect, m)?)?;
    m.add_function(wrap_pyfunction!(database_history, m)?)?;
    m.add_function(wrap_pyfunction!(database_integrity, m)?)?;
    m.add_function(wrap_pyfunction!(database_snapshot, m)?)?;
    m.add_function(wrap_pyfunction!(operator_update_admin, m)?)?;
    Ok(())
}
