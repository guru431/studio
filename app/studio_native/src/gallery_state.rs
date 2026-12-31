//! Состояния серии фото, выдача текстовых результатов и сборка страниц галереи.
use crate::gallery_tasks::video_step;
use crate::photo::photo_text;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyTuple};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Args<'py> = Bound<'py, PyTuple>;
type Filters<'py> = (&'static str, &'static str, Args<'py>, Option<Args<'py>>);

#[pyfunction]
pub(super) fn gallery_filters<'py>(
    model: &Value<'py>,
    after: &Value<'py>,
    after_id: &Value<'py>,
) -> PyResult<Filters<'py>> {
    if after.is_none() != after_id.is_none() {
        return Err(PyValueError::new_err("after и after_id — только вместе"));
    }
    let py = model.py();
    let newer = if after.is_none() {
        None
    } else {
        Some(PyTuple::new(py, [after, after_id])?)
    };
    if model.is_truthy()? {
        Ok((
            " AND deleted IS NULL AND model = ?",
            " AND model = ?",
            PyTuple::new(py, [model])?,
            newer,
        ))
    } else {
        Ok((" AND deleted IS NULL", "", PyTuple::empty(py), newer))
    }
}

#[pyfunction]
pub(super) fn gallery_mcp_query<'py>(
    uid: &Value<'py>,
    ident: &Value<'py>,
    video: bool,
    status: bool,
) -> PyResult<(String, Args<'py>)> {
    let column = if video { "f.media_id" } else { "m.id" };
    let py = uid.py();
    if status {
        Ok((
            format!(
                " AND j.user_id = ? AND (COALESCE({column}, j.id) = ? OR j.id = ?) ORDER BY {column} LIMIT 1"
            ),
            PyTuple::new(py, [uid, ident, ident])?,
        ))
    } else {
        Ok((
            format!(" AND j.user_id = ? AND COALESCE({column}, j.id) = ?"),
            PyTuple::new(py, [uid, ident])?,
        ))
    }
}

#[pyfunction]
pub(super) fn photo_bind_series(jobs: &List<'_>, task: &Value<'_>) -> PyResult<()> {
    let series = (jobs.len() > 1).then_some(jobs);
    for job in jobs {
        job.setattr("series", series)?;
        job.setattr("task", task)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn photo_end_queued(
    job: &Value<'_>,
    state: &str,
    detail: &str,
    now: f64,
) -> PyResult<()> {
    job.setattr("state", state)?;
    job.setattr("detail", detail)?;
    job.setattr("finished_at", now)?;
    job.setattr("image", job.py().None())?;
    job.setattr("mask", job.py().None())?;
    job.setattr("prompt", "")
}

#[pyfunction]
pub(super) fn photo_cancel(
    job: &Value<'_>,
    cancelling: &str,
    now: &Value<'_>,
) -> PyResult<Option<&'static str>> {
    match job.getattr("state")?.extract::<&str>()? {
        "working" => {
            job.setattr("state", "cancelling")?;
            job.setattr("detail", cancelling)?;
            Ok(Some("cancelling"))
        }
        "queued" => {
            photo_end_queued(job, "cancelled", "отменено", now.call0()?.extract()?)?;
            Ok(Some("cancelled"))
        }
        _ => Ok(None),
    }
}

#[pyfunction(signature=(jobs,user_id=None))]
pub(super) fn photo_tasks<'py>(
    jobs: &Value<'py>,
    user_id: Option<&Value<'py>>,
) -> PyResult<Bound<'py, PySet>> {
    let tasks = PySet::empty(jobs.py())?;
    for job in jobs.try_iter()? {
        let job = job?;
        if let Some(uid) = user_id {
            if !job.getattr("user_id")?.eq(uid)? {
                continue;
            }
        }
        let task = job.getattr("task")?;
        if task.is_truthy()? && !task.call_method0("done")?.is_truthy()? {
            tasks.add(task)?;
        }
    }
    Ok(tasks)
}

#[pyfunction]
pub(super) fn photo_accept_text(
    job: &Value<'_>,
    body: &Dict<'_>,
    words: &Dict<'_>,
) -> PyResult<Option<(&'static str, String)>> {
    let (text, truncated) = photo_text(body);
    job.setattr("truncated", truncated)?;
    let kind = job.getattr("kind")?;
    if text.is_empty() {
        return Ok(Some((
            "no_description",
            words.as_any().get_item(kind)?.get_item(2)?.extract()?,
        )));
    }
    if truncated && kind.eq("translation")? {
        return Ok(Some((
            "length",
            "перевод не уместился в ответ модели — сократите промпт".to_owned(),
        )));
    }
    job.setattr("description", text)?;
    Ok(None)
}

#[pyfunction]
pub(super) fn photo_deliver<'py>(
    job: &Value<'py>,
    now: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let text = job.getattr("description")?;
    if text.is_none() {
        return Ok(None);
    }
    if job.getattr("delivered_at")?.is_none() {
        job.setattr("delivered_at", now.call0()?)?;
    }
    Ok(Some(
        obj!(job.py(),"state"=>"done","text"=>text,"truncated"=>job.getattr("truncated")?),
    ))
}

#[pyfunction]
pub(super) fn photo_release_ocr(
    options: &Dict<'_>,
    results: &Dict<'_>,
    labels: &Dict<'_>,
) -> PyResult<Option<String>> {
    let Some((model, option)) = options.iter().next() else {
        return Ok(None);
    };
    if model.is_none() {
        return Ok(None);
    }
    let name = if results.contains(&model)? {
        format!("ocr: {model}")
    } else {
        model.extract()?
    };
    let label = option.call_method1("get", ("label",))?;
    labels.set_item(&name, if label.is_truthy()? { label } else { model })?;
    Ok(Some(name))
}

#[pyfunction]
pub(super) fn photo_release_wait<'py>(
    job: &Value<'py>,
    kinds: &Value<'py>,
    success: bool,
    done_wait: &Value<'py>,
    cancel_wait: &Value<'py>,
) -> PyResult<Option<(bool, Value<'py>)>> {
    if !kinds.contains(job.getattr("kind")?)? || !job.getattr("description_started")?.is_truthy()? {
        return Ok(None);
    }
    let cancelled = job.getattr("state")?.eq("cancelling")?;
    let wait = if success && !cancelled {
        done_wait
    } else {
        cancel_wait
    };
    Ok(Some((cancelled, wait.clone())))
}

#[pyfunction]
pub(super) fn video_sources<'py>(rows: &Value<'py>) -> PyResult<List<'py>> {
    let sources = PySet::empty(rows.py())?;
    for row in rows.try_iter()? {
        let row = row?;
        if row.get_item("chain")?.is_none() {
            let id = row.get_item("source_media_id")?;
            if !id.is_none() {
                sources.add(id)?;
            }
        }
    }
    PyList::new(rows.py(), sources.iter())
}

#[pyfunction]
pub(super) fn video_ancestors<'py>(rows: &Value<'py>) -> PyResult<Dict<'py>> {
    let parents = PyDict::new(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        parents.set_item(row.get_item("media_id")?, row)?;
    }
    Ok(parents)
}

#[pyfunction]
pub(super) fn video_mcp_chain(out: &Dict<'_>, annotated: &List<'_>) -> PyResult<()> {
    let row = out.as_any();
    let step = video_step(
        &row.get_item("id")?,
        &row.get_item("prompt")?,
        &row.get_item("prompt_source")?,
        &row.get_item("seconds")?,
        &row.get_item("quality")?,
        &row.get_item("created")?,
    )?;
    let media = row.get_item("media_id")?;
    if media.is_truthy()? {
        step.set_item("media_id", media)?;
    }
    let chain = annotated.get_slice(0, annotated.len());
    chain.append(step)?;
    out.set_item("chain", chain)
}

#[pyfunction]
pub(super) fn video_repeat_source<'py>(
    reply: &Value<'py>,
) -> PyResult<(Value<'py>, Option<Value<'py>>)> {
    let saved = reply.get_item("history")?;
    let result = saved.get_item("result")?;
    let source = if result.is_truthy()? {
        let video = result.call_method1("get", ("video",))?;
        if video.is_truthy()? {
            Some(video.call_method1("get", ("source_media_id",))?)
        } else {
            None
        }
    } else {
        None
    };
    Ok((saved.get_item("id")?, source))
}

#[pyfunction]
pub(super) fn video_repeat_items<'py>(
    rows: &Value<'py>,
    render: &Value<'py>,
    message: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let items = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        if !row.is_none() {
            items.append(render.call1((row,))?)?;
        }
    }
    Ok(obj!(rows.py(),"items"=>items,"message"=>message))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(gallery_filters, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_mcp_query, m)?)?;
    m.add_function(wrap_pyfunction!(photo_bind_series, m)?)?;
    m.add_function(wrap_pyfunction!(photo_end_queued, m)?)?;
    m.add_function(wrap_pyfunction!(photo_cancel, m)?)?;
    m.add_function(wrap_pyfunction!(photo_tasks, m)?)?;
    m.add_function(wrap_pyfunction!(photo_accept_text, m)?)?;
    m.add_function(wrap_pyfunction!(photo_deliver, m)?)?;
    m.add_function(wrap_pyfunction!(photo_release_ocr, m)?)?;
    m.add_function(wrap_pyfunction!(photo_release_wait, m)?)?;
    m.add_function(wrap_pyfunction!(video_sources, m)?)?;
    m.add_function(wrap_pyfunction!(video_ancestors, m)?)?;
    m.add_function(wrap_pyfunction!(video_mcp_chain, m)?)?;
    m.add_function(wrap_pyfunction!(video_repeat_source, m)?)?;
    m.add_function(wrap_pyfunction!(video_repeat_items, m)?)?;
    Ok(())
}
