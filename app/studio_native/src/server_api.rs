//! Операции сервера в контексте текущего процесса. Настройки, часы и соединение
//! читаются при вызове, включая повторные проверки прав после ожиданий.
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::PyDict;

macro_rules! functions {
    ($module:ident, $($function:ident),+ $(,)?) => {{
        $($module.add_function(wrap_pyfunction!($function, $module)?)?;)+
        Ok(())
    }}
}

mod administration;
mod backups;
mod channel;
mod copies;
mod credentials;
mod devices;
mod directory;
mod installers;
mod mail;
mod mirrors;
mod notifications;
mod owner;
mod projects;
mod restrictions;
mod sessions;
mod setup;
mod studio_cli;
mod workspace;

type Dict<'py> = Bound<'py, PyDict>;

fn db(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("state")?.getattr("DB")
}

fn uid<'py>(request: &Obj<'py>) -> PyResult<Obj<'py>> {
    request.getattr("state")?.getattr("user")?.getattr("id")
}

fn now(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("clock")?.call_method0("NOW")
}

fn http(py: Python<'_>) -> PyResult<Obj<'_>> {
    py.import("fastapi")?.getattr("HTTPException")
}

fn reject<T>(py: Python<'_>, status: u16, code: &str, message: &str) -> PyResult<T> {
    Err(PyErr::from_value(http(py)?.call1((
        status,
        obj!(py, "code"=>code, "message"=>message),
    ))?))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    administration::register(m)?;
    backups::register(m)?;
    channel::register(m)?;
    copies::register(m)?;
    credentials::register(m)?;
    devices::register(m)?;
    directory::register(m)?;
    installers::register(m)?;
    mail::register(m)?;
    mirrors::register(m)?;
    notifications::register(m)?;
    owner::register(m)?;
    projects::register(m)?;
    restrictions::register(m)?;
    sessions::register(m)?;
    setup::register(m)?;
    studio_cli::register(m)?;
    workspace::register(m)
}
