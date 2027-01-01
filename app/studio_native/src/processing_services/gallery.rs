//! Снятие заданий у шлюза, восстановление незавершённых запросов и уборка продолжения видео.
use super::records::discard;
use crate::{
    async_task::{Task, Value},
    gallery_flow::video_repeat_limit,
    gallery_operations::video_gateway_list,
    gallery_replay::photo_shutdown,
    gallery_requests::photo_cancel_series,
    gallery_runtime::photo_launch_text,
    gallery_state::photo_tasks,
    photo_execution::photo_gateway_failure,
    processing_flows::photo_requests::prepare_slots,
    video_flow::continue_video,
    video_jobs::{VideoRepeats, run_repeats},
    video_transfer::{video_drop_result, video_resume_action},
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyException, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PySet, PyTuple};

fn refused(py: Python<'_>, error: &PyErr) -> PyResult<bool> {
    Ok(
        error.is_instance(py, &py.import("httpx")?.getattr("HTTPError")?)
            || error.is_instance(py, &py.import("upstream")?.getattr("UpstreamRefused")?),
    )
}

#[pyfunction]
fn video_drop_request(row: Value) -> Task {
    Task::new(move |io| async move {
        let lookup = Python::attach(|py| -> PyResult<_> {
            let conn = py.import("videos")?.call_method1("_connection", (&row,))?;
            if conn.is_none() {
                return Ok(None);
            }
            let gateway = row.bind(py).get_item("gateway_id")?;
            if !gateway.is_truthy()? {
                return Ok(None);
            }
            Ok(Some(video_remove_gateway(
                conn.unbind(),
                gateway.unbind(),
                None,
            )))
        })?;
        match lookup {
            Some(task) => super::workers::nested(&io, task).await,
            None => Ok(Python::attach(|py| py.None())),
        }
    })
}

#[pyfunction]
fn receive_video(response: Value, row: Value, conn: Value, name: Value) -> Task {
    super::delivery::video_receive_download(row, conn, name, response)
}

#[pyfunction]
fn read_video(_timer: Value, row: Value, conn: Value, name: Value, url: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("videos")?;
            let options = obj!(py,"timeout"=>app.getattr("VIDEO_TIMEOUT_SEC")?);
            let stream = app.getattr("upstream")?.call_method(
                "stream",
                (&conn, "GET", url),
                Some(&options),
            )?;
            let receive = wrap_pyfunction!(receive_video, py)?;
            py.import("studio_native")?
                .call_method1("within", (stream, receive, row, conn, name))
        })
        .await
    })
}

#[pyfunction]
fn video_download_request(row: Value, conn: Value, name: Value) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let app = py.import("videos")?;
            let url = app.call_method1(
                "_url",
                (&conn, row.bind(py).get_item("gateway_id")?, "/content"),
            )?;
            let timer = app
                .getattr("clock")?
                .call_method1("TIMEOUT", (app.getattr("FETCH_SEC")?,))?;
            let read = wrap_pyfunction!(read_video, py)?;
            py.import("studio_native")?
                .call_method1("within", (timer, read, row, conn, name, url))
        })
        .await
    })
}

#[pyfunction]
fn photo_release_before(deadline: f64, operation: Value, args: Vec<Value>) -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let aio = py.import("images")?.getattr("asyncio")?;
            if aio
                .call_method0("get_running_loop")?
                .call_method0("time")?
                .ge(deadline)?
            {
                return Err(PyTimeoutError::new_err(()));
            }
            let timer = aio.call_method1("timeout_at", (deadline,))?.unbind();
            let mut fields = vec![timer, operation];
            fields.extend(args);
            py.import("studio_native")?
                .call_method1("scoped", PyTuple::new(py, fields)?)
        })
        .await
    })
}

#[pyfunction]
fn video_remove_gateway(conn: Value, gateway: Value, quiet: Option<String>) -> Task {
    Task::new(move |io| async move {
        let reply = io
            .wait(|py| {
                py.import("videos")?
                    .call_method1("_gateway_delete", (&conn, gateway))
            })
            .await;
        Python::attach(|py| {
            let response = match reply {
                Err(e) => {
                    let expected = if quiet.is_some() {
                        e.is_instance_of::<PyException>(py)
                    } else {
                        refused(py, &e)?
                    };
                    if !expected {
                        return Err(e);
                    }
                    e.into_value(py).into_any()
                }
                Ok(response) => response,
            };
            video_drop_result(conn.bind(py), response.bind(py), quiet.as_deref())?.into_py_any(py)
        })
    })
}

#[pyfunction]
fn video_list_gateway(conn: Value) -> Task {
    Task::new(move |io| async move {
        let reply = io
            .wait(|py| {
                let app = py.import("videos")?;
                let url = app
                    .getattr("connections")?
                    .call_method1("slot_url", (&conn, "/videos"))?;
                app.getattr("upstream")?.call_method(
                    "request",
                    (conn, "GET", url),
                    Some(&obj!(py, "timeout"=>app.getattr("ADOPT_TIMEOUT_SEC")?)),
                )
            })
            .await;
        Python::attach(|py| {
            let response = match reply {
                Err(e) if refused(py, &e)? => return Ok(py.None()),
                other => other?,
            };
            video_gateway_list(
                response.bind(py),
                &py.import("upstream")?.getattr("json_body")?,
            )?
            .into_py_any(py)
        })
    })
}

#[pyfunction]
fn video_resume_gateway(row: Value, conn: Value) -> Task {
    Task::new(move |io| async move {
        let listing = io
            .wait(|py| py.import("videos")?.call_method1("_listing", (&conn,)))
            .await?;
        let action = Python::attach(|py| {
            video_resume_action(
                &py.import("state")?.getattr("DB")?,
                row.bind(py),
                conn.bind(py),
                listing.bind(py),
            )
            .map(|task| task.map(Bound::unbind))
        })?;
        if let Some(action) = action {
            io.wait(|py| Ok(action.into_bound(py))).await?;
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn video_advance_sequence(row: Value, conn: Value, current: Value) -> Task {
    Task::new(move |io| async move {
        let (uid, joined, image, owned) = Python::attach(|py| -> PyResult<_> {
            let audio = py.import("audio")?;
            let uid = row.bind(py).get_item("user_id")?.extract::<i64>()?;
            let joined = audio.call_method1("temp", (".mp4",))?;
            let image = audio.call_method1("temp", (".png",))?;
            Ok((
                uid,
                joined.unbind(),
                image.unbind(),
                PySet::new(py, [&current])?.unbind(),
            ))
        })?;
        let (video, frame, files) = Python::attach(|py| {
            (
                joined.clone_ref(py),
                image.clone_ref(py),
                owned.clone_ref(py).into_any(),
            )
        });
        let result = continue_video(io.clone(), row, conn, current, video, frame, files).await;
        io.wait(|py| {
            py.import("audio")?
                .call_method1("remove_temp", (joined, image))
        })
        .await?;
        let files = Python::attach(|py| owned.bind(py).iter().map(Bound::unbind).collect());
        discard(&io, uid, files, "videos", "_forget").await?;
        result
    })
}

#[pyfunction]
fn photo_cancel_request(uid: i64, id: Value) -> Task {
    Task::new(move |io| async move {
        let remote = || {
            Python::attach(|py| {
                py.import("images")?
                    .call_method(
                        "_mcp_photo_row",
                        (uid, &id),
                        Some(&obj!(py, "status"=>true)),
                    )
                    .map(Bound::unbind)
            })
        };
        let row = remote()?;
        if Python::attach(|py| row.is_truthy(py))? {
            io.wait(|py| {
                py.import("mcp_sections")?.call_method1(
                    "cancel_gallery",
                    (uid, "photo", row.bind(py).get_item("mcp_job_id")?),
                )
            })
            .await?;
            let current = remote()?;
            return Python::attach(|py| {
                let item = py
                    .import("images")?
                    .call_method1("_mcp_photo_out", (current,))?;
                Ok(obj!(py, "state"=>item.get_item("state")?)
                    .into_any()
                    .unbind())
            });
        }
        // У серии снимается и оставшаяся очередь после завершения выбранного кадра.
        Python::attach(|py| {
            let app = py.import("images")?;
            photo_cancel_series(
                uid,
                id.bind(py),
                &app.getattr("JOBS")?,
                &app.getattr("_prune")?,
                &app.getattr("_row")?,
                &app.getattr("_cancel")?,
            )?
            .into_py_any(py)
        })
    })
}

#[pyfunction]
fn photo_settle_owner(uid: Value) -> Task {
    Task::new(move |io| async move {
        let now = || {
            Python::attach(|py| -> PyResult<f64> {
                py.import("clock")?.call_method0("NOW")?.extract()
            })
        };
        let deadline = now()?
            + Python::attach(|py| -> PyResult<f64> {
                py.import("images")?.getattr("SETTLE_SEC")?.extract()
            })?;
        loop {
            let empty = Python::attach(|py| {
                let jobs = py
                    .import("images")?
                    .getattr("JOBS")?
                    .call_method0("values")?;
                photo_tasks(&jobs, Some(uid.bind(py))).map(|tasks| tasks.is_empty())
            })?;
            if empty || now()? >= deadline {
                return Python::attach(|py| empty.into_py_any(py));
            }
            io.wait(|py| py.import("clock")?.call_method1("SLEEP", (1,)))
                .await?;
        }
    })
}

#[pyfunction]
fn photo_stop_all() -> Task {
    Task::new(move |io| async move {
        io.wait(|py| {
            let jobs = py
                .import("images")?
                .getattr("JOBS")?
                .call_method0("values")?;
            let tasks = photo_tasks(&jobs, None)?;
            // Одна задача может обслуживать целую серию.
            for task in tasks.iter() {
                task.call_method0("cancel")?;
            }
            let pending = PyTuple::new(py, tasks.iter().collect::<Vec<_>>())?;
            py.import("asyncio")?.call_method(
                "gather",
                pending,
                Some(&obj!(py, "return_exceptions"=>true)),
            )
        })
        .await?;
        Python::attach(|py| {
            let app = py.import("images")?;
            photo_shutdown(
                &app.getattr("JOBS")?.call_method0("values")?,
                app.getattr("INTERRUPTED")?.extract()?,
                app.getattr("RESTARTING")?.extract()?,
                &py.import("clock")?.getattr("NOW")?,
                &app.getattr("_store")?,
            )?;
            Ok(py.None())
        })
    })
}

#[pyfunction]
fn photo_release_slots(conn: Value, job: Value, strict: bool) -> Task {
    Task::new(move |io| async move {
        let (budget, connection) = Python::attach(|py| -> PyResult<_> {
            Ok((
                py.import("images")?
                    .getattr("RELEASE_BUDGET_SEC")?
                    .extract()?,
                conn.clone_ref(py),
            ))
        })?;
        let result = super::listeners::timeout(&io, budget, |_| {
            prepare_slots(io.clone(), connection, job, strict)
        })
        .await;
        Python::attach(|py| match result {
            Ok(_) => true.into_py_any(py),
            Err(e) if e.is_instance_of::<PyTimeoutError>(py) || refused(py, &e)? => {
                if strict {
                    let error = photo_gateway_failure(
                        conn.bind(py),
                        e.value(py),
                        &py.None().into_bound(py),
                        true,
                    )?;
                    return Err(PyErr::from_value(error));
                }
                false.into_py_any(py)
            }
            Err(e) => Err(e),
        })
    })
}

#[pyfunction]
fn photo_release_description(conn: Value, model: Value) -> Task {
    Task::new(move |io| async move {
        let release_id = Python::attach(|py| -> PyResult<_> {
            let options = py.import("model_options")?;
            let model = if model.is_truthy(py)? {
                model.into_bound(py)
            } else {
                options.call_method1("operation", (&conn, "photo", "description"))?
            };
            if model.is_none() {
                return Ok(None);
            }
            let profile = options.call_method1("get", (&conn, "photo", &model))?;
            let override_id = profile.call_method1("get", ("release_id",))?;
            let id = if override_id.is_truthy()? {
                override_id
            } else {
                options.call_method1("api_id", (&conn, "photo", model))?
            };
            Ok(Some(id.unbind()))
        })?;
        let Some(id) = release_id else {
            return Ok(Python::attach(|py| py.None()));
        };
        io.wait(|py| {
            let app = py.import("images")?;
            let body = obj!(py, "model"=>id);
            app.call_method(
                "_slot",
                (
                    conn,
                    "/images/descriptions/release",
                    app.getattr("SHORT_TIMEOUT_SEC")?,
                ),
                Some(&obj!(py, "json"=>body)),
            )
        })
        .await
    })
}

#[pyfunction]
fn photo_translate_prompt(uid: i64, request: Value) -> Task {
    Task::new(move |io| async move {
        let engine = Python::attach(|py| -> PyResult<_> {
            let app = py.import("images")?;
            let engine = app.call_method1("_photo_operation", (uid, "description", "translate"))?;
            app.call_method1("ensure_idle", (uid,))?;
            Ok(engine.unbind())
        })?;
        let data = io
            .wait(|py| {
                let app = py.import("images")?;
                app.getattr("forms")?
                    .call_method1("read_body", (request, app.getattr("JSON_MAX")?))
            })
            .await?;
        Python::attach(|py| {
            let app = py.import("images")?;
            let body = match app
                .getattr("TranslationIn")?
                .call_method1("model_validate_json", (data,))
            {
                Err(e) if e.is_instance(py, &app.getattr("ValidationError")?) => {
                    let details =
                        obj!(py, "code"=>"input", "message"=>"нужен промпт до 24000 знаков");
                    return Err(PyErr::from_value(
                        app.call_method1("HTTPException", (422, details))?,
                    ));
                }
                result => result?,
            };
            photo_launch_text(
                uid,
                engine.bind(py).extract()?,
                &body.getattr("prompt")?,
                &py.None().into_bound(py),
            )?
            .into_py_any(py)
        })
    })
}

#[pyfunction]
fn video_repeat_upload(uid: i64, id: Value, request: Value) -> Task {
    Task::new(move |io| async move {
        let (remote, limit) = Python::attach(|py| -> PyResult<_> {
            let app = py.import("videos")?;
            let remote = app.call_method1("_mcp_video", (uid, &id))?;
            let limit = video_repeat_limit(
                &remote,
                app.getattr("mcp_sections")?
                    .getattr("UPLOAD_MAX")?
                    .extract()?,
            )?;
            Ok((remote.unbind(), limit))
        })?;
        let data = io
            .wait(|py| {
                py.import("forms")?
                    .call_method1("read_body", (request, limit))
            })
            .await?;
        let series = Python::attach(|py| {
            let app = py.import("videos")?;
            let raw = if data.is_truthy(py)? {
                data.into_bound(py)
            } else {
                PyBytes::new(py, b"{}").into_any()
            };
            let body = match app
                .getattr("RepeatIn")?
                .call_method1("model_validate_json", (raw,))
            {
                Err(e) if e.is_instance(py, &app.getattr("ValidationError")?) => {
                    let message = format!("вариантов — от 1 до {}", app.getattr("REPEAT_MAX")?);
                    let details = obj!(py, "code"=>"input", "message"=>message);
                    return Err(PyErr::from_value(
                        app.call_method1("HTTPException", (422, details))?,
                    ));
                }
                result => result?,
            };
            VideoRepeats::new(uid, id.bind(py), remote.bind(py), &body)
        })?;
        run_repeats(io, series).await
    })
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(video_drop_request, m)?)?;
    m.add_function(wrap_pyfunction!(video_download_request, m)?)?;
    m.add_function(wrap_pyfunction!(photo_release_before, m)?)?;
    m.add_function(wrap_pyfunction!(photo_release_slots, m)?)?;
    m.add_function(wrap_pyfunction!(photo_release_description, m)?)?;
    m.add_function(wrap_pyfunction!(photo_translate_prompt, m)?)?;
    m.add_function(wrap_pyfunction!(video_repeat_upload, m)?)?;
    m.add_function(wrap_pyfunction!(video_remove_gateway, m)?)?;
    m.add_function(wrap_pyfunction!(video_list_gateway, m)?)?;
    m.add_function(wrap_pyfunction!(video_resume_gateway, m)?)?;
    m.add_function(wrap_pyfunction!(video_advance_sequence, m)?)?;
    m.add_function(wrap_pyfunction!(photo_cancel_request, m)?)?;
    m.add_function(wrap_pyfunction!(photo_settle_owner, m)?)?;
    m.add_function(wrap_pyfunction!(photo_stop_all, m)?)
}
