//! Неотправленное доступно только автору в исходном проекте и чате.
//! Состояние живёт до подтверждения версии или отдельного сброса канала.
use super::*;
use crate::access::hex;
use pyo3::types::PyTuple;

#[pyclass]
struct Unsent {
    items: Py<PyDict>,
}

fn place<'py>(frame: &Bound<'py, PyDict>) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(
        frame.py(),
        [
            frame.as_any().get_item("project")?,
            frame.as_any().get_item("chat")?,
            field(frame, "actor")?,
        ],
    )
}

#[pymethods]
impl Unsent {
    #[new]
    fn new(py: Python<'_>) -> Self {
        Self {
            items: PyDict::new(py).unbind(),
        }
    }

    fn __len__(&self, py: Python<'_>) -> usize {
        self.items.bind(py).len()
    }

    fn clear(&self, py: Python<'_>) {
        self.items.bind(py).clear();
    }

    fn remember(&self, frame: &Bound<'_, PyDict>, unsent: &Bound<'_, PyAny>) -> PyResult<()> {
        let py = frame.py();
        let data = self.items.bind(py);
        for item in unsent.try_iter()? {
            let item = item?.cast_into::<PyDict>()?;
            let actor = field(&item, "actor")?;
            if actor.is_none() {
                continue;
            }
            let key = (
                frame.as_any().get_item("project")?,
                frame.as_any().get_item("chat")?,
                actor,
                item.as_any().get_item("id")?,
            );
            let saved = PyDict::new(py);
            for k in ["text", "input_text", "version", "uncertain", "attachments"] {
                if let Some(value) = item.get_item(k)? {
                    saved.set_item(k, value)?;
                }
            }
            data.set_item(key, saved)?;
        }
        Ok(())
    }

    fn check(&self, frame: &Bound<'_, PyDict>, limit: usize) -> PyResult<()> {
        if field(frame, "actor")?.is_none() {
            return Ok(());
        }
        let py = frame.py();
        let scope = place(frame)?;
        let items = self.items.bind(py);
        let mut count = 0;
        for (key, _) in items.iter() {
            if key.cast::<PyTuple>()?.get_slice(0, 3).eq(&scope)? {
                count += 1;
            }
        }
        if items.len() >= limit || count >= 20 {
            return Err(refused(
                py,
                "busy",
                "Сначала восстановите оставшиеся уточнения из очереди",
            ));
        }
        Ok(())
    }

    fn watch<'py>(
        &self,
        frame: &Bound<'py, PyDict>,
        running: bool,
    ) -> PyResult<Bound<'py, PyDict>> {
        let py = frame.py();
        let scope = place(frame)?;
        let out = PyList::empty(py);
        for (key, data) in self.items.bind(py).iter() {
            let key = key.cast::<PyTuple>()?;
            if key.get_slice(0, 3).eq(&scope)? {
                let item = row!(py,"id"=>key.get_item(3)?);
                item.update(data.cast::<PyDict>()?.as_mapping())?;
                out.append(item)?;
            }
        }
        let result = row!(py,"running"=>running);
        if !out.is_empty() {
            result.set_item("unsent", out)?;
        }
        Ok(result)
    }

    fn acknowledge(&self, frame: &Bound<'_, PyDict>, limit: usize) -> PyResult<()> {
        let py = frame.py();
        let invalid = || refused(py, "invalid", "");
        let ids = field(frame, "items")?
            .cast_into::<PyList>()
            .map_err(|_| invalid())?;
        // Сначала проверяем весь список, чтобы неверный хвост не подтвердил его начало.
        if !(1..=limit).contains(&ids.len())
            || ids
                .iter()
                .any(|id| !id.extract::<&str>().is_ok_and(|s| hex(s, 16)))
        {
            return Err(invalid());
        }
        let items = self.items.bind(py);
        let versions = field(frame, "versions")?;
        let scope = place(frame)?;
        for id in ids.iter() {
            let key = (
                scope.get_item(0)?,
                scope.get_item(1)?,
                scope.get_item(2)?,
                &id,
            );
            if let Some(record) = items.get_item(&key)? {
                let version = field(record.cast()?, "version")?;
                if version.is_none()
                    || (versions.is_instance_of::<PyDict>()
                        && versions.call_method1("get", (&id,))?.eq(&version)?)
                {
                    items.del_item(&key)?;
                }
            }
        }
        Ok(())
    }
}

#[pyfunction]
fn steer_key<'py>(
    frame: &Bound<'py, PyDict>,
    saved: &Bound<'py, PyDict>,
    now: f64,
    ttl: f64,
    max: usize,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = frame.py();
    let receipt = field(frame, "receipt")?;
    if !receipt.extract::<&str>().is_ok_and(|s| hex(s, 64)) {
        return Err(refused(py, "invalid", ""));
    }
    let key = PyTuple::new(
        py,
        [
            frame.call_method1("get", ("engine", "claude"))?,
            frame.as_any().get_item("project")?,
            frame.as_any().get_item("chat")?,
            receipt,
        ],
    )?;
    let mut oldest = None;
    // Активные задания сохраняются при истечении срока и при заполнении кэша.
    for pair in saved.items().iter() {
        let name = pair.get_item(0)?;
        let entry = pair.get_item(1)?;
        if entry.get_item(1)?.call_method0("done")?.is_truthy()? {
            if now - entry.get_item(0)?.extract::<f64>()? > ttl {
                saved.del_item(name)?;
            } else if oldest.is_none() {
                oldest = Some(name);
            }
        }
    }
    if !saved.contains(&key)? && saved.len() >= max {
        saved.del_item(oldest.ok_or_else(|| refused(py, "busy", ""))?)?;
    }
    Ok(key)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<Unsent>()?;
    m.add_function(wrap_pyfunction!(steer_key, m)?)
}
