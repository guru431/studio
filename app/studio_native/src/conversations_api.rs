//! Обработчики чатов, поиска и файлов. Параметры запроса остаются на границе FastAPI.
mod archive;
mod context;
mod delivery;
mod exports;
mod files;
mod library;
mod material;
mod personal;
mod printing;
mod projects;
mod public;
mod records;
mod search;
mod settings;
mod shares;
mod tools;

use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn or_none<'py>(py: Python<'py>, value: Option<Obj<'py>>) -> Obj<'py> {
    value.unwrap_or_else(|| py.None().into_bound(py))
}

fn uid<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    request.getattr("state")?.getattr("user")?.getattr("id")
}

fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    context::register(m)?;
    tools::register(m)?;
    search::register(m)?;
    library::register(m)?;
    projects::register(m)?;
    files::register(m)?;
    personal::register(m)?;
    shares::register(m)?;
    archive::register(m)?;
    exports::register(m)?;
    printing::register(m)?;
    delivery::register(m)?;
    settings::register(m)?;
    material::register(m)?;
    public::register(m)?;
    records::register(m)
}
