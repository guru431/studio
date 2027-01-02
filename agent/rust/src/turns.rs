//! Общие операции ходов разных помощников. Сохраняем объекты SDK и строки Python,
//! в том числе одиночные суррогаты из имён Windows.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyString};

use crate::values::{field, refused};

fn slice<'py>(value: &Bound<'py, PyAny>, start: isize, end: isize) -> PyResult<Bound<'py, PyAny>> {
    value.get_item(PySlice::new(value.py(), start, end, 1))
}

fn empty(py: Python<'_>) -> Bound<'_, PyAny> {
    PyString::new(py, "").into_any()
}

mod diffs;
mod events;
mod frames;
mod inputs;
mod lifecycle;
mod queue;
mod recovery;
mod timeline;

pub(crate) use events::clip;
pub(crate) use timeline::{timeline_tail, timeline_width};

pub(crate) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    diffs::register(module)?;
    events::register(module)?;
    frames::register(module)?;
    inputs::register(module)?;
    lifecycle::register(module)?;
    queue::register(module)?;
    recovery::register(module)?;
    timeline::register(module)
}
