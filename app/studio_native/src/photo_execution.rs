//! Итог запроса фото остаётся предварительным до записи файла и проверки отмены.
use crate::{
    gallery_flow::photo_cancelled_media,
    gallery_state::{photo_bind_series, photo_release_wait},
    photo_delivery::photo_settle,
    sqlite::Obj,
};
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
fn photo_start_queues(queues: &Bound<'_, PyDict>) -> PyResult<()> {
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
fn photo_upscale_request<'py>(uid: i64, fields: &Obj<'py>) -> PyResult<Triple<'py>> {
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
fn photo_gateway_failure<'py>(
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

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PhotoOutcome>()?;
    m.add_function(wrap_pyfunction!(photo_start_queues, m)?)?;
    m.add_function(wrap_pyfunction!(photo_upscale_request, m)?)?;
    m.add_function(wrap_pyfunction!(photo_gateway_failure, m)?)?;
    Ok(())
}
