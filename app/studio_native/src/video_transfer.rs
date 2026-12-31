//! Прогресс скачивания MP4, потерянный ответ и действия наблюдателя видео.
use crate::{
    disk_resources::TransferBudget,
    gallery_history::video_settle,
    gallery_replay::video_lost,
    gallery_tasks::video_download,
    sqlite::Obj,
    video_flow::{video_resume_state, video_watch_reply},
};
use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use pyo3::types::PyDict;

#[pyclass(module = "studio_native._core")]
pub(super) struct VideoTransfer {
    id: String,
    active: Py<PyDict>,
    progress: Py<PyDict>,
    budget: TransferBudget,
}

#[pymethods]
impl VideoTransfer {
    #[new]
    pub(super) fn new(
        id: String,
        headers: &Obj<'_>,
        active: Py<PyDict>,
        maximum: i128,
    ) -> PyResult<Self> {
        Ok(Self {
            id,
            active,
            progress: video_download(headers)?.unbind(),
            budget: TransferBudget::new(maximum, 0),
        })
    }

    fn __enter__(slf: PyRef<'_, Self>) -> PyResult<PyRef<'_, Self>> {
        slf.start(slf.py())?;
        Ok(slf)
    }

    pub(super) fn accept(&mut self, data: &Obj<'_>) -> PyResult<()> {
        let py = data.py();
        if !self.budget.accept(data)? {
            return Err(PyErr::from_value(
                py.import("videos")?.call_method0("TooBig")?,
            ));
        }
        self.progress
            .bind(py)
            .set_item("received", self.budget.size)
    }

    pub(super) fn finish(&self, py: Python<'_>) -> PyResult<()> {
        if self.budget.size == 0 {
            return Err(PyErr::from_value(
                py.import("videos")?.call_method0("EmptyContent")?,
            ));
        }
        Ok(())
    }

    fn __exit__(&self, _ty: &Obj<'_>, error: &Obj<'_>, _tb: &Obj<'_>) -> PyResult<()> {
        self.stop(error.py())
    }
}

impl VideoTransfer {
    pub(super) fn start(&self, py: Python<'_>) -> PyResult<()> {
        self.active.bind(py).set_item(&self.id, &self.progress)
    }

    pub(super) fn stop(&self, py: Python<'_>) -> PyResult<()> {
        let active = self.active.bind(py);
        // Если уже началась другая попытка, её индикатор должен остаться.
        if active
            .get_item(&self.id)?
            .is_some_and(|item| item.is(self.progress.bind(py)))
        {
            active.del_item(&self.id)?;
        }
        Ok(())
    }
}

#[pyfunction]
fn video_publish(
    db: &Obj<'_>,
    id: &Obj<'_>,
    state: &str,
    detail: &str,
    media: &Obj<'_>,
) -> PyResult<bool> {
    let app = db.py().import("videos")?;
    let changed = video_settle(
        db,
        id,
        state,
        detail,
        media,
        &app.getattr("clock")?.getattr("NOW")?,
        app.getattr("WHERE_ACTIVE")?.extract()?,
    )?;
    if changed {
        app.getattr("push")?
            .call_method1("job_finished", ("videos", id))?;
    }
    Ok(changed)
}

#[pyfunction]
pub(super) fn video_submission_result<'py>(
    uid: i64,
    answer: &Obj<'py>,
    failure: &Obj<'py>,
    lost: bool,
    chosen: bool,
    found: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>)> {
    if !lost {
        return Ok((answer.clone(), failure.clone()));
    }
    let py = answer.py();
    let app = py.import("videos")?;
    // Чужое задание из общей очереди может иметь совпадающий ручной seed.
    if chosen && !found.is_none() {
        app.getattr("log")?.call_method1(
            "warning",
            (
                "ролик пользователя %d: ответ шлюза потерялся — задание найдено в его списке",
                uid,
            ),
        )?;
        return Ok((found.clone(), py.None().into_bound(py)));
    }
    let reason = video_lost(
        &failure.getattr("detail")?,
        chosen,
        app.getattr("LOST_UNFOUND")?.extract()?,
        app.getattr("LOST_MANUAL")?.extract()?,
    )?;
    let error = app.call_method1("HTTPException", (failure.getattr("status_code")?, reason))?;
    Ok((answer.clone(), error))
}

#[pyfunction]
pub(super) fn video_resume_action<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    data: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let app = db.py().import("videos")?;
    let id = row.get_item("id")?;
    let (action, detail) = video_resume_state(db, row, conn, data)?;
    match action {
        "fail" => app.call_method1("_fail", (row, detail)).map(Some),
        "drop" => app
            .call_method1("_drop_quietly", (conn, detail, id))
            .map(Some),
        "found" => {
            let prefix: String = id.extract::<&str>()?.chars().take(8).collect();
            app.getattr("log")?.call_method1(
                "warning",
                (
                    "ролик %s: отправка оборвалась — задание найдено в списке шлюза",
                    prefix,
                ),
            )?;
            Ok(None)
        }
        _ => Ok(None),
    }
}

#[pyfunction]
pub(super) fn video_poll_action<'py>(
    db: &Obj<'py>,
    row: &Obj<'py>,
    conn: &Obj<'py>,
    reply: &Obj<'py>,
    content: bool,
) -> PyResult<Option<Obj<'py>>> {
    let app = db.py().import("videos")?;
    let (action, value) = video_watch_reply(db, row, conn, reply, content)?;
    match action {
        "fail" => app.call_method1("_fail", (row, value)).map(Some),
        "failed" => app.call_method1("_fail", (row, value, conn)).map(Some),
        "fetch" => app.call_method1("_fetch", (row, conn, value)).map(Some),
        "retry" => {
            let prefix: String = row
                .get_item("id")?
                .extract::<&str>()?
                .chars()
                .take(8)
                .collect();
            let message = if content {
                "ролик %s: mp4 не отдан — код %s"
            } else {
                "ролик %s: статус не получен — код %s"
            };
            app.getattr("log")?
                .call_method1("warning", (message, prefix, reply.getattr("status_code")?))?;
            Ok(None)
        }
        _ => Ok(None),
    }
}

#[pyfunction]
pub(super) fn video_pause_connection(
    row: &Obj<'_>,
    conn: &Obj<'_>,
    error: &Obj<'_>,
) -> PyResult<()> {
    let app = row.py().import("videos")?;
    let id = conn.getattr("id")?;
    let wait = app.getattr("PAUSE_SEC")?;
    let until = app.getattr("clock")?.call_method0("NOW")?.add(&wait)?;
    app.getattr("PAUSED")?.set_item(&id, until)?;
    let prefix: String = row
        .get_item("id")?
        .extract::<&str>()?
        .chars()
        .take(8)
        .collect();
    app.getattr("log")?.call_method1(
        "info",
        (
            "ролик %s: шлюз недоступен (%s) — подключение %d ждёт %d с",
            prefix,
            error.get_type().name()?,
            id,
            wait,
        ),
    )?;
    Ok(())
}

/// При явной отмене отказ получает владелец. После сохранения результата
/// сбой очистки шлюза не отменяет уже опубликованный ролик.
#[pyfunction]
pub(super) fn video_drop_result<'py>(
    conn: &Obj<'py>,
    reply: &Obj<'py>,
    quiet_id: Option<&str>,
) -> PyResult<Option<Obj<'py>>> {
    let py = conn.py();
    let app = py.import("videos")?;
    let upstream = app.getattr("upstream")?;
    let error = reply.is_instance_of::<PyException>();
    if !error
        && (reply.getattr("is_success")?.is_truthy()? || reply.getattr("status_code")?.eq(404)?)
    {
        return Ok(None);
    }
    if let Some(id) = quiet_id {
        let prefix: String = id.chars().take(8).collect();
        let (message, value) = if error {
            (
                "ролик %s: у шлюза не снят (%s)",
                reply.get_type().name()?.into_any(),
            )
        } else {
            (
                "ролик %s: у шлюза не снят — код %s",
                reply.getattr("status_code")?,
            )
        };
        app.getattr("log")?
            .call_method1("warning", (message, prefix, value))?;
        return Ok(None);
    }
    if error {
        if reply.is_instance(&upstream.getattr("UpstreamRefused")?)? {
            return Ok(None);
        }
        let message = format!("шлюз недоступен: {}", reply.get_type().name()?);
        return Ok(Some(message.into_pyobject(py)?.into_any()));
    }
    upstream
        .call_method1("gateway_error", (reply, conn))
        .map(Some)
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<VideoTransfer>()?;
    m.add_function(wrap_pyfunction!(video_drop_result, m)?)?;
    m.add_function(wrap_pyfunction!(video_publish, m)?)?;
    m.add_function(wrap_pyfunction!(video_submission_result, m)?)?;
    m.add_function(wrap_pyfunction!(video_resume_action, m)?)?;
    m.add_function(wrap_pyfunction!(video_poll_action, m)?)?;
    m.add_function(wrap_pyfunction!(video_pause_connection, m)?)?;
    Ok(())
}
