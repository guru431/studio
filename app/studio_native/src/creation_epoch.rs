//! Поколение держит ссылку на базу, чтобы её id не использовался повторно при живом задании.
//! Одно поколение может обслуживать несколько одновременно открытых барьеров.
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;

#[pyclass(weakref)]
pub(super) struct CreationEpoch {
    _database: Py<PyAny>,
    #[pyo3(get)]
    user_id: i64,
    revision: u64,
    barriers: u64,
}

#[pymethods]
impl CreationEpoch {
    #[new]
    pub(super) fn new(database: Py<PyAny>, user_id: i64) -> Self {
        Self {
            _database: database,
            user_id,
            revision: 0,
            barriers: 0,
        }
    }

    pub(super) fn snapshot(slf: Bound<'_, Self>) -> (Bound<'_, Self>, u64, bool) {
        let epoch = slf.borrow();
        (slf.clone(), epoch.revision, epoch.barriers != 0)
    }

    pub(super) fn blocked(slf: &Bound<'_, Self>, current: &Bound<'_, PyAny>) -> PyResult<bool> {
        let epoch = slf.borrow();
        if epoch.barriers != 0 {
            return Ok(true);
        }
        if current.is_none() {
            return Ok(false);
        }
        let owner = current.get_item(0)?;
        if owner.getattr("user_id")?.ne(epoch.user_id)? {
            return Ok(false);
        }
        Ok(!owner.is(slf)
            || current.get_item(1)?.ne(epoch.revision)?
            || current.get_item(2)?.is_truthy()?)
    }

    fn __enter__(&mut self) {
        self.begin();
    }

    fn __exit__(
        &mut self,
        _exc: &Bound<'_, PyAny>,
        _value: &Bound<'_, PyAny>,
        _tb: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        self.end()
    }

    fn begin(&mut self) {
        self.revision += 1;
        self.barriers += 1;
    }

    fn end(&mut self) -> PyResult<()> {
        self.barriers = self
            .barriers
            .checked_sub(1)
            .ok_or_else(|| PyRuntimeError::new_err("unbalanced creation barrier"))?;
        Ok(())
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<CreationEpoch>()?;
    Ok(())
}
