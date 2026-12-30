//! Выбор следующего задания, переходы состояний и передача страниц из OCR в перевод.
use crate::{
    document_dispatch::{document_next_job, document_start_job},
    document_flows::{scan_gateway_answer, scan_gateway_mode, translation_photo_parts},
    document_jobs::{scan_model, scan_payload},
    scan_history::{document_interrupt, scan_retry_input},
    sqlite::Obj as V,
    translation_delivery::{translation_destination, translation_free_recent},
    translation_jobs::translation_rows,
    translation_updates::translation_target_language,
};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
type Pair<'py> = (V<'py>, V<'py>);
type Triple<'py> = (V<'py>, V<'py>, V<'py>);
type Quad<'py> = (V<'py>, V<'py>, V<'py>, V<'py>);

#[pyfunction]
#[allow(clippy::too_many_arguments)]
#[pyo3(signature = (conn, png, prompt, model, defaults, limits, actions, error, handwriting=None))]
pub(super) fn scan_gateway_request<'py>(
    conn: &V<'py>,
    png: &V<'py>,
    prompt: &str,
    model: &V<'py>,
    defaults: (&str, &str),
    limits: ((u64, u64), usize),
    actions: Triple<'py>,
    error: &V<'py>,
    handwriting: Option<&str>,
) -> PyResult<(bool, u64, Bound<'py, PyDict>)> {
    let (links, api_id, render) = actions;
    let compact = conn.getattr("s06")?.is_truthy()?;
    let (markdown, timeout) = scan_gateway_mode(prompt, compact, defaults, limits.0, error)?;
    let chosen = if model.is_none() {
        let candidates = links.call1((conn.getattr("user_id")?, "ocr"))?;
        let Some(value) = scan_model(&candidates, &conn.getattr("id")?)? else {
            return Err(PyErr::from_value(error.call1(("выберите модель сканов",))?));
        };
        value
    } else {
        model.clone()
    };
    let id = api_id.call1((conn, "ocr", chosen))?;
    let body = scan_payload(
        id.extract()?,
        png,
        prompt,
        defaults.0,
        &render,
        limits.1,
        compact,
        handwriting,
    )?;
    Ok((markdown, timeout, body))
}

#[pyfunction]
pub(super) fn scan_gateway_reply<'py>(
    reply: &V<'py>,
    conn: &V<'py>,
    markdown: bool,
    upstream: &V<'py>,
    words: (&str, &str),
    errors: Triple<'py>,
) -> PyResult<V<'py>> {
    let (busy, error, failed) = errors;
    let status = reply.getattr("status_code")?;
    if status.eq(503)? {
        let message = upstream.call_method1("message", (reply,))?;
        let text = if message.is_truthy()? {
            message
        } else {
            PyString::new(reply.py(), "карта занята").into_any()
        };
        return Err(PyErr::from_value(busy.call1((text,))?));
    }
    if !status.eq(200)? {
        return Err(PyErr::from_value(error.call1((
            upstream.call_method1("gateway_error", (reply, conn))?,
        ))?));
    }
    let content = upstream.call_method1("json_body", (reply,))?;
    scan_gateway_answer(
        &content,
        conn.getattr("s06")?.is_truthy()?,
        markdown,
        words.0,
        words.1,
        &failed,
    )
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn scan_retry_plan<'py>(
    db: &V<'py>,
    uid: &V<'py>,
    sid: &V<'py>,
    page: &V<'py>,
    terminal: &V<'py>,
    lookup: Triple<'py>,
    admission: Pair<'py>,
    error: &V<'py>,
) -> PyResult<Quad<'py>> {
    let (saved, private, refuse) = lookup;
    let (row, pages) = scan_retry_input(db, uid, sid, page, terminal, error)?;
    let (conn, source): Pair = saved.call1((uid, &row))?.extract()?;
    if !conn.is_none() {
        refuse.call1((&conn, private.call1((sid,))?))?;
    }
    admission.0.call1((uid,))?;
    admission.1.call1((uid,))?;
    Ok((row, pages, conn, source))
}

#[pyfunction]
pub(super) fn document_take_job<'py>(
    db: &V<'py>,
    uid: i64,
    lane: &V<'py>,
    jobs: &V<'py>,
    finish: &V<'py>,
    missing: &V<'py>,
) -> PyResult<Option<V<'py>>> {
    loop {
        let row = document_next_job(db, uid, lane)?;
        if row.is_none() {
            return Ok(None);
        }
        let id = row.get_item("id")?;
        let job = jobs.call_method1("get", (&id,))?;
        if !job.is_none() {
            return Ok(Some(job));
        }
        finish.call1((id, "error", missing))?;
    }
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn document_cancel_request<'py>(
    db: &V<'py>,
    ident: &V<'py>,
    row: &V<'py>,
    jobs: &V<'py>,
    finish: &V<'py>,
    messages: (&str, &str),
    translation: bool,
    error: &V<'py>,
) -> PyResult<(String, bool, Option<V<'py>>)> {
    let py = db.py();
    if row.is_none() {
        return Err(PyErr::from_value(error.call1((
            404,
            obj!(py,"code"=>"gone","message"=>"такого документа нет"),
        ))?));
    }
    let state = row.get_item("state")?;
    if state.eq("queued")? {
        finish.call1((ident, "cancelled", messages.0))?;
        jobs.call_method1("pop", (ident, py.None()))?;
        let scan = if translation
            && !row.get_item("scan_id")?.is_none()
            && !row.get_item("has_source")?.is_truthy()?
        {
            Some(row.get_item("scan_id")?)
        } else {
            None
        };
        return Ok(("cancelled".to_owned(), true, scan));
    }
    let job = jobs.call_method1("get", (ident,))?;
    Ok((
        document_interrupt(db, ident, &job, state.extract()?, messages.1, translation)?,
        false,
        None,
    ))
}

#[pyfunction]
pub(super) fn translation_claim<'py>(
    db: &V<'py>,
    job: &V<'py>,
    jobs: &V<'py>,
    now: &V<'py>,
) -> PyResult<Option<V<'py>>> {
    let id = job.getattr("id")?;
    if !jobs.call_method1("get", (&id,))?.is(job) {
        return Ok(None);
    }
    let time = now.call0()?;
    job.setattr("stage", "готовлю")?;
    job.setattr("stage_at", time)?;
    let row = document_start_job(db, job, true)?;
    if row.as_ref().is_none_or(|r| r.is_none()) {
        jobs.call_method1("pop", (id,))?;
    }
    Ok(row)
}

#[pyfunction]
pub(super) fn translation_resolve_language<'py>(
    db: &V<'py>,
    job: &V<'py>,
    row: &V<'py>,
    origin: &str,
    auto: &str,
) -> PyResult<(String, String)> {
    let lang = translation_destination(row, origin, auto)?;
    if row.get_item("result_lang")?.is_none() {
        translation_target_language(db, &PyString::new(db.py(), &lang), &job.getattr("id")?)?;
    }
    Ok((origin.to_owned(), lang))
}

#[pyfunction]
pub(super) fn translation_read_scan<'py>(
    job: &V<'py>,
    sid: &V<'py>,
    actions: Triple<'py>,
    limits: (usize, usize),
    messages: (&str, &str),
    error: &V<'py>,
) -> PyResult<(usize, usize)> {
    let py = job.py();
    let (unread, read, save) = actions;
    let why = unread.call1((sid,))?;
    if !why.is_none() {
        return Err(PyErr::from_value(
            error.call1((format!("{}: {}", messages.0, why),))?,
        ));
    }
    let source = read.call1((sid,))?;
    let size = source.len()?;
    if size > limits.0 {
        return Err(PyErr::from_value(error.call1((messages.1,))?));
    }
    let rows = translation_rows(
        &job.getattr("id")?,
        &source,
        &py.None().into_bound(py),
        limits.1,
    )?;
    let count = rows.len();
    save.call1((job, source, PyList::new(py, rows)?))?;
    Ok((size, count))
}

#[pyfunction]
pub(super) fn translation_read_photo<'py>(
    job: &V<'py>,
    content: &str,
    timing: (f64, f64),
    dimensions: (u32, f64, f64),
    maximum: usize,
    save: &V<'py>,
    failure: Pair<'py>,
) -> PyResult<(usize, bool)> {
    if translation_free_recent(job, timing.0, timing.1)? {
        job.setattr("freed", true)?;
    }
    let (source, rows) =
        translation_photo_parts(&job.getattr("id")?, content, dimensions, maximum)?;
    let count = rows.len();
    if let Some(text) = source {
        save.call1((job, text, rows))?;
        return Ok((count, true));
    }
    if !crate::text::trim(content).is_empty() {
        return Err(PyErr::from_value(failure.0.call1((failure.1,))?));
    }
    Ok((count, false))
}

#[pyfunction]
pub(super) fn translation_resume_plan<'py>(
    uid: i64,
    tid: &V<'py>,
    actions: Quad<'py>,
    queue: &V<'py>,
    error: &V<'py>,
) -> PyResult<(V<'py>, &'static str)> {
    let (check, get, can_continue, saved) = actions;
    check.call1((uid,))?;
    let row = get.call1((uid, tid))?;
    if !can_continue.call1((&row,))?.is_truthy()? {
        return Err(PyErr::from_value(error.call1((
            409,
            obj!(tid.py(),"code"=>"nothing","message"=>"нечего продолжать — переведите заново"),
        ))?));
    }
    let engine = saved.call1((uid, &row))?;
    let lane = if row.get_item("kind")?.eq("text")? {
        "text"
    } else {
        "file"
    };
    queue.call1((uid, lane))?;
    Ok((engine, lane))
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_gateway_request, m)?)?;
    m.add_function(wrap_pyfunction!(scan_gateway_reply, m)?)?;
    m.add_function(wrap_pyfunction!(scan_retry_plan, m)?)?;
    m.add_function(wrap_pyfunction!(document_take_job, m)?)?;
    m.add_function(wrap_pyfunction!(document_cancel_request, m)?)?;
    m.add_function(wrap_pyfunction!(translation_claim, m)?)?;
    m.add_function(wrap_pyfunction!(translation_resolve_language, m)?)?;
    m.add_function(wrap_pyfunction!(translation_read_scan, m)?)?;
    m.add_function(wrap_pyfunction!(translation_read_photo, m)?)?;
    m.add_function(wrap_pyfunction!(translation_resume_plan, m)?)?;
    Ok(())
}
