//! Прикладные операции чата, личных файлов и выгрузки истории.
mod archive;
mod context;
mod file_links;
mod folders;
mod history;
mod library;
mod memory;
mod pending;
mod planning;
mod printing;
mod projects;
mod settings;
mod shares;
mod stream;
mod tools;
mod turns;

use crate::sqlite::Obj;
use pyo3::prelude::*;

fn uid<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    request.getattr("state")?.getattr("user")?.getattr("id")
}

fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

#[pyfunction]
fn new_id(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("uuid")?.call_method0("uuid4")?.getattr("hex")
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(crate::chat_actions::chat_part_rounds, m)?)?;
    archive::register(m)?;
    file_links::register(m)?;
    shares::register(m)?;
    turns::register(m)?;
    context::register(m)?;
    pending::register(m)?;
    projects::register(m)?;
    library::register(m)?;
    memory::register(m)?;
    tools::register(m)?;
    history::register(m)?;
    printing::register(m)?;
    planning::register(m)?;
    settings::register(m)?;
    stream::register(m)?;
    folders::register(m)
}
