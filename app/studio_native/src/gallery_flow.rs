//! Запуск и завершение серий, привязка роликов и контрольные точки видео.
use crate::gallery_tasks::photo_variations;
use crate::jobs::video_update;
use crate::media_gateway::{video_candidates, video_form, video_initial};
use crate::text::trim;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyKeyError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use pyo3::types::{PySet, PyString};

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub(super) fn photo_input_error(
    body: &Value<'_>,
    image: &Value<'_>,
    mask: &Value<'_>,
    brush: &str,
) -> PyResult<Option<(String, u16)>> {
    let saved = !body.getattr("mask_media_id")?.is_none();
    if image.is_none() {
        if saved || !mask.is_none() {
            return Ok(Some((brush.to_owned(), 422)));
        }
        if body.getattr("size")?.eq("original")? {
            return Ok(Some(("для исходного размера нужно фото".to_owned(), 422)));
        }
    }
    if !mask.is_none() && saved {
        return Ok(Some((
            "нужна одна маска: файл или маска прежней правки".to_owned(),
            400,
        )));
    }
    Ok(None)
}

#[pyfunction]
pub(super) fn photo_batch<'py>(
    factory: &Value<'py>,
    identifiers: &List<'py>,
    seeds: &List<'py>,
    strengths: &List<'py>,
    now: f64,
    body: &Value<'py>,
    common: &Dict<'py>,
) -> PyResult<List<'py>> {
    let edit = !common.as_any().get_item("image")?.is_none();
    let variants = photo_variations(
        identifiers,
        seeds,
        strengths,
        now,
        &body.getattr("strength")?,
        edit,
    )?;
    let jobs = PyList::empty(factory.py());
    let prompt = body.getattr("prompt")?;
    for variant in variants {
        let fields = variant.cast_into::<PyDict>()?;
        fields.update(common.as_mapping())?;
        fields.set_item("prompt", &prompt)?;
        jobs.append(factory.call((), Some(&fields))?)?;
    }
    Ok(jobs)
}

#[pyfunction]
pub(super) fn photo_history<'py>(
    job: &Value<'py>,
    text_kinds: &Value<'py>,
    restarting: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if text_kinds.contains(job.getattr("kind")?)? {
        return Ok(None);
    }
    let finished = job.getattr("finished_at")?;
    let detail = job.getattr("detail")?;
    let notify = !finished.is_none() && !detail.eq(restarting)?;
    let args = (
        job.getattr("state")?,
        detail,
        job.getattr("seed")?,
        job.getattr("media_id")?,
        finished,
        job.getattr("id")?,
    );
    Ok(Some(("UPDATE images SET state = ?, detail = ?, seed = ?, media_id = ?, finished = ? WHERE id = ? AND finished IS NULL",
        args,notify).into_bound_py_any(job.py())?))
}

#[pyfunction]
pub(super) fn photo_variants<'py>(
    uid: i64,
    source: &Value<'py>,
    image_id: &Value<'py>,
    count: usize,
) -> PyResult<Value<'py>> {
    ("SELECT * FROM images WHERE user_id = ? AND source_media_id = ? AND id != ? \
      AND state = 'done' AND media_id IS NOT NULL AND deleted IS NULL ORDER BY created DESC, id DESC LIMIT ?",
     (uid,source,image_id,count)).into_bound_py_any(source.py())
}

#[pyfunction]
pub(super) fn photo_need_input(job: &Value<'_>) -> PyResult<bool> {
    Ok(job.getattr("resumed")?.is_truthy()?
        && (job.getattr("source_media_id")?.is_truthy()?
            || job.getattr("mask_media_id")?.is_truthy()?)
        && job.getattr("image")?.is_none())
}

#[pyfunction]
pub(super) fn photo_cancelled_media<'py>(job: &Value<'py>) -> PyResult<Value<'py>> {
    job.setattr("description", job.py().None())?;
    let mid = job.getattr("media_id")?;
    job.setattr("media_id", job.py().None())?;
    Ok(mid)
}

#[pyfunction]
pub(super) fn photo_done_cancelled(
    job: &Value<'_>,
    cleanup: Option<&str>,
    words: &Value<'_>,
) -> PyResult<()> {
    let ready = words.get_item(job.getattr("kind")?)?.get_item(0)?;
    let detail = cleanup
        .filter(|s| !s.is_empty())
        .unwrap_or("отменено")
        .replace(ready.extract::<&str>()?, "отменено");
    job.setattr("state", "cancelled")?;
    job.setattr("detail", detail)
}

#[pyfunction]
pub(super) fn photo_release_plan<'py>(
    job: &Value<'py>,
    cancelled: bool,
    words: &Value<'py>,
    text_kinds: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = job.py();
    let prefix = if cancelled {
        PyString::new(py, "отменено").into_any()
    } else {
        words.get_item(job.getattr("kind")?)?.get_item(0)?
    };
    if !job.getattr("conn")?.getattr("kind")?.eq("srvllm")? {
        return (prefix, py.None(), false).into_bound_py_any(py);
    }
    let slot = job
        .getattr("options")?
        .call_method1("get", ("release_id",))?;
    (prefix, slot, text_kinds.contains(job.getattr("kind")?)?).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn gallery_chain_query<'py>(
    kind: &str,
    ident: Value<'py>,
    uid: i64,
) -> PyResult<(&'static str, (Value<'py>, i64))> {
    let query = match kind {
        "image" => "SELECT 1 FROM images WHERE id = ? AND user_id = ? AND deleted IS NULL",
        "video" => "SELECT 1 FROM videos WHERE id = ? AND user_id = ? AND deleted IS NULL",
        "media" => "SELECT 1 FROM media WHERE id = ? AND user_id = ?",
        _ => return Err(PyKeyError::new_err(kind.to_owned())),
    };
    Ok((query, (ident, uid)))
}

#[pyfunction]
pub(super) fn gallery_purge_ids<'py>(row: &Value<'py>, image: bool) -> PyResult<Bound<'py, PySet>> {
    let ids = PySet::empty(row.py())?;
    for key in ["media_id", "source_media_id", "mask_media_id"]
        .into_iter()
        .take(if image { 3 } else { 2 })
    {
        let id = row.get_item(key)?;
        if !id.is_none() {
            ids.add(id)?;
        }
    }
    Ok(ids)
}

#[pyfunction]
pub(super) fn video_submission<'py>(
    body: &Value<'py>,
    model: &Value<'py>,
    randbelow: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = body.py();
    let mut seed = body.getattr("seed")?;
    let chosen = seed.is_none();
    if chosen {
        seed = randbelow.call1((1u64 << 32,))?;
    }
    let prompt = PyString::new(py, trim(body.getattr("prompt")?.extract()?)).into_any();
    let form = video_form(
        model,
        &body.getattr("seconds")?,
        &body.getattr("quality")?,
        body.getattr("smooth")?.is_truthy()?,
        &seed,
        &prompt,
    )?;
    (chosen, seed, prompt, form).into_bound_py_any(py)
}

#[pyfunction]
fn video_pick<'py>(
    data: &List<'py>,
    form: &Dict<'py>,
    since: f64,
    skew: f64,
    claimed: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    match_gateway(data, form, since - skew, |id| {
        Ok(claimed.call1((id,))?.is_none())
    })
}

#[pyfunction]
fn video_pick_owned<'py>(
    data: &List<'py>,
    form: &Dict<'py>,
    since: f64,
) -> PyResult<Option<Dict<'py>>> {
    let app = data.py().import("videos")?;
    let db = app.getattr("state")?.getattr("DB")?;
    let skew = app.getattr("ADOPT_SKEW_SEC")?.extract::<f64>()?;
    match_gateway(data, form, since - skew, |id| {
        Ok(crate::gallery_updates::video_has_reservation(&db, id)?.is_none())
    })
}

fn match_gateway<'py>(
    data: &List<'py>,
    form: &Dict<'py>,
    cutoff: f64,
    available: impl Fn(&Value<'py>) -> PyResult<bool>,
) -> PyResult<Option<Dict<'py>>> {
    let mut found = None;
    for video in video_candidates(data, form, cutoff)? {
        if available(&video.as_any().get_item("id")?)? {
            if found.is_some() {
                return Ok(None);
            }
            found = Some(video);
        }
    }
    Ok(found)
}

#[pyfunction]
pub(super) fn video_repeat_limit(remote: &Value<'_>, maximum: u64) -> PyResult<u64> {
    if !remote.is_none() && !remote.get_item("source_media_id")?.is_truthy()? {
        Ok(maximum.div_ceil(3) * 4 + 4096)
    } else {
        Ok(1024)
    }
}

#[pyfunction]
pub(super) fn video_bind<'py>(
    video_id: &Value<'py>,
    gateway_id: &Value<'py>,
    answer: &Dict<'py>,
    active: &Value<'py>,
    clause: &str,
) -> PyResult<(String, Value<'py>)> {
    let py = answer.py();
    let values = video_initial(answer, active, &py.None().into_bound(py))?;
    let args = (
        gateway_id,
        values.get_item(0)?,
        values.get_item(1)?,
        values.get_item(2)?,
        values.get_item(3)?,
        values.get_item(4)?,
        video_id,
    );
    Ok((
        format!(
            "UPDATE videos SET gateway_id = ?, state = ?, progress = ?, detail = ?, \
        prompt_source = COALESCE(?, prompt_source), seed = COALESCE(?, seed) \
        WHERE id = ? AND gateway_id IS NULL AND {clause}"
        ),
        args.into_bound_py_any(py)?,
    ))
}

#[pyfunction]
pub(super) fn video_progress<'py>(
    row: &Value<'py>,
    body: &Dict<'py>,
    active: &Value<'py>,
    clause: &str,
) -> PyResult<(String, Value<'py>)> {
    Ok((
        format!(
            "UPDATE videos SET state = ?, progress = ?, detail = ?, prompt = ?, prompt_source = ?, seed = ? \
        WHERE id = ? AND {clause}"
        ),
        video_update(row, body, active)?,
    ))
}

#[pyfunction]
pub(super) fn video_checkpoint<'py>(
    row: &Value<'py>,
    combined: &Value<'py>,
    assembled: i64,
    next_seconds: i64,
    seed: u64,
    sending: &Value<'py>,
    clause: &str,
) -> PyResult<(String, Value<'py>)> {
    let args = (
        combined,
        assembled,
        next_seconds,
        seed,
        sending,
        row.get_item("id")?,
        row.get_item("gateway_id")?,
    );
    Ok((
        format!(
            "UPDATE videos SET media_id=?, assembled_seconds=?, seconds=?, gateway_id=NULL, seed=?, \
        state='queued', progress=0, detail=? WHERE id=? AND gateway_id=? AND {clause} AND deleted IS NULL"
        ),
        args.into_bound_py_any(row.py())?,
    ))
}

#[pyfunction]
pub(super) fn video_watch(boot: f64, now: f64, stale: f64, clause: &str) -> (String, (f64, f64)) {
    (
        format!(
            "SELECT * FROM videos WHERE {clause} AND (gateway_id IS NOT NULL OR created < ? OR created < ?) ORDER BY created"
        ),
        (boot, now - stale),
    )
}

#[pyfunction]
pub(super) fn video_request_state(status: u16, success: bool) -> &'static str {
    match status {
        404 => "forgotten",
        401 | 403 => "refused",
        _ if success => "accept",
        _ => "retry",
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(photo_input_error, m)?)?;
    m.add_function(wrap_pyfunction!(photo_batch, m)?)?;
    m.add_function(wrap_pyfunction!(photo_history, m)?)?;
    m.add_function(wrap_pyfunction!(photo_variants, m)?)?;
    m.add_function(wrap_pyfunction!(photo_need_input, m)?)?;
    m.add_function(wrap_pyfunction!(photo_cancelled_media, m)?)?;
    m.add_function(wrap_pyfunction!(photo_done_cancelled, m)?)?;
    m.add_function(wrap_pyfunction!(photo_release_plan, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_chain_query, m)?)?;
    m.add_function(wrap_pyfunction!(gallery_purge_ids, m)?)?;
    m.add_function(wrap_pyfunction!(video_submission, m)?)?;
    m.add_function(wrap_pyfunction!(video_pick, m)?)?;
    m.add_function(wrap_pyfunction!(video_pick_owned, m)?)?;
    m.add_function(wrap_pyfunction!(video_repeat_limit, m)?)?;
    m.add_function(wrap_pyfunction!(video_bind, m)?)?;
    m.add_function(wrap_pyfunction!(video_progress, m)?)?;
    m.add_function(wrap_pyfunction!(video_checkpoint, m)?)?;
    m.add_function(wrap_pyfunction!(video_watch, m)?)?;
    m.add_function(wrap_pyfunction!(video_request_state, m)?)?;
    Ok(())
}
