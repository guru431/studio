//! Серверные операции интеграций с настройками и текущими правами Studio.
use crate::async_task::{Task, Value};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

mod catalogues;
mod cleaner;
mod disk;
mod gateway;
mod knowledge;
mod mcp;
mod mcp_files;
mod mcp_sections;
mod oidc;
mod open_webui;
mod providers;
mod sections;
mod web;
mod work;

type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    catalogues::register(m)?;
    cleaner::register(m)?;
    disk::register(m)?;
    gateway::register(m)?;
    knowledge::register(m)?;
    mcp::register(m)?;
    mcp_files::register(m)?;
    mcp_sections::register(m)?;
    oidc::register(m)?;
    open_webui::register(m)?;
    providers::register(m)?;
    sections::register(m)?;
    web::register(m)?;
    work::register(m)
}
