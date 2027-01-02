//! Отбор чатов проекта и хранение снимков по сроку или ревизии.
use pyo3::prelude::*;
use pyo3::sync::MutexExt;
use pyo3::types::{PyDict, PyList, PySet, PyString};
use std::sync::Mutex;

#[pyclass]
struct ProjectSessions {
    rows: Py<PyDict>,
    cursors: Py<PySet>,
    id_key: String,
    maximum: usize,
}

#[pymethods]
impl ProjectSessions {
    #[new]
    fn new(py: Python<'_>, id_key: String, maximum: usize) -> PyResult<Self> {
        Ok(Self {
            id_key,
            maximum,
            rows: PyDict::new(py).unbind(),
            cursors: PySet::empty(py)?.unbind(),
        })
    }

    /// Проверка принадлежности может обращаться к диску. Вызывается в рабочем потоке.
    fn collect(
        &mut self,
        batch: &Bound<'_, PyAny>,
        cursor: &Bound<'_, PyAny>,
        pattern: &Bound<'_, PyAny>,
        belongs: &Bound<'_, PyAny>,
    ) -> PyResult<Option<bool>> {
        let py = batch.py();
        let Ok(items) = batch.cast::<PyList>() else {
            return Ok(Some(false));
        };
        let rows = self.rows.bind(py);
        for item in items {
            let Ok(row) = item.cast::<PyDict>() else {
                continue;
            };
            let Some(target) = row.get_item(&self.id_key)? else {
                continue;
            };
            if !target.is_instance_of::<PyString>()
                || !pattern.call_method1("fullmatch", (&target,))?.is_truthy()?
                || rows.contains(&target)?
                || !belongs.call1((row,))?.is_truthy()?
            {
                continue;
            }
            rows.set_item(target, row)?;
            if rows.len() == self.maximum {
                return Ok(Some(true));
            }
        }
        if !cursor.is_truthy()? {
            return Ok(Some(true));
        }
        let cursors = self.cursors.bind(py);
        if !cursor.is_instance_of::<PyString>() || cursors.contains(cursor)? {
            return Ok(Some(false));
        }
        cursors.add(cursor)?;
        Ok(None)
    }

    fn items<'py>(&self, py: Python<'py>) -> Bound<'py, PyList> {
        self.rows.bind(py).values()
    }
}

// Ключ может содержать имя Windows с одиночным суррогатом. Оставляем ключи,
// ревизии и сами снимки объектами Python, порядок вставки словаря задаёт LRU.
struct Snapshots {
    values: Py<PyDict>,
    maximum: usize,
    budget: usize,
    size: usize,
}

impl Snapshots {
    fn new(py: Python<'_>, maximum: usize, budget: usize) -> Self {
        Self {
            values: PyDict::new(py).unbind(),
            maximum,
            budget,
            size: 0,
        }
    }

    fn get<'py>(
        &self,
        key: &Bound<'py, PyAny>,
        valid: impl FnOnce(Bound<'py, PyAny>) -> PyResult<bool>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        let values = self.values.bind(key.py());
        let Some(row) = values.get_item(key)? else {
            return Ok(None);
        };
        if !valid(row.get_item(0)?)? {
            return Ok(None);
        }
        values.del_item(key)?;
        values.set_item(key, &row)?;
        Ok(Some(row.get_item(1)?))
    }

    fn put(
        &mut self,
        key: &Bound<'_, PyAny>,
        stamp: &Bound<'_, PyAny>,
        data: &Bound<'_, PyAny>,
        size: usize,
    ) -> PyResult<()> {
        if size > self.budget {
            return Ok(());
        }
        let values = self.values.bind(key.py());
        if let Some(old) = values.get_item(key)? {
            self.size -= old.get_item(2)?.extract::<usize>()?;
            values.del_item(key)?;
        }
        values.set_item(key, (stamp, data, size))?;
        self.size += size;
        while values.len() > self.maximum || self.size > self.budget {
            let Some((old, row)) = values.iter().next() else {
                break;
            };
            self.size -= row.get_item(2)?.extract::<usize>()?;
            values.del_item(old)?;
        }
        Ok(())
    }
}

#[pyclass]
struct MetadataCache(Snapshots);

#[pymethods]
impl MetadataCache {
    #[new]
    fn new(py: Python<'_>, maximum: usize) -> Self {
        Self(Snapshots::new(py, maximum, 0))
    }

    fn peek<'py>(
        &self,
        key: &Bound<'py, PyAny>,
        now: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        self.0.get(key, |expires| expires.gt(now.call0()?))
    }

    fn store(
        &mut self,
        key: &Bound<'_, PyAny>,
        expires: &Bound<'_, PyAny>,
        data: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        self.0.put(key, expires, data, 0)
    }

    fn invalidate(
        &mut self,
        project: &Bound<'_, PyAny>,
        pending: &Bound<'_, PyDict>,
    ) -> PyResult<()> {
        for entries in [self.0.values.bind(project.py()), pending] {
            if project.is_none() {
                entries.clear();
                continue;
            }
            for key in entries.keys() {
                if key.get_item(0)?.eq(project)? {
                    entries.del_item(key)?;
                }
            }
        }
        Ok(())
    }
}

#[pyclass(frozen)]
struct HistoryIndex(Mutex<Snapshots>);

impl HistoryIndex {
    fn lock(&self, py: Python<'_>) -> PyResult<std::sync::MutexGuard<'_, Snapshots>> {
        self.0
            .lock_py_attached(py)
            .map_err(|_| pyo3::exceptions::PyRuntimeError::new_err("индекс историй недоступен"))
    }
}

#[pymethods]
impl HistoryIndex {
    #[new]
    #[pyo3(signature=(maximum=12, budget=8 * 1024 * 1024))]
    fn new(py: Python<'_>, maximum: usize, budget: usize) -> Self {
        Self(Mutex::new(Snapshots::new(py, maximum, budget)))
    }

    #[getter]
    fn size(&self, py: Python<'_>) -> PyResult<usize> {
        Ok(self.lock(py)?.size)
    }

    fn get<'py>(
        &self,
        key: &Bound<'py, PyAny>,
        revision: &Bound<'py, PyAny>,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        if revision.is_none() {
            return Ok(None);
        }
        self.lock(key.py())?.get(key, |value| value.eq(revision))
    }

    fn put(
        &self,
        key: &Bound<'_, PyAny>,
        before: &Bound<'_, PyAny>,
        after: &Bound<'_, PyAny>,
        items: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        if before.is_none() || before.ne(after)? {
            return Ok(());
        }
        let py = key.py();
        // Лимит измеряется в ASCII-JSON. Большую сериализацию не выполняем под блокировкой.
        let size = py.import("json")?.call_method1("dumps", (items,))?.len()?;
        self.lock(py)?.put(key, after, items, size)
    }

    fn clear(&self, py: Python<'_>) -> PyResult<()> {
        let mut state = self.lock(py)?;
        state.values.bind(py).clear();
        state.size = 0;
        Ok(())
    }
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<ProjectSessions>()?;
    module.add_class::<MetadataCache>()?;
    module.add_class::<HistoryIndex>()
}
