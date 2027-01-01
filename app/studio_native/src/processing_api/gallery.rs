//! Очереди галереи и общий выбор между карточкой MCP и локальной записью.
use crate::{
    async_task::{Task, Value},
    gallery_history::{
        photo_history_entry, photo_recover, photo_restore_queue, photo_store, video_history_entry,
        video_poll_groups,
    },
    gallery_inputs::{gallery_text_status, gallery_variants},
    gallery_operations::video_start_tasks,
    gallery_requests::photo_delete_record,
    gallery_tasks::{photo_model, video_profile},
    photo_delivery::video_refusal,
    photo_execution::photo_start_queues,
    sqlite::Obj,
    translation_intake::fail,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

#[pyfunction]
#[pyo3(signature=(user_id, format_, capability=""))]
fn photo_operation<'py>(
    py: Python<'py>,
    user_id: i64,
    format_: &str,
    capability: &str,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    let app = py.import("images")?;
    let profiles = app.getattr("model_options")?;
    for conn in app
        .call_method1("_photo_gateways", (user_id,))?
        .try_iter()?
    {
        let conn = conn?;
        let options = profiles.call_method1("for_section", (&conn, "photo"))?;
        if let Some(model) = photo_model(options.cast()?, format_, capability)? {
            return Ok((conn, model));
        }
    }
    fail(
        &app.getattr("HTTPException")?,
        409,
        "no_gateway",
        "настройте модель для этого действия в разделе «Фото»",
    )
}

#[pyfunction]
fn photo_store_job(job: &Obj<'_>) -> PyResult<()> {
    let app = job.py().import("images")?;
    if photo_store(
        &app.getattr("state")?.getattr("DB")?,
        job,
        &app.getattr("TEXT_KINDS")?,
        &app.getattr("RESTARTING")?,
    )? {
        app.getattr("push")?
            .call_method1("job_finished", ("images", job.getattr("id")?))?;
    }
    Ok(())
}

#[pyfunction]
fn photo_restart(py: Python<'_>) -> PyResult<()> {
    let app = py.import("images")?;
    let (failed, again) = photo_recover(
        &app.getattr("state")?.getattr("DB")?,
        app.getattr("clock")?.call_method0("NOW")?.extract()?,
        app.getattr("RESUME_SEC")?.extract()?,
        &app.getattr("INTERRUPTED")?,
        &app.getattr("RESTARTING")?,
        &app.getattr("RESUMED")?,
    )?;
    if failed + again > 0 {
        app.getattr("log")?.call_method1(
            "warning",
            (
                "картинки: прервано перезапуском — %d, повторю — %d",
                failed,
                again,
            ),
        )?;
    }
    Ok(())
}

#[pyfunction]
fn photo_resume(py: Python<'_>) -> PyResult<()> {
    let app = py.import("images")?;
    let queues = photo_restore_queue(
        &app.getattr("state")?.getattr("DB")?,
        app.getattr("JOBS")?.cast()?,
        (
            app.getattr("RESUMED")?.extract()?,
            app.getattr("ROUTE_CHANGED")?.extract()?,
        ),
        (
            app.getattr("chains")?.getattr("of_image")?,
            app.getattr("_photo_gateways")?,
            app.getattr("_upscale_mode")?,
            app.getattr("sections")?.getattr("resolve")?,
        ),
        (
            app.getattr("_route")?,
            app.getattr("_mask_allowed")?,
            app.getattr("HTTPException")?,
        ),
        &app.getattr("Job")?,
        &app.getattr("clock")?.getattr("NOW")?,
    )?;
    photo_start_queues(&queues)
}

#[pyfunction]
#[pyo3(signature=(row, with_chain=true))]
fn photo_card<'py>(row: &Obj<'py>, with_chain: bool) -> PyResult<Obj<'py>> {
    let app = row.py().import("images")?;
    let chains = app.getattr("chains")?;
    let card = photo_history_entry(
        row,
        app.getattr("JOBS")?.cast()?,
        with_chain,
        &app.getattr("clock")?.getattr("NOW")?,
        &chains.getattr("of_image")?,
        &chains.getattr("annotate")?,
    )?;
    app.getattr("card")?
        .call_method1("mark", (card, "photo", row))
}

#[pyfunction]
#[pyo3(signature=(row, with_chain=true, steps=None))]
fn video_card<'py>(
    row: &Obj<'py>,
    with_chain: bool,
    steps: Option<Obj<'py>>,
) -> PyResult<Obj<'py>> {
    let py = row.py();
    let app = py.import("videos")?;
    let chains = app.getattr("chains")?;
    let steps = steps.unwrap_or_else(|| py.None().into_bound(py));
    let card = video_history_entry(
        row,
        with_chain,
        &steps,
        &app.getattr("ACTIVE")?,
        &app.getattr("clock")?.getattr("NOW")?,
        &chains.getattr("of_video")?,
        &chains.getattr("annotate")?,
    )?;
    card.call_method1(
        "update",
        (app.call_method1("transfer_status", (row.get_item("id")?,))?,),
    )?;
    app.getattr("card")?
        .call_method1("mark", (card, "video", row))
}

#[pyfunction]
fn gallery_item_status<'py>(uid: i64, id: &Obj<'py>, video: bool) -> PyResult<Obj<'py>> {
    let py = id.py();
    let (app, query, render, lookup) = if video {
        (py.import("videos")?, "_mcp_video", "_mcp_video_out", "job")
    } else {
        (
            py.import("images")?,
            "_mcp_photo_row",
            "_mcp_photo_out",
            "status",
        )
    };
    let args = PyDict::new(py);
    args.set_item(lookup, true)?;
    let remote = app.call_method(query, (uid, id), Some(&args))?;
    let found = if video {
        !remote.is_none()
    } else {
        remote.is_truthy()?
    };
    if found {
        app.call_method1(render, (remote,))
    } else {
        app.call_method1("_out", (app.call_method1("_row", (uid, id))?,))
    }
}

#[pyfunction]
fn photo_variants_request<'py>(uid: i64, id: &Obj<'py>) -> PyResult<Bound<'py, PyDict>> {
    let app = id.py().import("images")?;
    let remote = app.call_method1("_mcp_photo_row", (uid, id))?;
    let found = remote.is_truthy()?;
    let row = if found {
        remote
    } else {
        app.call_method1("_row", (uid, id))?
    };
    gallery_variants(
        &app.getattr("state")?.getattr("DB")?,
        uid,
        id,
        &row,
        found,
        app.getattr("VARIANTS_MAX")?.extract()?,
        &app.getattr("_out")?,
    )
}

#[pyfunction]
fn photo_prompt_status<'py>(
    job_id: &Obj<'py>,
    request: &Obj<'py>,
    kind: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let app = job_id.py().import("images")?;
    app.call_method0("_prune")?;
    gallery_text_status(
        &app.getattr("JOBS")?.call_method1("get", (job_id,))?,
        &request.getattr("state")?.getattr("user")?.getattr("id")?,
        kind,
        &app.getattr("clock")?.getattr("NOW")?,
        &app.getattr("TEXT_WORDS")?,
        (
            app.getattr("HTTPException")?,
            app.getattr("_status")?,
            app.getattr("JSONResponse")?,
        ),
    )
}

#[pyfunction]
fn photo_active_prompt(py: Python<'_>, uid: i64) -> PyResult<Bound<'_, PyDict>> {
    let app = py.import("images")?;
    let job = app.call_method1("text_job", (uid,))?;
    if job.is_none() {
        return Ok(PyDict::new(py));
    }
    let status = app
        .call_method1("_status", (&job,))?
        .cast_into::<PyDict>()?
        .copy()?;
    status.set_item("source_media_id", job.getattr("source_media_id")?)?;
    Ok(status)
}

#[pyfunction]
fn photo_trash_request(uid: i64, id: &Obj<'_>) -> PyResult<()> {
    let app = id.py().import("images")?;
    if photo_delete_record(
        &app.getattr("state")?.getattr("DB")?,
        uid,
        id,
        &app.getattr("JOBS")?,
        &app.getattr("TERMINAL")?,
        (
            app.getattr("_mcp_photo_row")?,
            app.getattr("_mcp_photo_out")?,
            app.getattr("_row")?,
            app.getattr("clock")?.getattr("NOW")?,
        ),
        &app.getattr("HTTPException")?,
    )? {
        app.getattr("log")?
            .call_method1("info", ("картинка %s: в корзине", super::prefix(id)?))?;
    }
    Ok(())
}

#[pyfunction]
fn video_check_profile(conn: &Obj<'_>, body: &Obj<'_>) -> PyResult<()> {
    let app = conn.py().import("videos")?;
    let profile = app
        .getattr("model_options")?
        .call_method1("get", (conn, "video", body.getattr("model")?))?;
    if let Some(detail) = video_profile(body, profile.cast()?)? {
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (422, detail))?,
        ));
    }
    Ok(())
}

#[pyfunction]
fn video_gateway_refusal<'py>(r: &Obj<'py>, conn: &Obj<'py>) -> PyResult<Obj<'py>> {
    let app = r.py().import("videos")?;
    let code = r.getattr("status_code")?.extract()?;
    let gateway = app.getattr("upstream")?;
    let message = if code == 429 {
        gateway.call_method1("message", (r,))?
    } else {
        gateway.call_method1("gateway_error", (r, conn))?
    };
    app.call_method1("HTTPException", video_refusal(code, &message)?)
}

#[pyfunction]
fn video_fail_request(row: Value, detail: Value, conn: Value) -> Task {
    Task::new(move |io| async move {
        let id = Python::attach(|py| -> PyResult<_> {
            let app = py.import("videos")?;
            let id = row.bind(py).get_item("id")?;
            if app
                .call_method1("_settle", (&id, "failed", detail))?
                .is_truthy()?
            {
                app.getattr("log")?
                    .call_method1("info", ("ролик %s: не получился", super::prefix(&id)?))?;
            }
            Ok(id.unbind())
        })?;
        if !Python::attach(|py| conn.is_none(py)) {
            io.wait(|py| {
                py.import("videos")?.call_method1(
                    "_drop_quietly",
                    (conn, row.bind(py).get_item("gateway_id")?, id),
                )
            })
            .await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn video_start_pass(py: Python<'_>) -> PyResult<Bound<'_, PyList>> {
    let app = py.import("videos")?;
    let now = app.getattr("clock")?.call_method0("NOW")?.extract()?;
    let watching = app.getattr("WATCHING")?;
    let groups = video_poll_groups(
        &app.getattr("state")?.getattr("DB")?,
        app.getattr("BOOT")?.extract()?,
        now,
        app.getattr("SEND_STALE_SEC")?.extract()?,
        app.getattr("WHERE_ACTIVE")?.extract()?,
        (
            app.getattr("PAUSED")?.cast_into()?,
            watching.clone().cast_into()?,
            app.getattr("_TURNS")?,
        ),
        app.getattr("POLL_MAX")?.extract()?,
    )?;
    video_start_tasks(
        &groups,
        &watching,
        &app.getattr("asyncio")?.getattr("create_task")?,
        &app.getattr("_poll_rows")?,
    )
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(photo_operation, m)?)?;
    m.add_function(wrap_pyfunction!(photo_store_job, m)?)?;
    m.add_function(wrap_pyfunction!(photo_restart, m)?)?;
    m.add_function(wrap_pyfunction!(photo_resume, m)?)?;
    m.add_function(wrap_pyfunction!(photo_card, m)?)?;
    m.add_function(wrap_pyfunction!(video_card, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_item_status, m)?)?;
    m.add_function(wrap_pyfunction!(photo_variants_request, m)?)?;
    m.add_function(wrap_pyfunction!(photo_prompt_status, m)?)?;
    m.add_function(wrap_pyfunction!(photo_active_prompt, m)?)?;
    m.add_function(wrap_pyfunction!(photo_trash_request, m)?)?;
    m.add_function(wrap_pyfunction!(video_check_profile, m)?)?;
    m.add_function(wrap_pyfunction!(video_gateway_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(video_fail_request, m)?)?;
    m.add_function(wrap_pyfunction!(video_start_pass, m)?)
}
