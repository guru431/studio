//! Установки программ, параметры CLI и подготовка штатных обновлений.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySlice};

type Value<'py> = Bound<'py, PyAny>;
type Row<'py> = Bound<'py, PyDict>;

use crate::values::get;

fn head<'py>(value: &Value<'py>, len: usize) -> PyResult<Value<'py>> {
    value.get_item(PySlice::new(value.py(), 0, len as isize, 1))
}

mod cli;
mod commands;
mod inventory;
mod node;
mod paths;
mod versions;

pub(crate) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    cli::register(module)?;
    commands::register(module)?;
    inventory::register(module)?;
    node::register(module)?;
    paths::register(module)?;
    versions::register(module)
}
