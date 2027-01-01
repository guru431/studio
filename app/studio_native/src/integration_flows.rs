//! Выполнение последовательных шагов в текущей задаче asyncio.
use crate::async_task::{Io, Value, gather};
use pyo3::prelude::*;

#[path = "integration_accounts.rs"]
mod accounts;
#[path = "integration_assistant.rs"]
mod assistant;
#[path = "integration_browse.rs"]
mod browse;
#[path = "integration_catalog.rs"]
mod catalog;
#[path = "integration_cleaner.rs"]
mod cleaner;
#[path = "integration_contracts.rs"]
mod contracts;
#[path = "integration_gateway.rs"]
mod gateway;
#[path = "integration_history.rs"]
mod history;
#[path = "integration_internet.rs"]
mod internet;
#[path = "integration_knowledge.rs"]
mod knowledge;
#[path = "integration_links.rs"]
mod links;
#[path = "integration_manual.rs"]
mod manual;
#[path = "integration_materials.rs"]
mod materials;
#[path = "integration_models.rs"]
mod models;
#[path = "integration_monitor.rs"]
mod monitor;
#[path = "integration_records.rs"]
mod records;
#[path = "integration_results.rs"]
mod results;
#[path = "integration_sections.rs"]
mod sections;
#[path = "integration_streams.rs"]
mod streams;
#[path = "integration_transfers.rs"]
mod transfers;

pub(super) use browse::owui_set_pin;
pub(super) use catalog::mcp_catalog_limit;
pub(super) use cleaner::cleaner_submit;
pub(super) use gateway::{gateway_prepare, gateway_socket};
pub(super) use history::mcp_section_status;
pub(super) use knowledge::knowledge_sheet;
pub(super) use links::owui_connect_socket;
pub(super) use streams::{forward_cleaner, mcp_file_bytes, owui_stream_file};
pub(super) use transfers::mcp_release_media;

pub(super) async fn close(io: &Io, session: &Value, result: PyResult<Value>) -> PyResult<Value> {
    io.wait(|py| session.bind(py).call_method0("close")).await?;
    result
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    crate::owui_requests::submission::register_posts(m)?;
    contracts::register(m)?;
    materials::register(m)?;
    browse::register(m)?;
    records::register(m)?;
    accounts::register(m)?;
    manual::register(m)?;
    results::register(m)?;
    sections::register(m)?;
    models::register(m)?;
    cleaner::register(m)?;
    gateway::register(m)?;
    knowledge::register(m)?;
    assistant::register(m)?;
    internet::register(m)?;
    monitor::register(m)?;
    streams::register(m)?;
    links::register(m)?;
    catalog::register(m)?;
    history::register(m)?;
    transfers::register(m)
}
