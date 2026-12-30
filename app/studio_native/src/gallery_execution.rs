//! Рабочий снимок задания фото и освобождение слотов для картинок, описаний и сканов.
use crate::{
    gallery_inputs::photo_merge_mask,
    gallery_operations::photo_release_result,
    gallery_state::{photo_cancel, photo_release_ocr},
    photo_delivery::{photo_finished, photo_release, photo_stopped},
    sqlite::Obj,
    translation_intake::fail,
};
use pyo3::class::{PyTraverseError, PyVisit};
use pyo3::exceptions::{PyException, PyTimeoutError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

#[pyclass(module = "studio_native._core", get_all, set_all)]
struct PhotoJob {
    id: String,
    user_id: i64,
    conn: Py<PyAny>,
    model: String,
    prompt: String,
    size: String,
    seed: i64,
    started: f64,
    state: String,
    detail: String,
    finished_at: Option<f64>,
    task: Option<Py<PyAny>>,
    image: Option<Py<PyBytes>>,
    strength: f64,
    mask: Option<Py<PyBytes>>,
    kind: String,
    description: Option<String>,
    delivered_at: Option<f64>,
    truncated: bool,
    description_started: bool,
    source_media_id: Option<String>,
    media_id: Option<String>,
    mask_media_id: Option<String>,
    series: Option<Py<PyList>>,
    resumed: bool,
    upscale_scale: Option<f64>,
}

#[pymethods]
impl PhotoJob {
    #[new]
    #[allow(clippy::too_many_arguments)]
    #[pyo3(signature=(id, user_id, conn, model, prompt, size, seed, started, state="working", detail=None,
        finished_at=None, task=None, image=None, strength=0.65, mask=None, kind="generation", description=None,
        delivered_at=None, truncated=false, description_started=false, source_media_id=None, media_id=None,
        mask_media_id=None, series=None, resumed=false, upscale_scale=None))]
    fn new(
        py: Python<'_>,
        id: String,
        user_id: i64,
        conn: Py<PyAny>,
        model: String,
        prompt: String,
        size: String,
        seed: i64,
        started: f64,
        state: &str,
        detail: Option<String>,
        finished_at: Option<f64>,
        task: Option<Py<PyAny>>,
        image: Option<Py<PyBytes>>,
        strength: f64,
        mask: Option<Py<PyBytes>>,
        kind: &str,
        description: Option<String>,
        delivered_at: Option<f64>,
        truncated: bool,
        description_started: bool,
        source_media_id: Option<String>,
        media_id: Option<String>,
        mask_media_id: Option<String>,
        series: Option<Py<PyList>>,
        resumed: bool,
        upscale_scale: Option<f64>,
    ) -> PyResult<Self> {
        let detail = match detail {
            Some(value) => value,
            None => py.import("images")?.getattr("WORKING")?.extract()?,
        };
        Ok(Self {
            id,
            user_id,
            conn,
            model,
            prompt,
            size,
            seed,
            started,
            state: state.into(),
            detail,
            finished_at,
            task,
            image,
            strength,
            mask,
            kind: kind.into(),
            description,
            delivered_at,
            truncated,
            description_started,
            source_media_id,
            media_id,
            mask_media_id,
            series,
            resumed,
            upscale_scale,
        })
    }

    #[getter]
    fn gateway_model<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        py.import("model_options")?
            .call_method1("api_id", (&self.conn, "photo", &self.model))
    }

    #[getter]
    fn options<'py>(&self, py: Python<'py>) -> PyResult<Obj<'py>> {
        py.import("model_options")?
            .call_method1("get", (&self.conn, "photo", &self.model))
    }

    // У всех строк серии одна задача и один общий список с обратными ссылками.
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        visit.call(&self.conn)?;
        visit.call(&self.task)?;
        visit.call(&self.series)
    }

    fn __clear__(&mut self) {
        self.task = None;
        self.series = None;
    }

    fn __enter__(&self) {}

    fn __exit__(
        bound: &Bound<'_, Self>,
        _ty: &Obj<'_>,
        error: &Obj<'_>,
        _tb: &Obj<'_>,
    ) -> PyResult<()> {
        let slf = bound.as_any();
        let app = slf.py().import("images")?;
        if error.is_instance(&app.getattr("asyncio")?.getattr("CancelledError")?)? {
            photo_stopped(
                slf,
                &app.getattr("TEXT_KINDS")?,
                app.getattr("INTERRUPTED")?.extract()?,
                app.getattr("RESTARTING")?.extract()?,
            )?;
        }
        photo_finished(slf, app.getattr("clock")?.call_method0("NOW")?.extract()?)?;
        app.call_method1("_store", (slf,))?;
        Ok(())
    }
}

#[pyfunction]
fn photo_cancel_job(job: &Obj<'_>) -> PyResult<()> {
    let app = job.py().import("images")?;
    let action = photo_cancel(
        job,
        app.getattr("CANCELLING")?.extract()?,
        &app.getattr("clock")?.getattr("NOW")?,
    )?;
    if let Some(action) = action {
        app.call_method1("_store", (job,))?;
        if action == "cancelling" {
            let id: String = job
                .getattr("id")?
                .extract::<&str>()?
                .chars()
                .take(8)
                .collect();
            app.getattr("log")?
                .call_method1("info", ("задание %s: отменяется", id))?;
        }
    }
    Ok(())
}

#[pyclass(module = "studio_native._core")]
pub(super) struct PhotoRelease {
    #[pyo3(get)]
    pub(super) conn: Py<PyAny>,
    #[pyo3(get)]
    pub(super) deadline: f64,
    #[pyo3(get)]
    pub(super) targets: Py<PyList>,
    labels: Py<PyDict>,
    results: Py<PyDict>,
}

#[pymethods]
impl PhotoRelease {
    #[new]
    pub(super) fn new(request: &Obj<'_>, now: &Obj<'_>, budget: f64) -> PyResult<Self> {
        let py = request.py();
        let app = py.import("images")?;
        let uid = app
            .getattr("auth")?
            .call_method1("require_admin", (request,))?
            .getattr("id")?;
        let Some(conn) = app
            .call_method1("_photo_gateways", (uid,))?
            .try_iter()?
            .next()
            .transpose()?
        else {
            return fail(
                &app.getattr("HTTPException")?,
                409,
                "no_gateway",
                "настройте шлюз слотов в разделе «Фото»",
            );
        };
        let deadline = now.call0()?.extract::<f64>()? + budget;
        let options = app
            .getattr("model_options")?
            .call_method1("for_section", (&conn, "photo"))?;
        let (targets, labels) = photo_release(options.cast()?)?;
        Ok(Self {
            conn: conn.unbind(),
            deadline,
            targets: targets.unbind(),
            labels: labels.unbind(),
            results: PyDict::new(py).unbind(),
        })
    }

    pub(super) fn ocr(&self, py: Python<'_>) -> PyResult<Option<String>> {
        let options = py
            .import("model_options")?
            .call_method1("for_section", (&self.conn, "ocr"))?;
        photo_release_ocr(options.cast()?, self.results.bind(py), self.labels.bind(py))
    }

    pub(super) fn accept(&self, name: &Obj<'_>, response: &Obj<'_>) -> PyResult<()> {
        let py = name.py();
        let result = if response.is_instance_of::<PyTimeoutError>() {
            obj!(py, "state"=>"error", "message"=>"истекло время освобождения слотов")
        } else if response.is_instance_of::<PyException>() {
            let message = format!("шлюз недоступен: {}", response.get_type().name()?);
            obj!(py, "state"=>"error", "message"=>message)
        } else if let Ok(value) = response.cast::<PyDict>() {
            value.clone()
        } else {
            photo_release_result(
                response,
                self.conn.bind(py),
                py.import("upstream")?.as_any(),
            )?
        };
        self.results.bind(py).set_item(name, result)
    }

    pub(super) fn finish<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let results = self.results.bind(py);
        let id = self.conn.bind(py).getattr("id")?;
        py.import("images")?.getattr("log")?.call_method1(
            "info",
            (
                "освобождение карты кнопкой: подключение %d, слотов %d",
                id,
                results.len(),
            ),
        )?;
        Ok(obj!(py, "results"=>results, "labels"=>&self.labels))
    }
}

/// Проверка ответа и применение маски выполняются одним вызовом рабочего потока.
/// Передаём сами байты, поскольку остановка может уже очистить поля задания.
#[pyfunction]
fn photo_apply_edit<'py>(
    received: &Obj<'py>,
    source: &Obj<'py>,
    mask: &Obj<'py>,
    seed: &Obj<'py>,
) -> PyResult<(Obj<'py>, Obj<'py>, Obj<'py>)> {
    let py = received.py();
    let mime = py.import("images")?.call_method1("_picture", (received,))?;
    if mask.is_none() {
        return Ok((received.clone(), seed.clone(), mime));
    }
    let final_image = photo_merge_mask(source, received, mask)?;
    Ok((
        final_image,
        seed.clone(),
        "image/png".into_pyobject(py)?.into_any(),
    ))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PhotoJob>()?;
    m.add_class::<PhotoRelease>()?;
    m.add_function(wrap_pyfunction!(photo_cancel_job, m)?)?;
    m.add_function(wrap_pyfunction!(photo_apply_edit, m)?)?;
    Ok(())
}
