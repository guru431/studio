//! Подготовка вариантов фото и видео, параметры повтора и очередь наблюдателя.
use crate::gallery::asked_prompt;
use crate::schema::{at, items};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub fn photo_limit(value: &str, default: usize) -> usize {
    if value.len() <= 2 && value.bytes().all(|b| b.is_ascii_digit()) {
        value
            .parse::<usize>()
            .ok()
            .filter(|n| (1..=16).contains(n))
            .unwrap_or(default)
    } else {
        default
    }
}

#[pyfunction]
pub fn photo_choice<'py>(
    gateways: &Value<'py>,
    format_: &str,
    capability: &str,
) -> PyResult<Option<(Value<'py>, Value<'py>)>> {
    for pair in gateways.try_iter()? {
        let (conn, models): (Value, Dict) = pair?.extract()?;
        if let Some(model) = photo_model(&models, format_, capability)? {
            return Ok(Some((conn, model)));
        }
    }
    Ok(None)
}

pub(super) fn photo_model<'py>(
    models: &Dict<'py>,
    format_: &str,
    capability: &str,
) -> PyResult<Option<Value<'py>>> {
    for (model, option) in models {
        if option.call_method1("get", ("format",))?.eq(format_)?
            && (capability.is_empty()
                || option
                    .call_method1(
                        "get",
                        ("capabilities", pyo3::types::PyTuple::empty(option.py())),
                    )?
                    .contains(capability)?)
        {
            return Ok(Some(model));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn photo_support(kind: &str, option: &Dict<'_>, feature: &str) -> PyResult<bool> {
    if kind != "srvllm" {
        return Ok(false);
    }
    match option.get_item("capabilities")? {
        Some(values) if !values.is_none() => values.contains(feature),
        _ => Ok(true),
    }
}

#[pyfunction]
pub fn photo_status<'py>(job: &Value<'py>, now: f64) -> PyResult<Dict<'py>> {
    let end = job
        .getattr("finished_at")?
        .extract::<Option<f64>>()?
        .unwrap_or(now);
    let elapsed = (end - job.getattr("started")?.extract::<f64>()?).max(0.) as u64;
    let out = PyDict::new(job.py());
    for key in ["id", "state", "detail", "model", "kind"] {
        out.set_item(key, job.getattr(key)?)?;
    }
    out.set_item("elapsed", elapsed)?;
    Ok(out)
}

#[pyfunction]
pub fn photo_recovered<'py>(
    row: &Value<'py>,
    conn: &Value<'py>,
    model: &Value<'py>,
    detail: &str,
    upscale_scale: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = obj!(row.py(),"conn"=>conn,"model"=>model,"started"=>row.get_item("created")?,
                 "state"=>"queued","detail"=>detail,"resumed"=>true,"upscale_scale"=>upscale_scale);
    for key in [
        "id",
        "user_id",
        "prompt",
        "size",
        "seed",
        "kind",
        "source_media_id",
        "mask_media_id",
    ] {
        out.set_item(key, row.get_item(key)?)?;
    }
    let strength = row.get_item("strength")?;
    if strength.is_none() {
        out.set_item("strength", 0.65)?;
    } else {
        out.set_item("strength", strength)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn fit_brush(
    format_: Option<&str>,
    width: u32,
    height: u32,
    target: (u32, u32),
    limit: u64,
) -> bool {
    let (w, h) = (u64::from(width), u64::from(height));
    format_ == Some("PNG")
        && (width, height) != target
        && width >= target.0
        && w * h <= limit
        && (w * u64::from(target.1)).abs_diff(h * u64::from(target.0)) <= w + h
}

#[pyfunction]
pub fn photo_request(fields: &Dict<'_>) -> PyResult<()> {
    if fields
        .get_item("seed")?
        .is_some_and(|s| s.eq("").unwrap_or(false))
    {
        fields.del_item("seed")?;
    }
    if let Some(raw) = fields.get_item("series")? {
        fields.set_item("series", crate::agent_json::json_decode(&raw)?)?;
    }
    Ok(())
}

#[pyfunction]
pub fn photo_variations<'py>(
    ids: &List<'py>,
    seeds: &List<'py>,
    strengths: &List<'py>,
    now: f64,
    original: &Value<'py>,
    edit: bool,
) -> PyResult<List<'py>> {
    let py = ids.py();
    let rows = PyList::empty(py);
    let kind = if edit { "edit" } else { "generation" };
    for (i, id) in ids.iter().enumerate() {
        let strength = strengths.get_item(i)?;
        let row = obj!(py, "id"=>id,"started"=>now-i as f64*0.001,"seed"=>seeds.get_item(i)?,"kind"=>kind,
            "strength"=>if strength.is_none(){original}else{&strength});
        if i > 0 {
            row.set_item("state", "queued")?;
            row.set_item(
                "detail",
                format!("в очереди серии · {} из {}", i + 1, ids.len()),
            )?;
        }
        rows.append(row)?;
    }
    Ok(rows)
}

#[pyfunction(signature=(*, image_id,kind,model,prompt,size,seed,strength,created))]
#[allow(clippy::too_many_arguments)]
pub fn image_step<'py>(
    image_id: &Value<'py>,
    kind: &Value<'py>,
    model: &Value<'py>,
    prompt: &Value<'py>,
    size: &Value<'py>,
    seed: &Value<'py>,
    strength: &Value<'py>,
    created: &Value<'py>,
) -> PyResult<Dict<'py>> {
    Ok(
        obj!(image_id.py(),"kind"=>kind,"image_id"=>image_id,"model"=>model,"prompt"=>prompt,"size"=>size,"seed"=>seed,"strength"=>strength,"created"=>created),
    )
}

#[pyfunction(signature=(*,video_id,prompt,prompt_source,seconds,quality,created))]
pub fn video_step<'py>(
    video_id: &Value<'py>,
    prompt: &Value<'py>,
    prompt_source: &Value<'py>,
    seconds: &Value<'py>,
    quality: &Value<'py>,
    created: &Value<'py>,
) -> PyResult<Dict<'py>> {
    Ok(
        obj!(video_id.py(),"kind"=>"video","video_id"=>video_id,"prompt"=>prompt,"prompt_source"=>prompt_source,"seconds"=>seconds,"quality"=>quality,"created"=>created),
    )
}

#[pyfunction]
pub fn photo_step<'py>(
    job: &Value<'py>,
    strength: &Value<'py>,
    label: &Value<'py>,
    seed_supported: bool,
) -> PyResult<Dict<'py>> {
    let py = job.py();
    let scale = job.getattr("upscale_scale")?;
    let kind = if !scale.is_none() {
        PyString::new(py, "upscale").into_any()
    } else if job.getattr("mask_media_id")?.is_truthy()? {
        PyString::new(py, "brush").into_any()
    } else {
        job.getattr("kind")?
    };
    let model = job.getattr("model")?;
    let step = image_step(
        &job.getattr("id")?,
        &kind,
        &model,
        &job.getattr("prompt")?,
        &job.getattr("size")?,
        &job.getattr("seed")?,
        strength,
        &job.getattr("started")?,
    )?;
    if !scale.is_none() {
        step.set_item("scale", scale)?;
    }
    step.set_item("seed_supported", seed_supported)?;
    step.set_item(
        "model_label",
        if label.is_truthy()? { label } else { &model },
    )?;
    Ok(step)
}

#[pyfunction]
pub fn photo_result<'py>(
    body: &Value<'py>,
) -> PyResult<(bool, Option<Value<'py>>, Option<Value<'py>>)> {
    let Some(item) = items(at(body, &["data"]))
        .next()
        .and_then(|v| v.cast_into::<PyDict>().ok())
    else {
        return Ok((false, None, None));
    };
    let value = item.get_item("b64_json")?;
    let seed = item
        .get_item("seed")?
        .filter(|v| v.is_instance_of::<PyInt>() && !v.is_instance_of::<PyBool>());
    Ok((item.contains("url")? && value.is_none(), value, seed))
}

#[pyfunction]
pub fn video_request<'py>(fields: &Dict<'py>) -> PyResult<(Option<Value<'py>>, Dict<'py>)> {
    let source = fields.get_item("source_media_id")?;
    if source.is_some() {
        fields.del_item("source_media_id")?;
    }
    if let Some(prompt) = fields.get_item("prompt")? {
        fields.set_item(
            "prompt",
            prompt
                .extract::<&str>()?
                .replace("\r\n", "\n")
                .replace('\r', "\n"),
        )?;
    }
    let out = PyDict::new(fields.py());
    for (key, value) in fields {
        if !value.eq("")? {
            out.set_item(key, value)?;
        }
    }
    Ok((source, out))
}

#[pyfunction]
pub fn video_profile<'py>(body: &Value<'py>, option: &Dict<'py>) -> PyResult<Option<Dict<'py>>> {
    let py = body.py();
    if let Some(fixed) = option.get_item("fixed_seconds")?.filter(|v| !v.is_none()) {
        if !body.getattr("seconds")?.eq(&fixed)? {
            return Ok(Some(
                obj!(py,"code"=>"seconds","message"=>format!("длительность для модели — {fixed} с")),
            ));
        }
    }
    if option
        .get_item("format")?
        .is_some_and(|v| v.eq("video_native").unwrap_or(false))
    {
        body.setattr("quality", "native")?;
        body.setattr("smooth", false)?;
    } else if body.getattr("quality")?.eq("native")? {
        return Ok(Some(
            obj!(py,"code"=>"quality","message"=>"для модели не задан нативный профиль видео"),
        ));
    }
    Ok(None)
}

#[pyfunction]
pub fn video_repeat<'py>(row: &Value<'py>) -> PyResult<Dict<'py>> {
    let sequence = row.get_item("sequence_seconds")?;
    let out = obj!(row.py(),"prompt"=>asked_prompt(row)?,"sequence_seconds"=>&sequence,
        "quality"=>row.get_item("quality")?,"smooth"=>row.get_item("smooth")?.is_truthy()?,"model"=>row.get_item("model")?);
    if sequence.is_truthy()? {
        out.set_item("seconds", 5)?;
    } else {
        out.set_item("seconds", row.get_item("seconds")?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn video_arguments<'py>(row: &Value<'py>, seconds: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = row.py();
    let video = row.get_item("video")?;
    let arguments = if video.is_truthy()? {
        let args = crate::agent_json::json_decode(&video)?
            .get_item("arguments")?
            .cast_into::<PyDict>()?;
        if args.contains("seed")? {
            args.del_item("seed")?;
        }
        args
    } else {
        let args = PyDict::new(py);
        if !seconds.is_none() {
            args.set_item("seconds", seconds)?;
        }
        let model = row.get_item("requested_model")?;
        if model.is_truthy()? {
            args.set_item("model", model)?;
        }
        args
    };
    let prompt = row.get_item("prompt")?;
    if prompt.is_truthy()? {
        arguments.set_item("prompt", prompt)?;
    }
    Ok(arguments)
}

#[pyfunction]
pub fn video_error(body: &Dict<'_>) -> PyResult<String> {
    let text = match body.get_item("error")? {
        Some(error) if error.is_instance_of::<PyDict>() => at(&error, &["message"]),
        other => other,
    };
    let mut message = "ролик не получился".to_string();
    if let Some(text) = text
        .filter(|s| s.is_truthy().unwrap_or(false))
        .or(body.get_item("detail")?)
    {
        if text.is_truthy()? {
            message.push_str(": ");
            message.extend(text.str()?.extract::<&str>()?.chars().take(300));
        }
    }
    Ok(message)
}

#[pyfunction]
pub fn video_download<'py>(headers: &Value<'py>) -> PyResult<Dict<'py>> {
    let length = headers.call_method1("get", ("content-length", ""))?;
    let length = length.extract::<&str>()?;
    let total = if length.len() <= 10
        && length.bytes().all(|c| c.is_ascii_digit())
        && headers
            .call_method1("get", ("content-encoding", "identity"))?
            .eq("identity")?
    {
        length.parse::<u64>().ok().filter(|n| *n > 0)
    } else {
        None
    };
    Ok(obj!(headers.py(),"received"=>0,"total"=>total))
}

#[pyfunction]
pub fn video_segment(row: &Value<'_>) -> PyResult<(i64, i64, i64)> {
    let assembled = row.get_item("assembled_seconds")?.extract::<i64>()?
        + row.get_item("seconds")?.extract::<i64>()?;
    let remaining = row.get_item("sequence_seconds")?.extract::<i64>()? - assembled;
    Ok((
        assembled,
        remaining,
        if remaining == 0 {
            assembled
        } else {
            remaining.min(5)
        },
    ))
}

#[pyfunction]
pub fn video_poll<'py>(
    rows: &List<'py>,
    paused: &Dict<'py>,
    watching: &Dict<'py>,
    limit: usize,
    turns: &Value<'py>,
    now: f64,
) -> PyResult<List<'py>> {
    let py = rows.py();
    for pair in paused.items() {
        if pair.get_item(1)?.le(now)? {
            paused.del_item(pair.get_item(0)?)?;
        }
    }
    let groups = PyDict::new(py);
    for row in rows {
        let id = row.get_item("connection_id")?;
        match groups.get_item(&id)? {
            Some(group) => group.cast::<PyList>()?.append(row)?,
            None => groups.set_item(id, PyList::new(py, [row])?)?,
        }
    }
    let chosen = PyList::empty(py);
    if groups.is_empty() {
        return Ok(chosen);
    }
    let shift = turns.call_method0("__next__")?.extract::<usize>()? % groups.len();
    let keys = groups.keys();
    for index in 0..keys.len() {
        if watching.len() + chosen.len() >= limit {
            break;
        }
        let id = keys.get_item((index + shift) % keys.len())?;
        if watching.contains(&id)? || paused.call_method1("get", (&id, 0))?.gt(now)? {
            continue;
        }
        chosen.append((&id, groups.as_any().get_item(&id)?))?;
    }
    Ok(chosen)
}

#[pyfunction]
pub fn gallery_page<'py>(rows: &Value<'py>, limit: usize, newer: bool) -> PyResult<List<'py>> {
    let mut entries = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        let key = (
            row.get_item("created")?.extract::<f64>()?,
            row.get_item("id")?.extract::<String>()?,
        );
        entries.push((key, row));
    }
    entries.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
    let offset = if newer && limit > 0 {
        entries.len().saturating_sub(limit)
    } else {
        0
    };
    let count = if newer && limit == 0 {
        entries.len()
    } else {
        limit
    };
    PyList::new(
        rows.py(),
        entries
            .into_iter()
            .skip(offset)
            .take(count)
            .map(|(_, row)| row),
    )
}

#[pyfunction]
pub fn photo_current<'py>(
    jobs: &Value<'py>,
    user_id: &Value<'py>,
    kinds: &Value<'py>,
    terminal: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    let mut best: Option<Value> = None;
    for job in jobs.try_iter()? {
        let job = job?;
        if !job.getattr("user_id")?.eq(user_id)? || !kinds.contains(job.getattr("kind")?)? {
            continue;
        }
        let state = job.getattr("state")?;
        if terminal.contains(&state)?
            && (!state.eq("done")? || job.getattr("description")?.is_none())
        {
            continue;
        }
        if let Some(current) = &best {
            if !job.getattr("started")?.gt(current.getattr("started")?)? {
                continue;
            }
        }
        best = Some(job);
    }
    Ok(best)
}
