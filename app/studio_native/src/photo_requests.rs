//! Освобождение слотов фото, получение изображений и текстовых ответов.
use super::{network_error, prefix};
use crate::{
    async_task::{Task, Value},
    gallery_execution::PhotoRelease,
    gallery_requests::{photo_begin_text, photo_finish_text, photo_read_result, photo_slot_plan},
    photo::photo_payload,
    photo_delivery::photo_transport,
    photo_execution::photo_gateway_failure,
    sqlite::Obj,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyTimeoutError;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyfunction]
fn photo_release_card(request: Value) -> Task {
    Task::new(move |io| async move {
        let plan = Python::attach(|py| {
            let now = py
                .import("asyncio")?
                .call_method0("get_running_loop")?
                .getattr("time")?;
            PhotoRelease::new(
                request.bind(py),
                &now,
                py.import("images")?
                    .getattr("RELEASE_BUDGET_SEC")?
                    .extract()?,
            )
        })?;
        let slots: Vec<(Value, Value, bool)> = Python::attach(|py| plan.targets.extract(py))?;
        for (name, slot, description) in slots {
            let result = io
                .wait(|py| {
                    let app = py.import("images")?;
                    let (action, id) = if description {
                        ("release_description", &name)
                    } else {
                        ("release", &slot)
                    };
                    app.call_method1(
                        "_release_before",
                        (plan.deadline, app.getattr(action)?, &plan.conn, id),
                    )
                })
                .await;
            Python::attach(|py| {
                let response = match result {
                    Err(e) if e.is_instance_of::<PyTimeoutError>(py) || network_error(py, &e)? => {
                        e.into_value(py).into_any()
                    }
                    other => other?,
                };
                plan.accept(name.bind(py), response.bind(py))
            })?;
        }
        if let Some(name) = Python::attach(|py| plan.ocr(py))? {
            let result = io
                .wait(|py| {
                    py.import("images")?.call_method1(
                        "_release_before",
                        (
                            plan.deadline,
                            py.import("ocr")?.getattr("release_now")?,
                            &plan.conn,
                        ),
                    )
                })
                .await;
            Python::attach(|py| {
                let response = match result {
                    Err(e) if e.is_instance_of::<PyTimeoutError>(py) => e.into_value(py).into_any(),
                    other => other?,
                };
                plan.accept(name.into_pyobject(py)?.as_any(), response.bind(py))
            })?;
        }
        Python::attach(|py| plan.finish(py).map(|result| result.into_any().unbind()))
    })
}

#[pyfunction]
fn photo_prepare_slots(conn: Value, job: Value, strict: bool) -> Task {
    Task::new(move |io| async move {
        let slots = Python::attach(|py| -> PyResult<Vec<Value>> {
            let targets = py
                .import("images")?
                .call_method1("release_targets", (&conn,))?;
            let mut slots = targets.cast::<PyDict>()?.keys().extract::<Vec<Value>>()?;
            if !job.is_none(py) && !strict {
                let current = job
                    .bind(py)
                    .getattr("options")?
                    .call_method1("get", ("release_id",))?;
                if !current.is_none() {
                    let current = current.extract::<&str>()?;
                    slots.retain(|slot| slot.bind(py).extract::<&str>().ok() != Some(current));
                }
            }
            Ok(slots)
        })?;
        for slot in slots {
            let response = io
                .wait(|py| py.import("images")?.call_method1("release", (&conn, slot)))
                .await?;
            Python::attach(|py| -> PyResult<()> {
                if job.is_none(py) {
                    return Ok(());
                }
                let status = response.bind(py).getattr("status_code")?;
                if status.eq(200)? {
                    return Ok(());
                }
                let app = py.import("images")?;
                if strict {
                    let reason = py
                        .import("upstream")?
                        .call_method1("gateway_error", (&response, &conn))?;
                    let detail = format!("не удалось подготовить карту: {reason}");
                    return Err(PyErr::from_value(
                        app.call_method1("JobError", ("release", detail))?,
                    ));
                }
                if !status.eq(409)? {
                    let id = prefix(&job.bind(py).getattr("id")?)?;
                    app.getattr("log")?.call_method1(
                        "info",
                        ("задание %s: release другой модели — код %s", id, status),
                    )?;
                }
                Ok(())
            })?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

fn timeout<'py>(job: &Obj<'py>, app: &Obj<'py>) -> PyResult<Obj<'py>> {
    let timeout = job.getattr("options")?.call_method1("get", ("timeout",))?;
    if timeout.is_truthy()? {
        Ok(timeout)
    } else {
        app.getattr("GENERATE_TIMEOUT_SEC")
    }
}

#[pyfunction]
fn photo_generate(job: Value, text: bool) -> Task {
    Task::new(move |io| async move {
        let (conn, external, payload) = Python::attach(|py| -> PyResult<_> {
            let job = job.bind(py);
            let conn = job.getattr("conn")?;
            let external = !text && !conn.getattr("kind")?.eq("srvllm")?;
            let payload = if text {
                py.None()
            } else {
                let app = py.import("images")?;
                let sizes = app.getattr("EXTERNAL_SIZES")?;
                photo_payload(job, if external { Some(sizes.cast()?) } else { None })?
                    .into_any()
                    .unbind()
            };
            Ok((conn.unbind(), external, payload))
        })?;
        if !external {
            io.wait(|py| {
                py.import("images")?
                    .call_method1("_prepare_slots", (&conn, &job, text))
            })
            .await?;
        }
        let (timeout, route, args) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("images")?;
            let job = job.bind(py);
            let (timeout, route, fields) = if text {
                let data = photo_begin_text(
                    job,
                    app.getattr("DESCRIPTION_PROMPT")?.extract()?,
                    app.getattr("TRANSLATION_PROMPT")?.extract()?,
                    app.getattr("TRANSLATION_MAX_TOKENS")?.extract()?,
                    &app.getattr("JobError")?,
                )?;
                (
                    timeout(job, app.as_any())?,
                    "/images/descriptions",
                    obj!(py,"json"=>data),
                )
            } else if external {
                let none = py.None();
                let (route, fields) = photo_transport(
                    payload.bind(py),
                    &job.getattr("image")?,
                    none.bind(py),
                    none.bind(py),
                )?;
                let timeout = timeout(job, app.as_any())?;
                fields.set_item("timeout", &timeout)?;
                (timeout, route, fields)
            } else {
                photo_slot_plan(
                    job,
                    payload.bind(py),
                    &app.getattr("GENERATE_TIMEOUT_SEC")?,
                    &app.getattr("_upscale_mode")?,
                    &app.getattr("JobError")?,
                )?
            };
            Ok((timeout.unbind(), route, fields.unbind()))
        })?;
        let response = io
            .wait(|py| {
                if external {
                    let url = conn.bind(py).getattr("base_url")?.add(route)?;
                    py.import("upstream")?.call_method(
                        "request",
                        (&conn, "POST", url),
                        Some(args.bind(py)),
                    )
                } else {
                    py.import("images")?.call_method(
                        "_slot",
                        (&conn, route, &timeout),
                        Some(args.bind(py)),
                    )
                }
            })
            .await;
        let reply = Python::attach(|py| match response {
            Err(e) if network_error(py, &e)? => {
                let timeout = if text { py.None() } else { timeout };
                Err(PyErr::from_value(photo_gateway_failure(
                    conn.bind(py),
                    e.value(py),
                    timeout.bind(py),
                    false,
                )?))
            }
            other => other,
        })?;
        if text {
            return Python::attach(|py| {
                let app = py.import("images")?;
                photo_finish_text(
                    job.bind(py),
                    reply.bind(py),
                    py.import("upstream")?.as_any(),
                    app.getattr("TEXT_WORDS")?.cast()?,
                    &app.getattr("JobError")?,
                )?;
                Ok(py.None())
            });
        }
        let (png, seed): (Value, Value) = Python::attach(|py| {
            let app = py.import("images")?;
            photo_read_result(
                reply.bind(py),
                conn.bind(py),
                py.import("upstream")?.as_any(),
                &app.getattr("_png")?,
                external,
                &app.getattr("JobError")?,
            )?
            .extract()
        })?;
        if external {
            let mime = io
                .wait(|py| {
                    py.import("asyncio")?.call_method1(
                        "to_thread",
                        (py.import("images")?.getattr("_picture")?, &png),
                    )
                })
                .await?;
            return Python::attach(|py| (png, py.None(), mime).into_py_any(py));
        }
        io.wait(|py| {
            let job = job.bind(py);
            py.import("asyncio")?.call_method1(
                "to_thread",
                (
                    py.import("images")?
                        .getattr("core")?
                        .getattr("photo_apply_edit")?,
                    png,
                    job.getattr("image")?,
                    job.getattr("mask")?,
                    seed,
                ),
            )
        })
        .await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(photo_prepare_slots, m)?)?;
    m.add_function(wrap_pyfunction!(photo_release_card, m)?)?;
    m.add_function(wrap_pyfunction!(photo_generate, m)?)
}
