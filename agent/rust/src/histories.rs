//! История сеансов, подзадачи и расход. SDK и файловые дескрипторы остаются у адаптеров.
use crate::values::get;
use pyo3::prelude::*;
use pyo3::types::{PyFloat, PyInt, PySlice, PyString};

mod claude;
mod deepseek;
mod images;
mod metrics;
mod offers;
mod overlay;
mod page;
mod quotas;
mod settings;
mod transcript;
mod workflow;
pub(crate) use metrics::task_update;

fn slice<'py>(value: &Bound<'py, PyAny>, start: usize, end: usize) -> PyResult<Bound<'py, PyAny>> {
    value.get_item(PySlice::new(value.py(), start as isize, end as isize, 1))
}

fn finite(value: &Bound<'_, PyAny>) -> Option<f64> {
    if !value.is_exact_instance_of::<PyInt>() && !value.is_exact_instance_of::<PyFloat>() {
        return None;
    }
    value
        .extract::<f64>()
        .ok()
        .filter(|n| n.is_finite() && *n >= 0.0)
}

// Сохраняем исходный тип, в том числе точное целое из отчёта CLI.
#[pyfunction]
fn history_number(value: Bound<'_, PyAny>) -> Option<Bound<'_, PyAny>> {
    finite(&value).map(|_| value)
}

// Используем тот же ISO-парсер, что и у SDK, и отвергаем время без часового пояса.
fn iso(value: &Bound<'_, PyAny>) -> Option<f64> {
    if !value.is_instance_of::<PyString>() {
        return None;
    }
    let text = value.call_method1("replace", ("Z", "+00:00")).ok()?;
    let date = value
        .py()
        .import("datetime")
        .ok()?
        .getattr("datetime")
        .ok()?
        .call_method1("fromisoformat", (text,))
        .ok()?;
    if date.getattr("tzinfo").ok()?.is_none() {
        return None;
    }
    date.call_method0("timestamp").ok()?.extract().ok()
}

pub(crate) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(history_number, module)?)?;
    claude::register(module)?;
    deepseek::register(module)?;
    transcript::register(module)?;
    images::register(module)?;
    metrics::register(module)?;
    offers::register(module)?;
    module.add_function(wrap_pyfunction!(task_update, module)?)?;
    overlay::register(module)?;
    page::register(module)?;
    quotas::register(module)?;
    settings::register(module)?;
    workflow::register(module)
}
