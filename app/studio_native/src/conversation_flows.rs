//! Запросы к моделям и обработка результатов в той же задаче asyncio.
pub(super) mod delivery;
mod dialogs;
pub(super) mod exports;
mod files;
mod gateway;
pub(super) mod links;
pub(super) mod mutations;
mod personal;
mod public;
pub(super) mod replies;
pub(super) mod rounds;
mod tools;
mod uploads;
mod views;

pub(super) use gateway::{chat_cleaner_events, chat_gateway_round, chat_mcp_round};
pub(super) use rounds::chat_drive_rounds;
pub(super) use tools::chat_project_action;

use crate::async_task::Value;
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::PySlice;

type Reply = PyResult<Value>;

fn warning(task: &Obj<'_>, text: &str, err: &PyErr) -> PyResult<()> {
    let py = task.py();
    let chat = task
        .getattr("chat_id")?
        .get_item(PySlice::new(py, 0, 8, 1))?;
    py.import("chat_limits")?
        .getattr("log")?
        .call_method1("warning", (text, chat, err.get_type(py).name()?))?;
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    delivery::register(m)?;
    dialogs::register(m)?;
    exports::register(m)?;
    files::register(m)?;
    gateway::register(m)?;
    links::register(m)?;
    mutations::register(m)?;
    personal::register(m)?;
    public::register(m)?;
    replies::register(m)?;
    rounds::register(m)?;
    tools::register(m)?;
    uploads::register(m)?;
    views::register(m)
}
