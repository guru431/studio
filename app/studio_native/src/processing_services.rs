//! Управление сеансами воркера и заданиями разделов.
use pyo3::prelude::*;

mod broker;
mod delivery;
mod files;
mod gallery;
mod intake;
mod isolation;
mod job;
mod library;
mod listeners;
mod pending;
mod process;
mod proxy;
mod recording;
mod records;
mod requests;
mod samples;
mod scans;
mod translation;
mod workers;

pub(super) fn prefix(id: &crate::sqlite::Obj<'_>) -> PyResult<String> {
    Ok(id.extract::<&str>()?.chars().take(8).collect())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    broker::register(m)?;
    delivery::register(m)?;
    gallery::register(m)?;
    intake::register(m)?;
    isolation::register(m)?;
    files::register(m)?;
    job::register(m)?;
    library::register(m)?;
    listeners::register(m)?;
    pending::register(m)?;
    proxy::register(m)?;
    records::register(m)?;
    requests::register(m)?;
    samples::register(m)?;
    scans::register(m)?;
    recording::register(m)?;
    translation::register(m)?;
    workers::register(m)?;
    process::register(m)
}
