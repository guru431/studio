//! Асинхронная обработка медиа, документов и звука.
use crate::{async_task::Value, sqlite::Obj};
use pyo3::prelude::*;

#[path = "audio_conversion.rs"]
mod audio_conversion;
#[path = "audio_sessions.rs"]
mod audio_sessions;
#[path = "document_delivery.rs"]
pub(super) mod document_delivery;
#[path = "media_channels.rs"]
mod media_channels;

#[path = "media_writes.rs"]
mod media_writes;

#[path = "media_delivery.rs"]
pub(super) mod media_delivery;

#[path = "gallery_intake.rs"]
mod gallery_intake;

#[path = "photo_requests.rs"]
pub(super) mod photo_requests;
#[path = "processing_queues.rs"]
mod processing_queues;
#[path = "processing_uploads.rs"]
mod processing_uploads;
#[path = "processing_workers.rs"]
pub(super) mod processing_workers;
#[path = "speech_exchange.rs"]
mod speech_exchange;
#[path = "spoken_requests.rs"]
mod spoken_requests;
#[path = "video_monitor.rs"]
mod video_monitor;
#[path = "voice_requests.rs"]
mod voice_requests;
#[path = "workbench_requests.rs"]
mod workbench_requests;

fn prefix(id: &Obj<'_>) -> PyResult<String> {
    Ok(id.extract::<&str>()?.chars().take(8).collect())
}

fn network_error(py: Python<'_>, e: &PyErr) -> PyResult<bool> {
    Ok(
        e.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?)
            || e.is_instance(py, &py.import("upstream")?.getattr("UpstreamRefused")?),
    )
}

fn end_binding(binding: &Value) -> PyResult<()> {
    Python::attach(|py| {
        binding.call_method1(py, "__exit__", (py.None(), py.None(), py.None()))?;
        Ok(())
    })
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    audio_conversion::register(m)?;
    audio_sessions::register(m)?;
    document_delivery::register(m)?;
    media_channels::register(m)?;
    media_writes::register(m)?;
    media_delivery::register(m)?;
    gallery_intake::register(m)?;
    video_monitor::register(m)?;
    photo_requests::register(m)?;
    processing_uploads::register(m)?;
    processing_workers::register(m)?;
    speech_exchange::register(m)?;
    spoken_requests::register(m)?;
    voice_requests::register(m)?;
    workbench_requests::register(m)?;
    processing_queues::register(m)
}
