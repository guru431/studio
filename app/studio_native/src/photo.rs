//! Формы и сроки жизни заданий галереи.
use crate::jobs::series_strengths;
use crate::schema::{at, is, items, string};
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Series = (usize, String, Vec<Option<f64>>);

#[pyfunction]
pub fn source_chain<'py>(
    media_id: &Value<'py>,
    local: &Value<'py>,
    external: &Value<'py>,
    depth: usize,
) -> PyResult<Bound<'py, PyList>> {
    let py = media_id.py();
    let seen = PySet::empty(py)?;
    let mut mid = media_id.clone();
    let mut tail = Vec::new();
    let out = PyList::empty(py);
    while !mid.is_none() {
        let chain = local.call1((&mid,))?;
        if !chain.is_none() {
            out.call_method1("extend", (chain,))?;
            break;
        }
        if seen.len() < depth && !seen.contains(&mid)? {
            let photo = external.call1((&mid,))?;
            if !photo.is_none() {
                seen.add(&mid)?;
                mid = photo.get_item("source_media_id")?;
                tail.push(photo.get_item("chain")?);
                continue;
            }
        }
        out.append(obj!(py, "kind" => "upload", "media_id" => mid))?;
        break;
    }
    for chain in tail.into_iter().rev() {
        out.call_method1("extend", (chain,))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn visible_chain<'py>(chain: &Value<'py>, live: &Value<'py>) -> PyResult<Vec<Dict<'py>>> {
    let mut out = Vec::new();
    for step in chain.try_iter()? {
        let step = step?.cast::<PyDict>()?.copy()?;
        if let Some(id) = step.get_item("image_id")? {
            let kind = if step
                .get_item("mcp_job_id")?
                .map(|v| v.is_truthy())
                .transpose()?
                .unwrap_or(false)
            {
                "mcp"
            } else {
                "image"
            };
            step.set_item("gone", !live.call1((kind, id))?.is_truthy()?)?;
        } else if let Some(id) = step.get_item("video_id")? {
            step.set_item("gone", !live.call1(("video", id))?.is_truthy()?)?;
        }
        if let Some(id) = step.get_item("media_id")? {
            if !id.is_truthy()? || !live.call1(("media", id))?.is_truthy()? {
                step.del_item("media_id")?;
            }
        }
        out.push(step);
    }
    Ok(out)
}

#[pyfunction]
pub fn photo_expired<'py>(
    jobs: &Value<'py>,
    now: f64,
    keep: f64,
    text_keep: f64,
) -> PyResult<(Vec<String>, Vec<Value<'py>>)> {
    let mut expired = Vec::new();
    let mut delivered = Vec::new();
    for job in jobs.try_iter()? {
        let job = job?;
        let shown = job.getattr("delivered_at")?.extract::<Option<f64>>()?;
        let done = job.getattr("finished_at")?.extract::<Option<f64>>()?;
        let old = shown.is_some_and(|t| now - t > text_keep);
        if done.is_some_and(|t| now - t > keep) && (shown.is_none() || old) {
            expired.push(job.getattr("id")?.extract()?);
        } else if old {
            delivered.push(job);
        }
    }
    Ok((expired, delivered))
}

#[pyfunction]
pub fn photo_series(
    series: &Value<'_>,
    strength: f64,
    edit: bool,
    kind: &str,
    option: &Dict<'_>,
) -> PyResult<Series> {
    let allowed = edit
        && kind == "srvllm"
        && option
            .get_item("capabilities")?
            .map(|v| v.contains("strength"))
            .transpose()?
            .unwrap_or(false);
    let (count, vary) = if series.is_none() {
        (1, "seed".to_owned())
    } else {
        (
            series.getattr("count")?.extract::<u8>()? as usize,
            series.getattr("vary")?.extract()?,
        )
    };
    if vary != "strength" {
        return Ok((count, vary, vec![allowed.then_some(strength); count]));
    }
    if !allowed {
        return Err(PyValueError::new_err(
            "серия по силе — только модели с силой изменения и с исходным фото",
        ));
    }
    let end = series
        .getattr("strength_to")?
        .extract::<Option<f64>>()?
        .ok_or_else(|| PyValueError::new_err("для серии по силе нужна сила «до»"))?;
    let values = series_strengths(strength, end, count).map_err(|_| {
        PyValueError::new_err(format!("слишком узкий диапазон для {count} вариантов"))
    })?;
    Ok((count, vary, values.into_iter().map(Some).collect()))
}

#[pyfunction]
pub fn photo_slots<'py>(models: &Dict<'py>) -> PyResult<Dict<'py>> {
    let out = PyDict::new(models.py());
    for (model, option) in models {
        if let Some(slot) = at(&option, &["release_id"]) {
            if slot.is_truthy()?
                && !is(&option, &["format"], "description")
                && !out.contains(&slot)?
            {
                out.set_item(slot, model)?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn photo_payload<'py>(
    job: &Value<'py>,
    external_sizes: Option<&Dict<'py>>,
) -> PyResult<Dict<'py>> {
    let py = job.py();
    let edit = !job.getattr("image")?.is_none();
    let option = job.getattr("options")?;
    let size = job.getattr("size")?;
    let mapped = at(&option, &["image_sizes"])
        .map(|sizes| sizes.cast::<PyDict>()?.get_item(&size))
        .transpose()?
        .flatten();
    let out = obj!(py, "model" => job.getattr("gateway_model")?, "prompt" => job.getattr("prompt")?, "n" => 1);
    if let Some(defaults) = external_sizes {
        out.set_item("response_format", "b64_json")?;
        if let Some(value) = mapped.or(defaults.get_item(size)?) {
            out.set_item("size", value)?;
        }
    } else {
        out.set_item("size", mapped.unwrap_or(size))?;
        out.set_item("response_format", "b64_json")?;
        match at(&option, &["capabilities"]).filter(|caps| !caps.is_none()) {
            Some(caps) => {
                if caps.contains("seed")? {
                    out.set_item("seed", job.getattr("seed")?)?;
                }
                if edit && caps.contains("strength")? {
                    out.set_item("strength", job.getattr("strength")?)?;
                }
            }
            None => out.set_item("seed", job.getattr("seed")?)?,
        }
    }
    if edit {
        let fields = PyDict::new(py);
        for (key, value) in out {
            fields.set_item(key, value.str()?)?;
        }
        return Ok(fields);
    }
    Ok(out)
}

#[pyfunction]
pub fn photo_description<'py>(
    py: Python<'py>,
    model: &str,
    prompt: &str,
    image: Option<&[u8]>,
    description: &str,
    translation: &str,
    tokens: usize,
) -> PyResult<Dict<'py>> {
    let (content, limit) = if let Some(bytes) = image {
        let data = std::str::from_utf8(bytes).map_err(|_| PyValueError::new_err("image"))?;
        let image = obj!(py, "url" => format!("data:image/png;base64,{data}"));
        let list = PyList::new(
            py,
            [
                obj!(py, "type" => "text", "text" => description),
                obj!(py, "type" => "image_url", "image_url" => image),
            ],
        )?;
        (list.into_any(), 4096)
    } else {
        (
            PyString::new(py, &format!("{translation}{prompt}")).into_any(),
            tokens,
        )
    };
    let message = obj!(py, "role" => "user", "content" => content);
    Ok(
        obj!(py, "model" => model, "messages" => PyList::new(py, [message])?,
        "temperature" => 0.2, "max_tokens" => limit,
        "chat_template_kwargs" => obj!(py, "enable_thinking" => false)),
    )
}

#[pyfunction]
pub fn photo_text(response: &Dict<'_>) -> (String, bool) {
    let Some(choice) = items(at(response, &["choices"])).next() else {
        return (String::new(), false);
    };
    let value = at(&choice, &["message", "content"])
        .and_then(string)
        .unwrap_or_default();
    let text = trim(&value);
    (
        text.to_owned(),
        !text.is_empty() && is(&choice, &["finish_reason"], "length"),
    )
}

#[pyfunction]
pub fn photo_text_jobs<'py>(
    jobs: &Value<'py>,
    after: f64,
    titles: &Value<'py>,
    states: &Value<'py>,
    cancel: &Value<'py>,
) -> PyResult<Vec<Dict<'py>>> {
    let py = jobs.py();
    let mut out = Vec::new();
    for job in jobs.try_iter()? {
        let job = job?;
        let end = job.getattr("finished_at")?;
        if end.is_truthy()? && end.lt(after)? {
            continue;
        }
        let kind = job.getattr("kind")?;
        let id = job.getattr("id")?;
        let item = obj!(py, "section" => "photo", "id" => &id, "kind" => &kind,
            "title" => titles.get_item(&kind)?, "detail" => job.getattr("detail")?,
            "started" => job.getattr("started")?, "finished" => &end, "href" => "photo");
        if end.is_none() {
            item.set_item("state", "running")?;
            item.set_item("cancel", cancel.call_method1("format", (id,))?)?;
        } else {
            item.set_item("state", states.get_item(job.getattr("state")?)?)?;
        }
        out.push(item);
    }
    Ok(out)
}
