//! Подготовка серии до сохранения файлов, запуск после повторной проверки и освобождение слота.
use crate::{
    gallery_flow::{photo_done_cancelled, photo_input_error},
    gallery_history::{gallery_listing, photo_make_series},
    gallery_operations::{
        photo_live_files, photo_series_input, photo_series_request, photo_text_job,
        photo_upscale_job,
    },
    gallery_state::{gallery_filters, photo_bind_series},
    gallery_tasks::photo_request,
    photo_delivery::{photo_begin, photo_validation},
    sqlite::Obj,
};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

type Pair<'py> = (Obj<'py>, Obj<'py>);
type Triple<'py> = (Obj<'py>, Obj<'py>, Obj<'py>);
type D<'py> = Bound<'py, PyDict>;
type L<'py> = Bound<'py, PyList>;
type Series<'py> = (L<'py>, L<'py>, Obj<'py>);
type Plan<'py> = (D<'py>, Series<'py>, L<'py>);

fn short_id(job: &Obj<'_>) -> PyResult<String> {
    Ok(job
        .getattr("id")?
        .extract::<String>()?
        .chars()
        .take(8)
        .collect())
}

#[pyfunction]
fn gallery_page_request<'py>(
    db: &Obj<'py>,
    uid: i64,
    video: bool,
    page: Triple<'py>,
    selection: Triple<'py>,
) -> PyResult<D<'py>> {
    let py = db.py();
    let app = py.import(if video { "videos" } else { "images" })?;
    let (model, after, key) = selection;
    let (local, remote, args, newer) = match gallery_filters(&model, &after, &key) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => {
            return Err(PyErr::from_value(app.call_method1(
                "HTTPException",
                (
                    422,
                    obj!(py,"code"=>"after","message"=>err.value(py).str()?),
                ),
            )?));
        }
        other => other?,
    };
    let fields = (
        local.into_bound_py_any(py)?,
        remote.into_bound_py_any(py)?,
        args.into_any(),
        newer.into_bound_py_any(py)?,
    );
    let render = if video {
        Some((
            app.getattr("chains")?.getattr("video_counts")?,
            app.getattr("_mcp_video_out")?,
        ))
    } else {
        None
    };
    let query = app.getattr(if video { "MCP_VIDEOS" } else { "MCP_PHOTOS" })?;
    gallery_listing(
        db,
        uid,
        query.extract()?,
        page,
        fields,
        &app.getattr("_out")?,
        render,
    )
}

#[pyfunction]
pub(super) fn photo_request_body<'py>(fields: &Obj<'py>, masked: bool) -> PyResult<Obj<'py>> {
    let py = fields.py();
    let app = py.import("images")?;
    let schema = app.getattr("JobIn")?;
    let body = if let Ok(form) = fields.cast::<PyDict>() {
        match photo_request(form) {
            Err(e) if e.is_instance_of::<PyRecursionError>(py) => {
                return Err(PyErr::from_value(
                    app.call_method1("_series_refused", ("поле серии не разобрать",))?,
                ));
            }
            result => result?,
        }
        schema.call_method1("model_validate", (fields,))?
    } else {
        schema.call_method1("model_validate_json", (fields,))?
    };
    if let Some(message) =
        photo_validation(&body, masked, app.call_method0("series_limit")?.extract()?)?
    {
        return Err(PyErr::from_value(
            app.call_method1("_series_refused", (message,))?,
        ));
    }
    Ok(body)
}

#[pyfunction]
pub(super) fn photo_mask_source<'py>(
    body: &Obj<'py>,
    image: &Obj<'py>,
    mask: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let app = body.py().import("images")?;
    let words = app.getattr("forms")?.getattr("BRUSH_SOURCE")?;
    if let Some(error) = photo_input_error(body, image, mask, words.extract()?)? {
        return Err(PyErr::from_value(app.call_method1("UploadError", error)?));
    }
    body.getattr("mask_media_id")
}

#[pyfunction]
pub(super) fn photo_series_plan<'py>(
    uid: i64,
    body: &Obj<'py>,
    image: &Obj<'py>,
    mask: &Obj<'py>,
    upload: bool,
) -> PyResult<Plan<'py>> {
    let py = body.py();
    let app = py.import("images")?;
    let services = (
        app.getattr("sections")?.getattr("resolve")?,
        app.getattr("protected_policy")?,
        app.getattr("model_options")?.getattr("get")?,
    );
    let (conn, model, option, (count, vary, strengths)) = photo_series_request(
        uid,
        body,
        (image.clone(), mask.clone()),
        services,
        &app.getattr("UPSCALE_FORMATS")?,
        &app.getattr("HTTPException")?,
        &app.getattr("_series_refused")?,
    )?;
    app.call_method1("ensure_idle", (uid,))?;
    let (seeds, seed, size, source, mask_id) = photo_series_input(
        body,
        image,
        count,
        &vary,
        &app.getattr("_seeds")?,
        &app.getattr("image_size")?,
        &app.getattr("SIZES")?,
    )?;
    let uploads = PyList::empty(py);
    if upload {
        uploads.append((
            "source_media_id",
            image,
            format!("studio-source-{seed}.png"),
            true,
        ))?;
    }
    if !mask.is_none() && mask_id.is_none() {
        uploads.append((
            "mask_media_id",
            mask,
            format!("studio-mask-{seed}.png"),
            false,
        ))?;
    }
    let fields = obj!(py,"user_id"=>uid,"conn"=>conn,"model"=>model,"size"=>size,
        "image"=>image,"mask"=>mask,"source_media_id"=>source,"mask_media_id"=>mask_id);
    let label = option.call_method1("get", ("label",))?;
    Ok((
        fields,
        (
            seeds.cast_into::<PyList>()?,
            PyList::new(py, strengths)?,
            label,
        ),
        uploads,
    ))
}

#[pyfunction]
pub(super) fn photo_check_files(uid: i64, saved: &Obj<'_>, fields: &Obj<'_>) -> PyResult<()> {
    let py = saved.py();
    let app = py.import("images")?;
    let ids = PyTuple::new(
        py,
        [
            fields.get_item("source_media_id")?,
            fields.get_item("mask_media_id")?,
        ],
    )?;
    photo_live_files(
        uid,
        saved,
        &ids,
        &app.getattr("ensure_idle")?,
        &app.getattr("media")?,
        &app.getattr("HTTPException")?,
    )
}

fn job_factory<'py>(app: &Obj<'py>) -> PyResult<Triple<'py>> {
    Ok((
        app.getattr("Job")?,
        app.getattr("uuid")?.getattr("uuid4")?,
        app.getattr("clock")?.getattr("NOW")?,
    ))
}

#[pyfunction]
pub(super) fn photo_launch_series<'py>(
    body: &Obj<'py>,
    fields: &D<'py>,
    plan: Series<'py>,
) -> PyResult<D<'py>> {
    let py = body.py();
    let app = py.import("images")?;
    let (seeds, strengths, label) = plan;
    let count = seeds.len();
    let seed = seeds.get_item(0)?;
    let get = |key| fields.as_any().get_item(key);
    let (job, new_id, clock) = job_factory(&app)?;
    let now = clock.call0()?.extract()?;
    let before = app
        .getattr("chains")?
        .call_method1("of_source", (get("user_id")?, get("source_media_id")?))?;
    let supported = app
        .call_method1("_seed_allowed", (get("conn")?, get("model")?))?
        .is_truthy()?;
    let (ids, jobs) = photo_make_series(
        body,
        fields,
        (count, seeds, strengths),
        &before,
        (label, supported),
        (new_id, job, app.getattr("_insert")?),
        now,
    )?;
    let first = jobs.get_item(0)?;
    let run = if count > 1 {
        app.call_method1("run_series", (&jobs,))?
    } else {
        app.call_method1("run_job", (&first,))?
    };
    let task = app
        .getattr("asyncio")?
        .call_method1("create_task", (run,))?;
    photo_bind_series(&jobs, &task)?;
    app.getattr("log")?.call_method1(
        "info",
        (
            "задание %s: %s, строк — %d",
            short_id(&first)?,
            get("size")?,
            count,
        ),
    )?;
    Ok(obj!(py,"id"=>first.getattr("id")?,"seed"=>seed,"ids"=>ids))
}

#[pyfunction]
pub(super) fn photo_launch_text<'py>(
    uid: i64,
    engine: Pair<'py>,
    prompt: &Obj<'py>,
    image: &Obj<'py>,
) -> PyResult<D<'py>> {
    let py = prompt.py();
    let app = py.import("images")?;
    app.call_method1("ensure_idle", (uid,))?;
    let job = photo_text_job(
        uid,
        engine,
        prompt,
        image,
        &app.getattr("JOBS")?,
        job_factory(&app)?,
    )?;
    let run = app.call_method1("run_job", (&job,))?;
    job.setattr(
        "task",
        app.getattr("asyncio")?
            .call_method1("create_task", (run,))?,
    )?;
    let text = if image.is_none() {
        "перевод промпта"
    } else {
        "описание фото"
    };
    app.getattr("log")?
        .call_method1("info", (format!("задание %s: {text}"), short_id(&job)?))?;
    Ok(obj!(py,"id"=>job.getattr("id")?))
}

#[pyfunction]
pub(super) fn photo_start_upscale<'py>(
    uid: i64,
    engine: Pair<'py>,
    source: Triple<'py>,
    scale: &Obj<'py>,
    saved: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = scale.py();
    let app = py.import("images")?;
    if saved.is_truthy()? {
        app.call_method1("ensure_idle", (uid,))?;
    }
    let media = app.getattr("media")?;
    if !media.call_method1("alive", (uid, &source.0))?.is_truthy()? {
        return Err(PyErr::from_value(
            app.call_method1("HTTPException", (404, media.getattr("GONE")?))?,
        ));
    }
    photo_upscale_job(
        uid,
        engine,
        source,
        scale,
        job_factory(&app)?,
        &app.getattr("chains")?.getattr("of_source")?,
        &app.getattr("_insert")?,
    )
}

#[pyfunction]
pub(super) fn photo_next_item(job: &Obj<'_>, index: usize) -> PyResult<bool> {
    let app = job.py().import("images")?;
    let now = app.getattr("clock")?.call_method0("NOW")?.extract()?;
    let action = photo_begin(
        job,
        index,
        now,
        app.getattr("RESUMED")?.extract()?,
        app.getattr("WORKING")?.extract()?,
    )?;
    if action == "start" {
        app.call_method1("_store", (job,))?;
    }
    Ok(action != "skip")
}

#[pyfunction]
pub(super) fn photo_release_step(
    job: &Obj<'_>,
    prefix: &str,
    deadline: f64,
    wait: &Obj<'_>,
    reply: &Obj<'_>,
    error: &Obj<'_>,
) -> PyResult<Option<String>> {
    let app = job.py().import("images")?;
    let log = app.getattr("log")?;
    let id = short_id(job)?;
    if !error.is_none() {
        let kind = error.get_type().name()?;
        log.call_method1("warning", ("задание %s: release не прошёл (%s)", id, &kind))?;
        let problem = if error.is_instance(&app.getattr("httpx")?.getattr("HTTPError")?)? {
            format!("шлюз недоступен: {kind}")
        } else {
            "подключение недоступно".to_owned()
        };
        return Ok(Some(format!(
            "{prefix}; карту освободить не удалось — {problem}"
        )));
    }
    let code = reply.getattr("status_code")?.extract::<u16>()?;
    let result = match code {
        200 => {
            log.call_method1("info", ("задание %s: %s, карта освобождена", id, prefix))?;
            format!("{prefix} — карта освобождена")
        }
        409 => {
            if app.getattr("clock")?.call_method0("NOW")?.lt(deadline)? {
                return Ok(None);
            }
            log.call_method1(
                "warning",
                ("задание %s: release — 409 дольше %d с", id, wait),
            )?;
            format!("{prefix}; карта занята другим запросом — освободится сама по окончании аренды")
        }
        _ => {
            log.call_method1("warning", ("задание %s: release ответил %s", id, code))?;
            let words = app
                .getattr("upstream")?
                .call_method1("gateway_error", (reply, job.getattr("conn")?))?;
            format!("{prefix}; карту освободить не удалось — {words}")
        }
    };
    Ok(Some(result))
}

#[pyfunction]
pub(super) fn photo_cancel_release(job: &Obj<'_>, cleanup: Option<&str>) -> PyResult<bool> {
    let app = job.py().import("images")?;
    job.setattr("detail", "запрос завершён — освобождаю карту")?;
    app.call_method1("_store", (job,))?;
    let text = app.getattr("TEXT_KINDS")?.contains(job.getattr("kind")?)?;
    if text {
        photo_done_cancelled(job, cleanup, &app.getattr("TEXT_WORDS")?)?;
    }
    Ok(!text)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(gallery_page_request, m)?)?;
    m.add_function(wrap_pyfunction!(photo_request_body, m)?)?;
    m.add_function(wrap_pyfunction!(photo_mask_source, m)?)?;
    m.add_function(wrap_pyfunction!(photo_series_plan, m)?)?;
    m.add_function(wrap_pyfunction!(photo_check_files, m)?)?;
    m.add_function(wrap_pyfunction!(photo_launch_series, m)?)?;
    m.add_function(wrap_pyfunction!(photo_launch_text, m)?)?;
    m.add_function(wrap_pyfunction!(photo_start_upscale, m)?)?;
    m.add_function(wrap_pyfunction!(photo_next_item, m)?)?;
    m.add_function(wrap_pyfunction!(photo_release_step, m)?)?;
    m.add_function(wrap_pyfunction!(photo_cancel_release, m)?)?;
    Ok(())
}
