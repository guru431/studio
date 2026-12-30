//! Use the server's sqlite3 connection, including its row factory and active transaction.
//! No second handle, implicit commit or lock across an await.
use pyo3::IntoPyObjectExt;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyString, PyTuple};

pub(super) type Obj<'py> = Bound<'py, PyAny>;

pub(super) trait Db<'py> {
    fn run(&self, sql: &str, args: impl IntoPyObject<'py>) -> PyResult<Obj<'py>>;

    fn one(&self, sql: &str, args: impl IntoPyObject<'py>) -> PyResult<Obj<'py>> {
        self.run(sql, args)?.call_method0("fetchone")
    }

    fn all(&self, sql: &str, args: impl IntoPyObject<'py>) -> PyResult<Obj<'py>> {
        self.run(sql, args)?.call_method0("fetchall")
    }

    fn batch(&self, sql: &str, args: impl IntoPyObject<'py>) -> PyResult<()>;
}

impl<'py> Db<'py> for Obj<'py> {
    fn run(&self, sql: &str, args: impl IntoPyObject<'py>) -> PyResult<Obj<'py>> {
        let params = args.into_bound_py_any(self.py())?;
        if params.is_none() {
            self.call_method1("execute", (sql,))
        } else {
            self.call_method1("execute", (sql, params))
        }
    }

    fn batch(&self, sql: &str, args: impl IntoPyObject<'py>) -> PyResult<()> {
        self.call_method1("executemany", (sql, args))?;
        Ok(())
    }
}

pub(super) fn apply(db: &Obj<'_>, queries: Bound<'_, PyList>) -> PyResult<()> {
    for query in queries {
        db.call_method1("execute", query.cast::<PyTuple>()?)?;
    }
    Ok(())
}

#[pyclass]
struct WriteTransaction {
    db: Py<PyAny>,
    immediate: bool,
    nested: bool,
    owner: Option<bool>,
}

#[pymethods]
impl WriteTransaction {
    #[new]
    #[pyo3(signature=(db, immediate, *, nested=true))]
    fn new(db: Py<PyAny>, immediate: bool, nested: bool) -> Self {
        Self {
            db,
            immediate,
            nested,
            owner: None,
        }
    }

    fn __enter__(&mut self, py: Python<'_>) -> PyResult<()> {
        let db = self.db.bind(py);
        if self.owner.is_some() {
            return Err(pyo3::exceptions::PyRuntimeError::new_err(
                "active transaction context",
            ));
        }
        let owner = !self.nested || !db.getattr("in_transaction")?.is_truthy()?;
        if owner {
            db.run(
                if self.immediate {
                    "BEGIN IMMEDIATE"
                } else {
                    "BEGIN"
                },
                (),
            )?;
        }
        self.owner = Some(owner);
        Ok(())
    }

    fn __exit__(
        &mut self,
        py: Python<'_>,
        exc: &Obj<'_>,
        _value: &Obj<'_>,
        _tb: &Obj<'_>,
    ) -> PyResult<()> {
        if self.owner.take() != Some(true) {
            return Ok(());
        }
        let db = self.db.bind(py);
        finish(db, exc.is_none())
    }
}

fn finish(db: &Obj<'_>, commit: bool) -> PyResult<()> {
    let result = if commit {
        db.run("COMMIT", ()).map(|_| ())
    } else {
        Ok(())
    };
    if (!commit || result.is_err()) && db.getattr("in_transaction")?.is_truthy()? {
        db.run("ROLLBACK", ())?;
    }
    result
}

/// Like WriteTransaction(nested=False), including rollback on a deferred constraint error.
pub(super) fn write<T>(
    db: &Obj<'_>,
    immediate: bool,
    action: impl FnOnce() -> PyResult<T>,
) -> PyResult<T> {
    db.run(
        if immediate {
            "BEGIN IMMEDIATE"
        } else {
            "BEGIN"
        },
        (),
    )?;
    let result = action();
    finish(db, result.is_ok())?;
    result
}

/// Section edits can also be part of the surrounding connection update.
pub(super) fn write_nested<T>(db: &Obj<'_>, action: impl FnOnce() -> PyResult<T>) -> PyResult<T> {
    write_in(db, false, action)
}

pub(super) fn write_in<T>(
    db: &Obj<'_>,
    immediate: bool,
    action: impl FnOnce() -> PyResult<T>,
) -> PyResult<T> {
    if db.getattr("in_transaction")?.is_truthy()? {
        action()
    } else {
        write(db, immediate, action)
    }
}

#[pyfunction]
fn migrate_database(db: &Obj<'_>, version: i64, schema: &Obj<'_>, steps: &Obj<'_>) -> PyResult<()> {
    let current = db
        .one("PRAGMA user_version", ())?
        .get_item(0)?
        .extract::<i64>()?;
    if current >= version {
        return Ok(());
    }
    let mut script = String::from("BEGIN;\n");
    if current == 0 {
        script.push_str(&schema.cast::<PyString>()?.to_cow()?);
        script.push('\n');
    } else {
        for v in current + 1..=version {
            script.push_str(&steps.get_item(v)?.cast::<PyString>()?.to_cow()?);
            script.push('\n');
        }
    }
    script.push_str(&format!("PRAGMA user_version = {version};\nCOMMIT;"));
    if let Err(err) = db.call_method1("executescript", (script,)) {
        if db.getattr("in_transaction")?.is_truthy()? {
            db.call_method0("rollback")?;
        }
        return Err(err);
    }
    Ok(())
}

#[pyfunction]
fn next_account_id<'py>(db: &Obj<'py>, sequence: &str) -> PyResult<Obj<'py>> {
    db.one(
        "SELECT max(coalesce((SELECT max(id) FROM users), 0), \
            coalesce((SELECT CAST(value AS INTEGER) FROM settings WHERE key = ?), 0), \
            coalesce((SELECT max(user_id) FROM purge), 0), \
            coalesce((SELECT max(user_id) FROM cleaner_deletions), 0)) + 1",
        (sequence,),
    )?
    .get_item(0)
}

#[pyfunction]
pub(super) fn retire_account_id(db: &Obj<'_>, sequence: &str, uid: i64) -> PyResult<()> {
    db.run(
        "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) \
            DO UPDATE SET value = max(CAST(value AS INTEGER), CAST(excluded.value AS INTEGER))",
        (sequence, uid.to_string()),
    )?;
    Ok(())
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<WriteTransaction>()?;
    m.add_function(wrap_pyfunction!(migrate_database, m)?)?;
    m.add_function(wrap_pyfunction!(next_account_id, m)?)?;
    m.add_function(wrap_pyfunction!(retire_account_id, m)?)?;
    Ok(())
}
