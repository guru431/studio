//! Проекты, файлы и локальные снимки моста.
use pyo3::prelude::*;

mod cache;
mod catalog;
mod discovery;
mod files;
mod git;
mod mirror;
mod notes;
mod source;
mod transfer;

pub(crate) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    cache::register(module)?;
    catalog::register(module)?;
    discovery::register(module)?;
    files::register(module)?;
    git::register(module)?;
    mirror::register(module)?;
    notes::register(module)?;
    source::register(module)?;
    transfer::register(module)
}
