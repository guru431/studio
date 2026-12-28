//! Подготовка запросов галереи и жизненный цикл текстовых заданий.
use crate::agent_json::json_encode;
use crate::gallery_tasks::{photo_step, video_step};
use crate::history_queries::marks;
use crate::media_gateway::video_initial;
use crate::photo::photo_expired;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn gallery_ancestors<'py>(
    uid: i64,
    sources: &List<'py>,
    depth: usize,
) -> PyResult<(String, List<'py>)> {
    let args = sources.get_slice(0, sources.len());
    args.insert(0, uid)?;
    args.append(uid)?;
    args.append(depth)?;
    let marks = marks(sources.len(), ",");
    Ok((
        format!(
            "WITH RECURSIVE ancestors(id, media_id, source_media_id, steps, depth) AS ( \
                 SELECT id, media_id, source_media_id, json_array_length(chain), 1 FROM images \
                 WHERE user_id = ? AND media_id IN ({marks}) \
                 UNION SELECT i.id, i.media_id, i.source_media_id, json_array_length(i.chain), a.depth + 1 \
                 FROM images i JOIN ancestors a ON i.media_id = a.source_media_id \
                 WHERE i.user_id = ? AND a.steps IS NULL AND a.depth < ?) \
                 SELECT id, media_id, source_media_id, steps FROM ancestors"
        ),
        args,
    ))
}

#[pyfunction]
pub(super) fn photo_recovery<'py>(
    now: f64,
    seconds: f64,
    interrupted: &Value<'py>,
    restarting: &Value<'py>,
    resumed: &Value<'py>,
) -> PyResult<Value<'py>> {
    let deadline = now - seconds;
    let stop = "UPDATE images SET state = 'error', detail = ?, finished = COALESCE(finished, ?) \
                WHERE (state IN ('working', 'cancelling', 'queued') OR (state = 'error' AND detail = ?)) \
                AND (state = 'cancelling' OR detail = ? OR deleted IS NOT NULL OR (state = 'error' AND finished < ?) \
                OR (state IN ('working', 'queued') AND created < ?) \
                OR user_id NOT IN (SELECT id FROM users WHERE disabled = 0))";
    let retry = "UPDATE images SET state = 'queued', detail = ?, finished = NULL \
                 WHERE state IN ('working', 'queued') OR (state = 'error' AND detail = ?)";
    Ok((
        (
            stop,
            (interrupted, now, restarting, resumed, deadline, deadline),
        ),
        (retry, (resumed, restarting)),
    )
        .into_pyobject(resumed.py())?
        .into_any())
}

fn snapshot<'py>(before: &List<'py>, step: Dict<'py>) -> PyResult<Value<'py>> {
    let chain = before.get_slice(0, before.len());
    chain.append(step)?;
    json_encode(chain.as_any(), false, true, false, None, None)
}

#[pyfunction]
pub(super) fn photo_record<'py>(
    job: &Value<'py>,
    before: &List<'py>,
    strength: &Value<'py>,
    label: &Value<'py>,
    seed_supported: bool,
    route: &Value<'py>,
) -> PyResult<(&'static str, List<'py>)> {
    let step = photo_step(job, strength, label, seed_supported)?;
    let values = PyList::empty(job.py());
    for name in ["id", "user_id", "kind", "model", "prompt", "size", "seed"] {
        values.append(job.getattr(name)?)?;
    }
    values.append(strength)?;
    for name in [
        "source_media_id",
        "mask_media_id",
        "state",
        "detail",
        "started",
    ] {
        values.append(job.getattr(name)?)?;
    }
    values.append(snapshot(before, step)?)?;
    values.append(route)?;
    Ok((
        "INSERT INTO images(id, user_id, kind, model, prompt, size, seed, strength, source_media_id, \
         mask_media_id, state, detail, created, chain, route) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        values,
    ))
}

#[pyfunction]
fn photo_prune(jobs: &Dict<'_>, now: f64, keep: f64, text_keep: f64) -> PyResult<()> {
    let (expired, delivered) = photo_expired(&jobs.call_method0("values")?, now, keep, text_keep)?;
    for id in expired {
        jobs.call_method1("pop", (id, jobs.py().None()))?;
    }
    for job in delivered {
        job.setattr("description", jobs.py().None())?;
    }
    Ok(())
}

#[pyfunction]
fn photo_acknowledge(job: &Value<'_>, uid: i64, kind: &str) -> PyResult<()> {
    if !job.is_none()
        && job.getattr("user_id")?.eq(uid)?
        && job.getattr("kind")?.eq(kind)?
        && job.getattr("state")?.eq("done")?
    {
        job.setattr("description", job.py().None())?;
    }
    Ok(())
}

#[pyfunction]
fn photo_forget(jobs: &Value<'_>, uid: i64, cancel: &Value<'_>) -> PyResult<()> {
    for job in jobs.try_iter()? {
        let job = job?;
        if job.getattr("user_id")?.eq(uid)? {
            job.setattr("description", job.py().None())?;
            cancel.call1((job,))?;
        }
    }
    Ok(())
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
pub(super) fn video_record<'py>(
    answer: &Dict<'py>,
    active: &Value<'py>,
    seed: &Value<'py>,
    before: &List<'py>,
    video_id: &Value<'py>,
    uid: &Value<'py>,
    conn_id: &Value<'py>,
    gateway_id: &Value<'py>,
    source_id: &Value<'py>,
    prompt: &Value<'py>,
    body: &Value<'py>,
    started: &Value<'py>,
) -> PyResult<(&'static str, List<'py>)> {
    let initial = video_initial(answer, active, seed)?;
    let prompt_source = initial.get_item(3)?;
    let seconds = body.getattr("seconds")?;
    let sequence = body.getattr("sequence_seconds")?;
    let quality = body.getattr("quality")?;
    let total = if sequence.is_truthy()? {
        &sequence
    } else {
        &seconds
    };
    let step = video_step(video_id, prompt, &prompt_source, total, &quality, started)?;
    let values = PyList::new(
        answer.py(),
        [
            video_id,
            uid,
            conn_id,
            gateway_id,
            source_id,
            prompt,
            &prompt_source,
            &seconds,
            &quality,
        ],
    )?;
    values.append(u8::from(body.getattr("smooth")?.is_truthy()?))?;
    for index in [4, 0, 1, 2] {
        values.append(initial.get_item(index)?)?;
    }
    values.append(started)?;
    values.append(snapshot(before, step)?)?;
    values.append(body.getattr("model")?)?;
    values.append(sequence)?;
    Ok((
        "INSERT INTO videos(id, user_id, connection_id, gateway_id, source_media_id, prompt, prompt_source, \
         seconds, quality, smooth, seed, state, progress, detail, created, chain, model, sequence_seconds) \
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        values,
    ))
}

#[pyfunction]
pub(super) fn video_completion<'py>(
    video_id: &Value<'py>,
    status: &str,
    detail: &str,
    media_id: &Value<'py>,
    partial: &Value<'py>,
    now: f64,
    where_active: &str,
) -> PyResult<(String, Value<'py>)> {
    let (status, detail, media) = if partial.is_truthy()? {
        (
            "done",
            "Сохранена готовая часть ролика",
            partial.get_item(0)?,
        )
    } else {
        (status, detail, media_id.clone())
    };
    let progress = if status == "done" {
        ", progress = 100, seconds = coalesce(nullif(assembled_seconds,0), seconds)"
    } else {
        ""
    };
    Ok((
        format!(
            "UPDATE videos SET state = ?, detail = ?, media_id = ?, finished = ?{progress} WHERE id = ? AND {where_active}"
        ),
        (status, detail, media, now, video_id)
            .into_pyobject(video_id.py())?
            .into_any(),
    ))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(gallery_ancestors, m)?)?;
    m.add_function(wrap_pyfunction!(photo_recovery, m)?)?;
    m.add_function(wrap_pyfunction!(photo_record, m)?)?;
    m.add_function(wrap_pyfunction!(photo_prune, m)?)?;
    m.add_function(wrap_pyfunction!(photo_acknowledge, m)?)?;
    m.add_function(wrap_pyfunction!(photo_forget, m)?)?;
    m.add_function(wrap_pyfunction!(video_record, m)?)?;
    m.add_function(wrap_pyfunction!(video_completion, m)?)?;
    Ok(())
}
