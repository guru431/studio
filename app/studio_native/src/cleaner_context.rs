//! Запись и удаление контекстов Cleaner. Открытые ключи остаются только в памяти прохода.
use crate::agent_json::default_json;
use crate::async_task::Task;
use crate::cleaner_tickets::{cleaner_cleanup_request, cleaner_cleanup_status};
use crate::digests::sha256_hex;
use crate::sqlite::Db;
use pyo3::exceptions::PyKeyError;
use pyo3::prelude::*;
use pyo3::types::PyString;
use pyo3::types::{PyDict, PyList, PySet};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(crate) fn cleaner_context_writes<'py>(
    key: (Value<'py>, Value<'py>, Value<'py>),
    identifier: &Value<'py>,
    owner: &Value<'py>,
    remote: &Value<'py>,
    encrypted: (Value<'py>, Value<'py>),
    now: &Value<'py>,
    flags: (bool, bool),
) -> PyResult<List<'py>> {
    let (resource, item, connection) = key;
    let (address, token) = encrypted;
    let (route, changed) = flags;
    let writes = PyList::empty(owner.py());
    if changed {
        writes.append(("INSERT INTO cleaner_deletions(id, user_id, remote_id, base_url, token_enc, queued, route) \
            VALUES (?, ?, ?, ?, ?, ?, ?)",(identifier,owner,remote,address,token,now,u8::from(route))))?;
    } else {
        writes.append(("INSERT INTO cleaner_contexts(id, user_id, resource, item_id, connection_id, remote_id, \
            base_url, token_enc, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (identifier,owner,resource,item,connection,remote,address,token,now)))?;
        if route {
            writes.append((
                "INSERT INTO cleaner_route_contexts(id) VALUES (?)",
                (identifier,),
            ))?;
        }
    }
    Ok(writes)
}

#[pyfunction]
pub(crate) fn cleaner_manual_rollback<'py>(
    identifier: &Value<'py>,
    uid: &Value<'py>,
    address: &Value<'py>,
    encrypted: &Value<'py>,
    created: &Value<'py>,
) -> PyResult<List<'py>> {
    let writes = PyList::empty(uid.py());
    writes.append(("DELETE FROM cleaner_contexts WHERE id = ?", (identifier,)))?;
    writes.append(("INSERT OR IGNORE INTO cleaner_deletions(id, user_id, remote_id, base_url, token_enc, queued) \
                    VALUES (?, ?, ?, ?, ?, ?)",(identifier,uid,identifier,address,encrypted,created)))?;
    Ok(writes)
}

#[pyfunction]
pub(crate) fn cleaner_parent<'py>(
    resource: &str,
    item: &Value<'py>,
    uid: &Value<'py>,
    route: bool,
) -> PyResult<Option<Value<'py>>> {
    let table = match resource {
        "chat" => "chats",
        "translate" => "translations",
        "probe" if route => "connections",
        _ if route => return Err(PyKeyError::new_err(resource.to_owned())),
        _ => return Ok(None),
    };
    let py = item.py();
    if route {
        Ok(Some(
            (format!("SELECT user_id FROM {table} WHERE id = ?"), (item,))
                .into_pyobject(py)?
                .into_any(),
        ))
    } else {
        Ok(Some(
            (
                format!("SELECT 1 FROM {table} WHERE id = ? AND user_id = ?"),
                (item, uid),
            )
                .into_pyobject(py)?
                .into_any(),
        ))
    }
}

#[pyfunction]
pub(crate) fn cleaner_route_lock<'py>(
    locks: &Dict<'py>,
    key: &Value<'py>,
    factory: &Value<'py>,
) -> PyResult<Value<'py>> {
    let (lock, users) = if let Some(entry) = locks.get_item(key)? {
        entry.extract::<(Value<'py>, usize)>()?
    } else {
        (factory.call0()?, 0)
    };
    locks.set_item(key, (&lock, users + 1))?;
    Ok(lock)
}

#[pyfunction]
pub(crate) fn cleaner_route_unlock(locks: &Dict<'_>, key: &Value<'_>) -> PyResult<()> {
    let (lock, users) = locks
        .as_any()
        .get_item(key)?
        .extract::<(Value<'_>, usize)>()?;
    if users <= 1 {
        locks.del_item(key)
    } else {
        locks.set_item(key, (lock, users - 1))
    }
}

#[pyfunction]
pub(crate) fn cleaner_policy_value<'py>(
    blob: &Value<'py>,
    config: &Value<'py>,
) -> PyResult<Value<'py>> {
    let policy = obj!(blob.py(),"digest"=>sha256_hex(blob)?,"forced"=>config.get_item("forced")?,"web"=>config.get_item("web")?);
    default_json(&policy)
}

#[pyfunction]
pub(super) fn cleaner_should_route(
    conn: &Value<'_>,
    external: &Value<'_>,
    forced: &Value<'_>,
) -> PyResult<bool> {
    Ok(conn.getattr("kind")?.eq("openai")?
        && !conn.getattr("cleaner")?.is_truthy()?
        && !conn.getattr("s06")?.is_truthy()?
        && external.call1((conn,))?.is_truthy()?
        && (conn.getattr("via_cleaner")?.is_truthy()? || forced.call0()?.is_truthy()?))
}

#[pyfunction]
pub(super) fn cleaner_redaction<'py>(
    result: &Dict<'py>,
    job: &Value<'py>,
    deadline: f64,
    now: &Value<'py>,
) -> PyResult<(&'static str, Option<Value<'py>>)> {
    let status = result.call_method1("get", ("status",))?;
    if status.eq("queued")? || status.eq("running")? {
        if !job.is_instance_of::<PyString>() || !job.call_method0("isalnum")?.is_truthy()? {
            return Ok(("invalid", None));
        }
        return Ok((
            if now.call0()?.ge(deadline)? {
                "timeout"
            } else {
                "wait"
            },
            None,
        ));
    }
    if result.call_method1("get", ("deliverable",))?.is_truthy()? {
        if let Some(text) = result
            .get_item("sanitized")?
            .filter(|t| t.is_instance_of::<PyString>())
        {
            return Ok(("done", Some(text)));
        }
    }
    Ok(("blocked", None))
}

#[pyfunction]
pub(crate) fn cleaner_stalls<'py>(rows: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        out.append(
            obj!(rows.py(),"base_url"=>row.get_item("base_url")?,"count"=>row.get_item("n")?),
        )?;
    }
    Ok(out)
}

#[pyclass(module = "studio_native._core")]
struct CleanerPurge {
    budget: usize,
    minimum: f64,
    maximum: f64,
    rejected: f64,
    again: bool,
    postponed: Py<PySet>,
    refused: Py<PySet>,
    rows: std::collections::VecDeque<Py<PyAny>>,
}

type Credential<'py> = (Value<'py>, Value<'py>, Value<'py>);
type Deletion<'py> = (Value<'py>, String, Dict<'py>);
type DeleteRequest<'py> = (Value<'py>, Value<'py>, Value<'py>, String, Dict<'py>);

fn credential<'py>(row: &Value<'py>, token: &Value<'py>) -> PyResult<Credential<'py>> {
    Ok((
        row.get_item("base_url")?,
        row.get_item("route")?,
        token.clone(),
    ))
}

#[pymethods]
impl CleanerPurge {
    #[new]
    fn new(
        py: Python<'_>,
        budget: usize,
        minimum: f64,
        maximum: f64,
        rejected: f64,
    ) -> PyResult<Self> {
        Ok(Self {
            budget,
            minimum,
            maximum,
            rejected,
            again: true,
            postponed: PySet::empty(py)?.unbind(),
            refused: PySet::empty(py)?.unbind(),
            rows: Default::default(),
        })
    }

    fn batch<'py>(&mut self, now: &Value<'py>, count: &Value<'py>) -> PyResult<Option<Value<'py>>> {
        if !self.again || self.budget == 0 {
            return Ok(None);
        }
        self.again = false;
        Ok(Some(
            (
                "SELECT * FROM cleaner_deletions WHERE retry_at <= ? ORDER BY queued LIMIT ?",
                (now.call0()?, count),
            )
                .into_pyobject(now.py())?
                .into_any(),
        ))
    }

    fn visit(&self, row: &Value<'_>) -> PyResult<bool> {
        Ok(self.budget > 0
            && !self
                .postponed
                .bind(row.py())
                .contains(row.get_item("base_url")?)?)
    }

    fn pending<'py>(
        &mut self,
        db: &Value<'py>,
        now: &Value<'py>,
        count: &Value<'py>,
    ) -> PyResult<Option<Value<'py>>> {
        let Some(batch) = self.batch(now, count)? else {
            return Ok(None);
        };
        let (sql, args): (String, Value<'py>) = batch.extract()?;
        db.all(&sql, args).map(Some)
    }

    fn defer<'py>(
        &self,
        db: &Value<'py>,
        row: &Value<'py>,
        reason: &str,
        now: &Value<'py>,
    ) -> PyResult<()> {
        let (sql, args): (String, Value<'py>) = self.later(row, reason, now)?.extract()?;
        db.run(&sql, args)?;
        Ok(())
    }

    fn prepare<'py>(
        &mut self,
        db: &Value<'py>,
        row: &Value<'py>,
        decrypt: &Value<'py>,
        invalid: &Value<'py>,
        now: &Value<'py>,
    ) -> PyResult<Option<Deletion<'py>>> {
        if !self.visit(row)? {
            return Ok(None);
        }
        let token = match decrypt.call1((row.get_item("token_enc")?,)) {
            Ok(token) => token,
            Err(err) if err.matches(db.py(), invalid)? => {
                self.defer(db, row, "token", now)?;
                return Ok(None);
            }
            Err(err) => return Err(err),
        };
        if !self.begin(row, &token)? {
            return Ok(None);
        }
        let (target, headers) = cleaner_cleanup_request(row, &token)?;
        Ok(Some((token, target, headers)))
    }

    /// Fetch a page once. A rejected credential invalidates the remaining page.
    fn next_delete<'py>(
        &mut self,
        db: &Value<'py>,
        now: &Value<'py>,
        count: &Value<'py>,
        decrypt: &Value<'py>,
        invalid: &Value<'py>,
        connection: &Value<'py>,
    ) -> PyResult<Option<DeleteRequest<'py>>> {
        while self.budget > 0 {
            if self.rows.is_empty() {
                let Some(rows) = self.pending(db, now, count)? else {
                    return Ok(None);
                };
                self.rows = rows.extract::<Vec<Py<PyAny>>>()?.into();
            }
            let Some(row) = self.rows.pop_front() else {
                return Ok(None);
            };
            let row = row.into_bound(db.py());
            let Some((token, url, headers)) = self.prepare(db, &row, decrypt, invalid, now)? else {
                continue;
            };
            let conn = crate::cleaner_gateway::cleaner_connection(
                connection,
                &row.get_item("user_id")?,
                &row.get_item("base_url")?,
                true,
            )?;
            return Ok(Some((row, token, conn, url, headers)));
        }
        Ok(None)
    }

    fn finish_delete<'py>(
        &mut self,
        db: &Value<'py>,
        row: &Value<'py>,
        token: &Value<'py>,
        status: u16,
        now: &Value<'py>,
        handlers: (Value<'py>, Value<'py>),
    ) -> PyResult<()> {
        let (reject, log) = handlers;
        if let Some(count) = self.complete(db, row, token, status, now, &reject)? {
            self.rows.clear();
            let msg = if row.get_item("route")?.is_truthy()? {
                "Cleaner: ключ удаления отвергнут (%d) — из очереди снято контекстов: %d"
            } else {
                "Cleaner: личный ключ удаления отвергнут (%d) — отложено контекстов: %d"
            };
            log.call_method1("warning", (msg, status, count))?;
        }
        Ok(())
    }

    fn complete<'py>(
        &mut self,
        db: &Value<'py>,
        row: &Value<'py>,
        token: &Value<'py>,
        status: u16,
        now: &Value<'py>,
        reject: &Value<'py>,
    ) -> PyResult<Option<Value<'py>>> {
        match cleaner_cleanup_status(status, row.get_item("route")?.is_truthy()?) {
            "done" => {
                db.run(
                    "DELETE FROM cleaner_deletions WHERE id = ?",
                    (row.get_item("id")?,),
                )?;
            }
            "key" => return reject.call1(self.refuse(row, token)?).map(Some),
            other => self.defer(db, row, other, now)?,
        }
        Ok(None)
    }

    fn begin(&mut self, row: &Value<'_>, token: &Value<'_>) -> PyResult<bool> {
        if self
            .refused
            .bind(row.py())
            .contains(credential(row, token)?)?
            || !self.visit(row)?
        {
            return Ok(false);
        }
        self.budget -= 1;
        Ok(true)
    }

    fn refuse<'py>(&mut self, row: &Value<'py>, token: &Value<'py>) -> PyResult<Credential<'py>> {
        let key = credential(row, token)?;
        self.refused.bind(row.py()).add(&key)?;
        self.again = true;
        Ok(key)
    }

    fn later<'py>(&self, row: &Value<'py>, reason: &str, now: &Value<'py>) -> PyResult<Value<'py>> {
        let py = row.py();
        let seconds = match reason {
            "address" | "token" => self.rejected,
            "throttle" => 3600.0,
            _ => (now.call0()?.extract::<f64>()? - row.get_item("queued")?.extract::<f64>()?)
                .max(self.minimum)
                .min(self.maximum),
        };
        let retry = now.call0()?.extract::<f64>()? + seconds;
        if matches!(reason, "address" | "network" | "throttle") {
            let base = row.get_item("base_url")?;
            self.postponed.bind(py).add(&base)?;
            return Ok((
                "UPDATE cleaner_deletions SET retry_at = ? WHERE base_url = ? AND retry_at <= ?",
                (retry, base, now.call0()?),
            )
                .into_pyobject(py)?
                .into_any());
        }
        Ok((
            "UPDATE cleaner_deletions SET retry_at = ? WHERE id = ?",
            (retry, row.get_item("id")?),
        )
            .into_pyobject(py)?
            .into_any())
    }
}

/// Повторяем только операции с допустимым снимком адреса и ключа. Сетевой
/// сбой относится ко всему адресу, а отмена оставляет очередь нетронутой.
#[pyfunction]
fn cleaner_purge(py: Python<'_>, limits: (usize, f64, f64, f64), rows: usize) -> PyResult<Task> {
    let mut plan = CleanerPurge::new(py, limits.0, limits.1, limits.2, limits.3)?;
    Ok(Task::new(move |io| async move {
        while let Some((row, token, conn, url, headers)) = Python::attach(|py| {
            let app = py.import("cleaner_client")?;
            let invalid = (
                app.getattr("InvalidToken")?,
                py.get_type::<pyo3::exceptions::PyValueError>(),
            )
                .into_pyobject(py)?;
            let request = plan.next_delete(
                &app.getattr("state")?.getattr("DB")?,
                &app.getattr("clock")?.getattr("NOW")?,
                &rows.into_pyobject(py)?.into_any(),
                &app.getattr("security")?.getattr("decrypt")?,
                &invalid,
                &app.getattr("connections")?.getattr("Connection")?,
            )?;
            Ok::<_, PyErr>(request.map(|(row, token, conn, url, headers)| {
                (
                    row.unbind(),
                    token.unbind(),
                    conn.unbind(),
                    url,
                    headers.unbind(),
                )
            }))
        })? {
            let response = io
                .wait(|py| {
                    let app = py.import("cleaner_client")?;
                    let timeout = app.getattr("httpx")?.call_method1("Timeout", (10,))?;
                    let options = obj!(py, "keyless"=>true, "headers"=>headers, "timeout"=>timeout);
                    app.getattr("upstream")?.call_method(
                        "request",
                        (conn, "DELETE", url),
                        Some(&options),
                    )
                })
                .await;
            Python::attach(|py| {
                let app = py.import("cleaner_client")?;
                let db = app.getattr("state")?.getattr("DB")?;
                let now = app.getattr("clock")?.getattr("NOW")?;
                let row = row.bind(py);
                let reason = match response {
                    Ok(reply) => {
                        let status = reply.bind(py).getattr("status_code")?.extract()?;
                        let hooks = (app.getattr("_reject_key")?, app.getattr("log")?);
                        return plan.finish_delete(&db, row, token.bind(py), status, &now, hooks);
                    }
                    Err(err)
                        if err.matches(
                            py,
                            &app.getattr("upstream")?.getattr("UpstreamRefused")?,
                        )? =>
                    {
                        "address"
                    }
                    Err(err)
                        if err.matches(py, &app.getattr("httpx")?.getattr("HTTPError")?)? =>
                    {
                        "network"
                    }
                    Err(err) if err.is_instance_of::<pyo3::exceptions::PyValueError>(py) => "retry",
                    Err(err) => return Err(err),
                };
                plan.defer(&db, row, reason, &now)
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    }))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(cleaner_purge, m)?)?;
    m.add_class::<CleanerPurge>()?;
    m.add_function(wrap_pyfunction!(cleaner_context_writes, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_manual_rollback, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_parent, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_route_lock, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_route_unlock, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_policy_value, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_should_route, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_redaction, m)?)?;
    m.add_function(wrap_pyfunction!(cleaner_stalls, m)?)?;
    Ok(())
}
