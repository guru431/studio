//! Итог запроса фото остаётся предварительным до записи файла и проверки отмены.
use crate::{
    async_task::{Io, Task, Value},
    gallery_flow::{photo_cancelled_media, photo_need_input, photo_release_plan},
    gallery_runtime::{photo_cancel_release, photo_next_item, photo_release_step},
    gallery_state::{photo_bind_series, photo_release_wait},
    photo_delivery::photo_settle,
    sqlite::Obj,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::PyDict;

type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);

fn prefix(job: &Obj<'_>) -> PyResult<String> {
    Ok(job
        .getattr("id")?
        .extract::<String>()?
        .chars()
        .take(8)
        .collect())
}

#[pyfunction]
pub(super) fn photo_start_queues(queues: &Bound<'_, PyDict>) -> PyResult<()> {
    let py = queues.py();
    let app = py.import("images")?;
    let operations = app.getattr("operations")?;
    let create = app.getattr("asyncio")?.getattr("create_task")?;
    for (uid, jobs) in queues {
        // Задача наследует эпоху пользователя, чтобы очистка истории прервала будущую запись.
        let binding = operations.call_method1("bind", (uid,))?;
        binding.call_method0("__enter__")?;
        let task = app
            .call_method1("run_series", (&jobs,))
            .and_then(|run| create.call1((run,)));
        binding.call_method1("__exit__", (py.None(), py.None(), py.None()))?;
        photo_bind_series(jobs.cast()?, &task?)?;
        app.getattr("log")?.call_method1(
            "info",
            ("картинки: повтор после перезапуска — %d", jobs.len()?),
        )?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn photo_upscale_request<'py>(uid: i64, fields: &Obj<'py>) -> PyResult<Triple<'py>> {
    let app = fields.py().import("images")?;
    let body = app
        .getattr("UpscaleIn")?
        .call_method1("model_validate", (fields,))?;
    let mode = body.getattr("mode")?;
    let (conn, model): (Obj, Obj) = app
        .call_method1("_photo_operation", (uid, format!("upscale_{mode}")))?
        .extract()?;
    let source = body.getattr("source_media_id")?;
    let policy = app.getattr("protected_policy")?;
    policy.call_method1(
        "require_media",
        (
            uid,
            policy.call_method1("api_model_trusted", (&conn,))?,
            source,
        ),
    )?;
    Ok((conn, model, body))
}

#[pyfunction]
pub(super) fn photo_gateway_failure<'py>(
    conn: &Obj<'py>,
    error: &Obj<'py>,
    timeout: &Obj<'py>,
    preparing: bool,
) -> PyResult<Obj<'py>> {
    let app = conn.py().import("images")?;
    let upstream = app.getattr("upstream")?;
    let http = app.getattr("httpx")?;
    if error.is_instance(&upstream.getattr("UpstreamRefused")?)? {
        let code = if error.is_instance(&upstream.getattr("ConnectionChanged")?)? {
            "connection"
        } else {
            "refused"
        };
        let words = upstream.call_method1("refused_words", (error, conn))?;
        return app.call_method1("JobError", (code, words));
    }
    let service = if conn.getattr("kind")?.eq("srvllm")? {
        "шлюз"
    } else {
        "сервис"
    };
    let kind = error.get_type().name()?;
    let (code, message) = if preparing {
        ("gateway", format!("шлюз недоступен: {kind}"))
    } else if error.is_instance(&http.getattr("TimeoutException")?)? {
        (
            "timeout",
            if timeout.is_none() {
                "шлюз не дождался описания".to_owned()
            } else {
                format!("{service} не ответил за {timeout} с")
            },
        )
    } else if timeout.is_none() {
        ("gateway", "шлюз недоступен".to_owned())
    } else {
        ("gateway", format!("{service} недоступен: {kind}"))
    };
    app.call_method1("JobError", (code, message))
}

#[pyclass(module = "studio_native._core")]
struct PhotoOutcome {
    #[pyo3(get)]
    text: bool,
    success: bool,
    detail: String,
    seed: Py<PyAny>,
}

#[pymethods]
impl PhotoOutcome {
    #[new]
    fn new(job: &Obj<'_>) -> PyResult<Self> {
        let py = job.py();
        let app = py.import("images")?;
        let kind = job.getattr("kind")?;
        let text = app.getattr("TEXT_KINDS")?.contains(&kind)?;
        let detail = if text {
            app.getattr("TEXT_WORDS")?
                .get_item(kind)?
                .get_item(0)?
                .extract()?
        } else {
            "готово".to_owned()
        };
        Ok(Self {
            text,
            success: true,
            detail,
            seed: py.None(),
        })
    }

    fn picture<'py>(
        &mut self,
        job: &Obj<'py>,
        reply: Triple<'py>,
    ) -> PyResult<Option<Triple<'py>>> {
        let (data, seed, mime) = reply;
        self.seed = seed.clone().unbind();
        if job.getattr("state")?.eq("cancelling")? {
            return Ok(None);
        }
        let label = if seed.is_none() {
            job.getattr("seed")?
        } else {
            seed
        };
        Ok(Some((data, mime, label)))
    }

    fn failure(&mut self, job: &Obj<'_>, error: &Obj<'_>, saving: bool) -> PyResult<()> {
        let app = job.py().import("images")?;
        let id = prefix(job)?;
        let log = app.getattr("log")?;
        let class = error.get_type().name()?;
        self.success = false;
        self.detail =
            if saving && error.is_instance(&app.getattr("media")?.getattr("StorageError")?)? {
                log.call_method1("warning", ("задание %s: картинка не сохранена", id))?;
                error.str()?.extract()?
            } else if !saving && error.is_instance(&app.getattr("JobError")?)? {
                log.call_method1(
                    "warning",
                    ("задание %s: ошибка %s", id, error.getattr("code")?),
                )?;
                error.str()?.extract()?
            } else {
                let label = if saving {
                    "задание %s: картинка не сохранена — сбой %s"
                } else {
                    "задание %s: сбой %s"
                };
                log.call_method1("warning", (label, id, &class))?;
                format!("сбой службы: {class}")
            };
        Ok(())
    }

    fn release<'py>(&self, job: &Obj<'py>) -> PyResult<Option<(bool, Obj<'py>)>> {
        let app = job.py().import("images")?;
        photo_release_wait(
            job,
            &app.getattr("TEXT_KINDS")?,
            self.success,
            &app.getattr("DONE_RELEASE_SEC")?,
            &app.getattr("CANCEL_RELEASE_SEC")?,
        )
    }

    fn finish<'py>(
        &self,
        job: &Obj<'py>,
        cleanup: Option<&str>,
    ) -> PyResult<(bool, Option<Obj<'py>>)> {
        if job.getattr("state")?.eq("cancelling")? {
            // Отмена во время сохранения. Снимаем ссылку до удаления, пока не было await.
            return Ok((true, Some(photo_cancelled_media(job)?)));
        }
        let (state, detail) = if self.success {
            ("done", cleanup.unwrap_or(&self.detail))
        } else {
            ("error", self.detail.as_str())
        };
        photo_settle(job, state, detail, self.seed.bind(job.py()))?;
        if self.success {
            job.py()
                .import("images")?
                .getattr("log")?
                .call_method1("info", ("задание %s: готово", prefix(job)?))?;
        }
        Ok((false, None))
    }
}

#[pyfunction]
fn photo_run_series(jobs: Vec<Value>) -> Task {
    Task::new(move |io| async move {
        for (index, job) in jobs.into_iter().enumerate() {
            if Python::attach(|py| photo_next_item(job.bind(py), index))? {
                io.wait(|py| py.import("images")?.call_method1("run_job", (job,)))
                    .await?;
            }
        }
        Ok(Python::attach(|py| py.None()))
    })
}

#[pyfunction]
fn photo_drain_slot(job: Value, cancelled: bool, wait: Value) -> Task {
    Task::new(move |io| async move {
        let (deadline, (label, slot, text)): (f64, (String, Value, bool)) =
            Python::attach(|py| -> PyResult<_> {
                let app = py.import("images")?;
                let deadline = py
                    .import("clock")?
                    .call_method0("NOW")?
                    .add(&wait)?
                    .extract()?;
                let plan = photo_release_plan(
                    job.bind(py),
                    cancelled,
                    &app.getattr("TEXT_WORDS")?,
                    &app.getattr("TEXT_KINDS")?,
                )?;
                Ok((deadline, plan.extract()?))
            })?;
        if !text && !Python::attach(|py| slot.is_truthy(py))? {
            return Python::attach(|py| label.into_py_any(py));
        }
        loop {
            let answer = io
                .wait(|py| {
                    let app = py.import("images")?;
                    let job = job.bind(py);
                    let conn = job.getattr("conn")?;
                    if text {
                        app.call_method1("release_description", (conn, job.getattr("model")?))
                    } else {
                        app.call_method1("release", (conn, &slot))
                    }
                })
                .await;
            let detail = Python::attach(|py| {
                let none = py.None();
                let (response, problem) = match &answer {
                    Ok(reply) => (reply.bind(py), none.bind(py)),
                    Err(e) if e.is_instance_of::<PyException>(py) => {
                        (none.bind(py), e.value(py).as_any())
                    }
                    Err(e) => return Err(e.clone_ref(py)),
                };
                photo_release_step(
                    job.bind(py),
                    &label,
                    deadline,
                    wait.bind(py),
                    response,
                    problem,
                )
            })?;
            if let Some(detail) = detail {
                return Python::attach(|py| detail.into_py_any(py));
            }
            io.wait(|py| {
                py.import("clock")?.call_method1(
                    "SLEEP",
                    (py.import("images")?.getattr("RELEASE_PAUSE_SEC")?,),
                )
            })
            .await?;
        }
    })
}

// При восстановлении серии исходник и маска проходят тот же путь, что при загрузке.
async fn reload(io: &Io, job: &Value) -> PyResult<()> {
    let image = io
        .wait(|py| {
            let job = job.bind(py);
            let uid = job.getattr("user_id")?;
            let source = job.getattr("source_media_id")?;
            let forms = py.import("forms")?;
            if job.getattr("upscale_scale")?.is_none() {
                forms.call_method1(
                    "photo",
                    (
                        uid,
                        py.None(),
                        source,
                        py.import("images")?.getattr("VIDEO_PIXELS")?,
                    ),
                )
            } else {
                forms.call_method1("history_file", (uid, source))
            }
        })
        .await?;
    let mask = Python::attach(|py| {
        job.bind(py).setattr("image", &image)?;
        job.getattr(py, "mask_media_id")
    })?;
    if !Python::attach(|py| mask.is_none(py)) {
        let data = io
            .wait(|py| {
                py.import("forms")?
                    .call_method1("history_file", (job.getattr(py, "user_id")?, mask))
            })
            .await?;
        let prepared = io
            .wait(|py| {
                py.import("asyncio")?.call_method1(
                    "to_thread",
                    (
                        py.import("images")?.getattr("prepare_brush_mask")?,
                        data,
                        image,
                    ),
                )
            })
            .await?;
        Python::attach(|py| job.bind(py).setattr("mask", prepared))?;
    }
    Ok(())
}

type Picture = (Value, Value, Value);

impl PhotoOutcome {
    async fn generate(&mut self, io: &Io, job: &Value) -> PyResult<Option<Picture>> {
        if self.text {
            io.wait(|py| py.import("images")?.call_method1("describe", (job,)))
                .await?;
            return Ok(None);
        }
        if Python::attach(|py| photo_need_input(job.bind(py)))? {
            let loaded = reload(io, job).await;
            Python::attach(|py| {
                let app = py.import("images")?;
                if let Err(e) = loaded {
                    let why = if e.is_instance(py, &app.getattr("UploadError")?) {
                        e.value(py).str()?.into_any()
                    } else if e.is_instance(py, &app.getattr("HTTPException")?) {
                        e.value(py).getattr("detail")?.get_item("message")?
                    } else {
                        return Err(e);
                    };
                    return Err(PyErr::from_value(
                        app.call_method1("JobError", ("image", why))?,
                    ));
                }
                if job.bind(py).getattr("state")?.eq("cancelling")? {
                    return Err(PyErr::from_value(
                        app.call_method1("JobError", ("cancelled", "отменено"))?,
                    ));
                }
                Ok(())
            })?;
        }
        let reply = io
            .wait(|py| py.import("images")?.call_method1("generate", (job,)))
            .await?;
        Python::attach(|py| {
            self.picture(job.bind(py), reply.bind(py).extract()?)
                .map(|picture| {
                    picture.map(|(data, mime, seed)| (data.unbind(), mime.unbind(), seed.unbind()))
                })
        })
    }

    fn problem(&mut self, job: &Value, error: PyErr, saving: bool) -> PyResult<()> {
        Python::attach(|py| {
            if !error.is_instance_of::<PyException>(py) {
                return Err(error);
            }
            self.failure(job.bind(py), error.value(py), saving)
        })
    }

    async fn process(mut self, io: Io, job: Value) -> PyResult<Value> {
        let picture = match self.generate(&io, &job).await {
            Err(e) => {
                self.problem(&job, e, false)?;
                None
            }
            Ok(result) => result,
        };
        let plan = Python::attach(|py| {
            self.release(job.bind(py))
                .map(|step| step.map(|(cancelled, wait)| (cancelled, wait.unbind())))
        })?;
        let cleanup: Option<String> = if let Some((cancelled, wait)) = plan {
            let detail = io
                .wait(|py| {
                    py.import("images")?.call_method(
                        "release_after_cancel",
                        (&job,),
                        Some(&obj!(py,"cancelled"=>cancelled,"wait"=>wait)),
                    )
                })
                .await?;
            Some(Python::attach(|py| detail.extract(py))?)
        } else {
            None
        };
        if let Some((data, mime, seed)) = picture {
            let result = io
                .wait(|py| {
                    let media = py.import("media")?;
                    let job = job.bind(py);
                    let name = format!(
                        "studio-{}-{}{}",
                        job.getattr("model")?,
                        seed.bind(py),
                        media.getattr("EXT")?.get_item(&mime)?
                    );
                    media.call_method(
                        "save_async",
                        (job.getattr("user_id")?, data, mime, name),
                        Some(&obj!(py,"thumb"=>true)),
                    )
                })
                .await;
            match result {
                Ok(mid) => Python::attach(|py| job.bind(py).setattr("media_id", mid))?,
                Err(e) => self.problem(&job, e, true)?,
            }
        }
        let (cancelled, mid) = Python::attach(|py| {
            self.finish(job.bind(py), cleanup.as_deref())
                .map(|(cancelled, id)| {
                    (cancelled, id.filter(|id| !id.is_none()).map(Bound::unbind))
                })
        })?;
        if cancelled {
            if let Some(mid) = mid {
                io.wait(|py| {
                    py.import("media")?
                        .call_method1("delete_async", (job.getattr(py, "user_id")?, mid))
                })
                .await?;
            }
            if Python::attach(|py| photo_cancel_release(job.bind(py), cleanup.as_deref()))? {
                let detail = io
                    .wait(|py| {
                        py.import("images")?
                            .call_method1("release_after_cancel", (&job,))
                    })
                    .await?;
                Python::attach(|py| {
                    job.bind(py).setattr("state", "cancelled")?;
                    job.bind(py).setattr("detail", detail)
                })?;
            }
        }
        Ok(Python::attach(|py| py.None()))
    }
}

#[pyfunction]
fn photo_execute(job: &Obj<'_>) -> PyResult<Task> {
    let outcome = PhotoOutcome::new(job)?;
    let job = job.clone().unbind();
    Ok(Task::new(move |io| outcome.process(io, job)))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(photo_execute, m)?)?;
    m.add_function(wrap_pyfunction!(photo_run_series, m)?)?;
    m.add_function(wrap_pyfunction!(photo_drain_slot, m)?)?;
    m.add_class::<PhotoOutcome>()?;
    m.add_function(wrap_pyfunction!(photo_start_queues, m)?)?;
    m.add_function(wrap_pyfunction!(photo_upscale_request, m)?)?;
    m.add_function(wrap_pyfunction!(photo_gateway_failure, m)?)?;
    Ok(())
}
