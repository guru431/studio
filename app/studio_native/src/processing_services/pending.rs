//! Один снимок занятости карты на шаг задачи, включая работу без цикла asyncio.
use crate::{
    card_snapshot::{CardEntries, card_tick},
    gallery_history::card_videos,
    gpu_jobs::card_jobs,
    sqlite::Obj,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use pyo3::types::PyList;

#[pyfunction]
fn card_collect(py: Python<'_>) -> PyResult<Py<PyList>> {
    let chat = py.import("chat")?;
    let images = py.import("images")?;
    let ocr = py.import("ocr")?;
    let translation = py.import("translate")?;
    let app = py.import("card")?;
    let collector = CardEntries::new(
        py,
        app.getattr("Entry")?.unbind(),
        py.import("httpx")?.getattr("URL")?.unbind(),
        py.import("sections")?.getattr("is_local")?.unbind(),
    );
    let rows = collector.rows.clone_ref(py);
    let videos = card_videos(
        &py.import("state")?.getattr("DB")?,
        &py.import("connections")?.getattr("get")?,
        &py.import("fastapi")?.getattr("HTTPException")?,
    )?;
    let stages = (
        py.import("transcripts")?.getattr("JOBS")?.cast_into()?,
        py.import("speeches")?.getattr("JOBS")?.cast_into()?,
        ocr.getattr("JOBS")?.cast_into()?,
        translation.getattr("JOBS")?.cast_into()?,
    );
    card_jobs(
        images.getattr("JOBS")?.cast()?,
        &videos.into_bound_py_any(py)?,
        stages,
        chat.getattr("STREAMS")?.cast()?,
        (
            images.getattr("TEXT_KINDS")?,
            ocr.getattr("QUEUED")?.extract()?,
            translation.getattr("QUEUED")?.extract()?,
            translation.getattr("SCANNING")?.extract()?,
        ),
        &py.import("clock")?.getattr("NOW")?,
        Bound::new(py, collector)?.as_any(),
    )?;
    Ok(rows)
}

#[pyfunction]
fn card_job_info<'py>(section: &Obj<'py>, job_id: &Obj<'py>) -> PyResult<Option<Obj<'py>>> {
    let py = section.py();
    let app = py.import("card")?;
    let aio = py.import("asyncio")?;
    let task = match aio.call_method0("current_task") {
        Err(e) if e.is_instance_of::<PyRuntimeError>(py) => py.None().into_bound(py),
        result => result?,
    };
    let (tick, entry) = card_tick(
        &app.getattr("_TICK")?,
        &task,
        &app.getattr("status")?,
        section,
        job_id,
    )?;
    if let Some(tick) = tick {
        // _forget сравнивает объекты по идентичности. Более новый снимок другой задачи остаётся.
        let tick = tick.into_pyobject(py)?;
        app.setattr("_TICK", &tick)?;
        aio.call_method0("get_running_loop")?
            .call_method1("call_soon", (app.getattr("_forget")?, tick))?;
    }
    Ok(entry)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(card_collect, m)?)?;
    m.add_function(wrap_pyfunction!(card_job_info, m)?)
}
