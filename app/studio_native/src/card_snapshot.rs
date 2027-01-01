//! Снимок очереди карты с учётом локальности роли и времени жизни оценок.
use crate::queue::typical_seconds;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Tick<'py> = (Option<(Value<'py>, Value<'py>)>, Option<Value<'py>>);

#[pyclass]
pub(super) struct CardEntries {
    factory: Py<PyAny>,
    url: Py<PyAny>,
    local: Py<PyAny>,
    #[pyo3(get)]
    pub(super) rows: Py<PyList>,
}

#[pymethods]
impl CardEntries {
    #[new]
    pub(super) fn new(
        py: Python<'_>,
        factory: Py<PyAny>,
        url: Py<PyAny>,
        local: Py<PyAny>,
    ) -> Self {
        Self {
            factory,
            url,
            local,
            rows: PyList::empty(py).unbind(),
        }
    }

    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature=(section,job_id,conn,kind,model,phase,since,role=None))]
    fn __call__(
        &self,
        section: &Value<'_>,
        job_id: &Value<'_>,
        conn: &Value<'_>,
        kind: &Value<'_>,
        model: &Value<'_>,
        phase: &Value<'_>,
        since: &Value<'_>,
        role: Option<&Value<'_>>,
    ) -> PyResult<()> {
        if conn.is_none()
            || !(conn.getattr("kind")?.eq("srvllm")?
                || (conn.hasattr("s06")? && conn.getattr("s06")?.is_truthy()?))
        {
            return Ok(());
        }
        let py = conn.py();
        let url = self.url.bind(py).call1((conn.getattr("base_url")?,))?;
        if let Some(role) = role {
            if !self.local.bind(py).call1((conn, role))?.is_truthy()? {
                return Ok(());
            }
        }
        let gpu = (url.getattr("host")?, url.getattr("port")?);
        self.rows.bind(py).append(self.factory.bind(py).call1((
            (section, job_id),
            gpu,
            kind,
            model,
            phase,
            since,
        ))?)
    }
}

#[pyfunction]
pub(super) fn card_median(
    kind: &Value<'_>,
    model: &Value<'_>,
    history: &Dict<'_>,
    cache: &Dict<'_>,
    clock: &Value<'_>,
    lifetime: f64,
    fetch: &Value<'_>,
) -> PyResult<Option<f64>> {
    let Some(source) = history.get_item(kind)? else {
        return Ok(None);
    };
    let now = clock.call0()?.extract::<f64>()?;
    let key = (kind, model);
    if let Some(kept) = cache.get_item(key)? {
        if !kept.is_none() && now - kept.get_item(0)?.extract::<f64>()? < lifetime {
            return kept.get_item(1)?.extract();
        }
    }
    let rows = fetch.call1((source.get_item(0)?, source.get_item(1)?, model))?;
    let seconds = typical_seconds(&rows)?;
    cache.set_item(key, (now, seconds))?;
    Ok(seconds)
}

#[pyfunction]
pub(super) fn card_tick<'py>(
    tick: &Value<'py>,
    task: &Value<'py>,
    status: &Value<'py>,
    section: &Value<'py>,
    job_id: &Value<'py>,
) -> PyResult<Tick<'py>> {
    let reuse = !task.is_none() && !tick.is_none() && tick.get_item(0)?.is(task);
    let rows = if reuse {
        tick.get_item(1)?
    } else {
        status.call0()?
    };
    let entry = rows.cast::<PyDict>()?.get_item((section, job_id))?;
    let next = (!reuse && !task.is_none()).then(|| (task.clone(), rows));
    Ok((next, entry))
}

#[pyfunction]
pub(super) fn card_mark<'py>(
    item: Dict<'py>,
    section: &Value<'py>,
    row: &Value<'py>,
    info: &Value<'py>,
) -> PyResult<Dict<'py>> {
    if row.get_item("finished")?.is_none() {
        let queue = info.call1((section, row.get_item("id")?))?;
        if !queue.is_none() {
            item.set_item("card", queue)?;
        }
    }
    Ok(item)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(card_median, m)?)?;
    m.add_function(wrap_pyfunction!(card_tick, m)?)?;
    m.add_function(wrap_pyfunction!(card_mark, m)?)?;
    m.add_class::<CardEntries>()?;
    Ok(())
}
