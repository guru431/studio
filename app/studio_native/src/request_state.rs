//! Request state uses the caller's ContextVar and weak references. A live job
//! retains its epoch, including the original database, across suspension.
use crate::creation_epoch::CreationEpoch;
use crate::sqlite::{Db, Obj};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet};
use sha2::{Digest, Sha256};

/// Синхронный контекст, который освобождает ресурс и не подавляет ошибки.
pub(super) fn scope<'py, T>(
    manager: &Obj<'py>,
    run: impl FnOnce(Obj<'py>) -> PyResult<T>,
) -> PyResult<T> {
    let py = manager.py();
    let result = run(manager.call_method0("__enter__")?);
    match &result {
        Ok(_) => manager.call_method1("__exit__", (py.None(), py.None(), py.None()))?,
        Err(e) => {
            manager.call_method1("__exit__", (e.get_type(py), e.value(py), e.traceback(py)))?
        }
    };
    result
}

#[pyfunction]
pub(super) fn creation_epoch<'py>(
    registry: &Obj<'py>,
    database: &Obj<'py>,
    uid: i64,
) -> PyResult<Bound<'py, CreationEpoch>> {
    let key = (database.as_ptr() as usize, uid);
    let current = registry.call_method1("get", (key,))?;
    if !current.is_none() {
        return Ok(current.cast_into::<CreationEpoch>()?);
    }
    let epoch = Bound::new(
        database.py(),
        CreationEpoch::new(database.clone().unbind(), uid),
    )?;
    registry.set_item(key, &epoch)?;
    Ok(epoch)
}

#[pyfunction]
pub(super) fn creation_capture<'py>(
    registry: &Obj<'py>,
    database: &Obj<'py>,
    uid: i64,
    current: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if !current.is_none() && current.get_item(0)?.getattr("user_id")?.eq(uid)? {
        return Ok(current.clone());
    }
    let epoch = creation_epoch(registry, database, uid)?;
    CreationEpoch::snapshot(epoch).into_bound_py_any(database.py())
}

#[pyfunction]
pub(super) fn creation_check<'py>(
    registry: &Obj<'py>,
    database: &Obj<'py>,
    uid: i64,
    current: &Obj<'py>,
    allow_disabled: bool,
) -> PyResult<Option<&'static str>> {
    let user = database.one("SELECT disabled FROM users WHERE id = ?", (uid,))?;
    if user.is_none() || (!allow_disabled && user.get_item("disabled")?.is_truthy()?) {
        return Ok(Some("login"));
    }
    let epoch = creation_epoch(registry, database, uid)?;
    Ok(CreationEpoch::blocked(&epoch, current)?.then_some("history_changed"))
}

#[pyclass]
struct CreationBinding {
    variable: Py<PyAny>,
    value: Py<PyAny>,
    token: Option<Py<PyAny>>,
}

#[pymethods]
impl CreationBinding {
    #[new]
    fn new(variable: Py<PyAny>, value: Py<PyAny>) -> Self {
        Self {
            variable,
            value,
            token: None,
        }
    }

    fn __enter__(&mut self, py: Python<'_>) -> PyResult<()> {
        if self.token.is_some() {
            return Err(PyRuntimeError::new_err("active creation binding"));
        }
        self.token = Some(
            self.variable
                .bind(py)
                .call_method1("set", (self.value.bind(py),))?
                .unbind(),
        );
        Ok(())
    }

    fn __exit__(
        &mut self,
        py: Python<'_>,
        _exc: &Obj<'_>,
        _value: &Obj<'_>,
        _tb: &Obj<'_>,
    ) -> PyResult<()> {
        let token = self
            .token
            .as_ref()
            .ok_or_else(|| PyRuntimeError::new_err("inactive creation binding"))?;
        self.variable
            .bind(py)
            .call_method1("reset", (token.bind(py),))?;
        self.token = None;
        Ok(())
    }
}

#[pyfunction]
fn clear_module_caches(modules: &Obj<'_>, caches: &Bound<'_, PyDict>) -> PyResult<()> {
    for (name, fields) in caches.iter() {
        let module = modules.call_method1("get", (name,))?;
        if module.is_none() {
            continue;
        }
        for field in fields.extract::<&str>()?.split_whitespace() {
            module.getattr(field)?.call_method0("clear")?;
        }
    }
    Ok(())
}

#[pyfunction]
fn pinned_client<'py>(
    pem: &str,
    clients: &Bound<'py, PyDict>,
    retired: &Bound<'py, PySet>,
    maximum: usize,
    create: &Obj<'py>,
    running: &Obj<'py>,
    retire: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    cached_client(
        pem,
        clients,
        retired,
        maximum,
        || create.call1((pem,)),
        || running.call0(),
        retire,
    )
}

fn cached_client<'py>(
    pem: &str,
    clients: &Bound<'py, PyDict>,
    retired: &Bound<'py, PySet>,
    maximum: usize,
    create: impl FnOnce() -> PyResult<Obj<'py>>,
    running: impl FnOnce() -> PyResult<Obj<'py>>,
    retire: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let key = crate::digests::hex(Sha256::digest(pem.as_bytes()).into());
    let evict = if !clients.contains(&key)? && clients.len() >= maximum {
        if retired.len() >= maximum.saturating_mul(2) {
            return Ok(None);
        }
        Some(running()?)
    } else {
        None
    };
    let mut client = clients.call_method1("pop", (&key, clients.py().None()))?;
    if !client.is_truthy()? {
        client = create()?;
    }
    clients.set_item(key, &client)?;
    if let Some(event_loop) = evict {
        let oldest = clients
            .as_any()
            .try_iter()?
            .next()
            .transpose()?
            .ok_or_else(|| PyRuntimeError::new_err("empty client cache"))?;
        let old = clients.call_method1("pop", (oldest,))?;
        let task = event_loop.call_method1("create_task", (retire.call1((old,))?,))?;
        retired.add(&task)?;
        task.call_method1("add_done_callback", (retired.getattr("discard")?,))?;
    }
    Ok(Some(client))
}

#[pyfunction]
fn service_pinned_client<'py>(py: Python<'py>, pem: &str) -> PyResult<Obj<'py>> {
    let state = py.import("state")?;
    let upstream = py.import("upstream")?;
    let refused = |message: &str| -> PyResult<Obj<'py>> {
        Err(PyErr::from_value(
            upstream.call_method1("UpstreamRefused", (message,))?,
        ))
    };
    let client = cached_client(
        pem,
        state.getattr("PINNED")?.cast()?,
        state.getattr("RETIRED")?.cast()?,
        state.getattr("PINNED_MAX")?.extract()?,
        || state.call_method1("_http", (upstream.call_method1("pinned_context", (pem,))?,)),
        || match py.import("asyncio")?.call_method0("get_running_loop") {
            Err(e) if e.is_instance_of::<PyRuntimeError>(py) => {
                refused("для смены сертификата нужен цикл событий")
            }
            result => result,
        },
        &state.getattr("_retire")?,
    )?;
    match client {
        Some(client) => Ok(client),
        None => refused("слишком много одновременных смен сертификата"),
    }
}

#[pyfunction]
fn service_retire_client(client: Py<PyAny>) -> crate::async_task::Task {
    crate::async_task::Task::new(move |io| async move {
        let delay = io
            .wait(|py| {
                py.import("clock")?
                    .call_method1("SLEEP", (py.import("state")?.getattr("PINNED_GRACE_SEC")?,))
            })
            .await;
        io.wait(|py| client.bind(py).call_method0("aclose")).await?;
        delay?;
        Ok(Python::attach(|py| py.None()))
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(service_pinned_client, m)?)?;
    m.add_function(wrap_pyfunction!(service_retire_client, m)?)?;
    m.add_function(wrap_pyfunction!(creation_epoch, m)?)?;
    m.add_function(wrap_pyfunction!(creation_capture, m)?)?;
    m.add_function(wrap_pyfunction!(creation_check, m)?)?;
    m.add_class::<CreationBinding>()?;
    m.add_function(wrap_pyfunction!(clear_module_caches, m)?)?;
    m.add_function(wrap_pyfunction!(pinned_client, m)?)?;
    Ok(())
}
