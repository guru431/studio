//! Очередь озвучки, обработка ответов распознавания, вложения и правки образцов.
use crate::export::transcript_stamp;
use crate::speech::speech_turns;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PySet, PyTuple};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Tuple<'py> = Bound<'py, PyTuple>;
type Changes<'py> = (List<'py>, Option<Tuple<'py>>, Bound<'py, PySet>);

#[pyfunction]
fn speech_batch<'py>(
    source: &Value<'py>,
    order: &Value<'py>,
    render: &Value<'py>,
) -> PyResult<List<'py>> {
    render_batch(source, |owner| order.call1((owner,)), render)
}

pub(super) fn render_batch<'py>(
    source: &Value<'py>,
    order: impl FnOnce(Value<'py>) -> PyResult<Value<'py>>,
    render: &Value<'py>,
) -> PyResult<List<'py>> {
    let py = source.py();
    let mut rows = Vec::new();
    let mut owner = None;
    for row in source.try_iter()? {
        let row = row?;
        if owner.is_none() && row.get_item("state")?.eq("queued")? {
            owner = Some(row.get_item("user_id")?);
        }
        rows.push(row);
    }
    let positions = PyDict::new(py);
    if let Some(owner) = owner {
        for (i, key) in order(owner)?.try_iter()?.enumerate() {
            positions.set_item(key?.get_item(0)?, i + 1)?;
        }
    }
    let out = PyList::empty(py);
    for row in rows {
        let pos = positions.get_item(row.get_item("id")?)?;
        out.append(render.call1((row, pos))?)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn speech_notice(
    failed: &Bound<'_, PySet>,
    chat: &Value<'_>,
    state: &str,
    pending: bool,
) -> PyResult<Option<bool>> {
    if state == "error" {
        failed.add(chat)?;
    }
    if pending {
        return Ok(None);
    }
    let error = failed.discard(chat)?;
    Ok((state != "cancelled").then_some(error))
}

fn dump_text<'py>(v: &Dict<'py>) -> PyResult<Value<'py>> {
    crate::turn::json(v)
}

#[pyfunction]
pub(super) fn speech_previous<'py>(
    row: &Value<'py>,
    kept: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if !row.get_item("media_id")?.is_truthy()? {
        return Ok(None);
    }
    let fields = PyDict::new(row.py());
    for name in kept.try_iter()? {
        let name = name?;
        fields.set_item(&name, row.get_item(&name)?)?;
    }
    dump_text(&fields).map(Some)
}

#[pyfunction]
pub(super) fn speech_chat_cursor<'py>(
    uid: &Value<'py>,
    before: &Value<'py>,
    ident: &Value<'py>,
    limit: &Value<'py>,
) -> PyResult<(&'static str, Tuple<'py>)> {
    let py = uid.py();
    if before.is_none() {
        return Ok(("", PyTuple::new(py, [uid, limit])?));
    }
    if ident.is_truthy()? {
        Ok((
            " AND (chat_created < ? OR (chat_created = ? AND chat_id < ?))",
            PyTuple::new(py, [uid, before, before, ident, limit])?,
        ))
    } else {
        Ok((
            " AND chat_created < ?",
            PyTuple::new(py, [uid, before, limit])?,
        ))
    }
}

#[pyfunction]
pub(super) fn speech_release_models<'py>(options: &Dict<'py>) -> PyResult<Vec<Value<'py>>> {
    let mut models = Vec::new();
    for (name, option) in options {
        if option.call_method1("get", ("format",))?.eq("description")? {
            models.push(name);
        }
    }
    Ok(models)
}

#[pyfunction]
pub(super) fn speech_clip_limit<'py>(
    status: u16,
    body: &Value<'py>,
    minimum: i64,
) -> PyResult<(bool, Option<Value<'py>>)> {
    if status != 200 {
        return Ok((status == 404, None));
    }
    let value = body.call_method1("get", ("max_seconds",))?;
    let valid = value.is_exact_instance_of::<PyInt>() && value.ge(minimum)?;
    Ok((true, valid.then_some(value)))
}

#[pyfunction]
fn speech_group<'py>(
    segments: &Value<'py>,
    segment: &Value<'py>,
) -> PyResult<(List<'py>, Vec<Dict<'py>>)> {
    let py = segments.py();
    let mut data = Vec::new();
    for s in segments.try_iter()? {
        let s = s?;
        data.push((
            s.getattr("start")?.extract()?,
            s.getattr("end")?.extract()?,
            s.getattr("speaker")?.extract()?,
            s.getattr("text")?.extract()?,
        ));
    }
    let (rows, raw) = speech_turns(py, data)?;
    let out = PyList::empty(py);
    for row in rows {
        out.append(segment.call1(row)?)?;
    }
    Ok((out, raw))
}

#[pyfunction]
fn transcript_detail(job: &Value<'_>, now: f64) -> PyResult<String> {
    let stage = job.getattr("stage")?.extract::<String>()?;
    if !matches!(stage.as_str(), "распознаю" | "жду карту") {
        return Ok(stage);
    }
    let part = job.getattr("part")?;
    let part = if part.is_truthy()? {
        format!(" · {part}")
    } else {
        String::new()
    };
    let seconds = (now - job.getattr("stage_at")?.extract::<f64>()?) as u64;
    Ok(format!(
        "{stage}{part} · {}:{:02}",
        seconds / 60,
        seconds % 60
    ))
}

#[pyfunction]
pub(super) fn transcript_stored<'py>(raw: &Value<'py>) -> PyResult<(Dict<'py>, bool)> {
    let py = raw.py();
    if !raw.is_truthy()? {
        return Ok((PyDict::new(py), true));
    }
    match crate::agent_json::json_decode(raw) {
        Ok(value) => {
            if let Ok(record) = value.cast_into::<PyDict>() {
                return Ok((record, true));
            }
        }
        Err(e) if !e.is_instance_of::<PyValueError>(py) => return Err(e),
        _ => (),
    }
    Ok((PyDict::new(py), false))
}

#[pyfunction]
pub(super) fn transcript_legacy_values<'py>(
    row: &Value<'py>,
    item: &Value<'py>,
) -> PyResult<Tuple<'py>> {
    let py = row.py();
    let result = dump_text(&obj!(py,"segments"=>item.get_item("segments")?))?;
    let source = crate::agent_json::default_json(&item.get_item("source")?)?;
    let model = row.get_item("model")?;
    let speakers = item.get_item("speakers")?;
    let error = row.get_item("error")?;
    let created = row.get_item("created")?;
    PyTuple::new(
        py,
        [
            row.get_item("id")?,
            row.get_item("user_id")?,
            if model.is_truthy()? {
                model
            } else {
                row.get_item("tool")?
            },
            item.get_item("name")?,
            item.get_item("playback")?,
            if speakers.is_truthy()? {
                speakers
            } else {
                py.None().into_bound(py)
            },
            item.get_item("state")?,
            if error.is_truthy()? {
                error
            } else {
                item.get_item("label")?
            },
            created.clone(),
            created,
            item.get_item("text")?,
            source,
            result,
        ],
    )
}

#[pyfunction]
pub(super) fn transcript_ready(row: &Value<'_>) -> PyResult<bool> {
    Ok(row.get_item("state")?.eq("done")?
        && (!row.get_item("result_media_id")?.is_none() || row.get_item("legacy")?.is_truthy()?))
}

#[pyfunction]
pub(super) fn transcript_stem(name: &str) -> &str {
    name.rsplit_once('.').map_or(name, |(s, _)| s)
}

#[pyfunction]
pub(super) fn transcript_attachment(
    row: &Value<'_>,
    body: &str,
    limit: usize,
) -> PyResult<Option<(String, String)>> {
    let name = row.get_item("name")?;
    let name = name.extract::<&str>()?;
    let duration = row.get_item("duration")?;
    let suffix = if duration.is_truthy()? {
        format!(" · {}", transcript_stamp(&duration)?)
    } else {
        String::new()
    };
    let text = format!("Расшифровка «{name}»{suffix}\n\n{body}");
    if text.chars().count() > limit {
        return Ok(None);
    }
    Ok(Some((format!("{}.txt", transcript_stem(name)), text)))
}

#[pyfunction]
pub(super) fn transcript_attachment_view<'py>(
    ident: &Value<'py>,
    name: &Value<'py>,
    mid: &Value<'py>,
    text: &Value<'py>,
    tokens: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = ident.py();
    let input = PyList::new(py, [obj!(py,"role"=>"user","content"=>text)])?;
    Ok(
        obj!(py,"id"=>ident,"kind"=>"document","name"=>name,"chars"=>text.len()?,"media_id"=>mid,"text"=>text,"tokens"=>tokens.call1((input,))?),
    )
}

#[pyfunction]
pub(super) fn voice_gateway<'py>(
    chosen: &Value<'py>,
    links: &Value<'py>,
) -> PyResult<(Value<'py>, Value<'py>)> {
    if chosen.is_none() || !chosen.get_item(0)?.getattr("kind")?.eq("srvllm")? {
        for link in links.call0()?.try_iter()? {
            let link = link?;
            let conn = link.getattr("connection")?;
            if conn.getattr("kind")?.eq("srvllm")? {
                let models = link.getattr("models")?;
                if models.is_truthy()? {
                    return Ok((conn.getattr("id")?, models.get_item(0)?));
                }
            }
        }
    }
    let py = chosen.py();
    Ok((py.None().into_bound(py), py.None().into_bound(py)))
}

#[pyfunction]
pub(super) fn voice_changes<'py>(
    plan: &List<'py>,
    old: &Dict<'py>,
    selected: usize,
    new_id: &Value<'py>,
) -> PyResult<Changes<'py>> {
    let py = plan.py();
    let changes = PyList::empty(py);
    let retired = PySet::new(py, old.keys().iter())?;
    for row in plan {
        let sid = row.get_item(0)?;
        if let Some(previous) = old.get_item(&sid)? {
            retired.discard(&sid)?;
            let mid = row.get_item(2)?;
            let archive = (!previous.get_item("media_id")?.eq(&mid)?).then_some(previous);
            changes.append((
                false,
                archive,
                (row.get_item(1)?, mid, row.get_item(3)?, sid),
            ))?;
        } else if new_id.is_none() || !new_id.eq(&sid)? {
            changes.append((true, py.None(), row))?;
        }
    }
    let active = if new_id.is_none() || selected != 0 {
        let row = plan.get_item(selected)?;
        Some(PyTuple::new(
            py,
            [row.get_item(1)?, row.get_item(2)?, row.get_item(3)?],
        )?)
    } else {
        None
    };
    Ok((changes, active, retired))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(speech_batch, m)?)?;
    m.add_function(wrap_pyfunction!(speech_notice, m)?)?;
    m.add_function(wrap_pyfunction!(speech_previous, m)?)?;
    m.add_function(wrap_pyfunction!(speech_chat_cursor, m)?)?;
    m.add_function(wrap_pyfunction!(speech_release_models, m)?)?;
    m.add_function(wrap_pyfunction!(speech_clip_limit, m)?)?;
    m.add_function(wrap_pyfunction!(speech_group, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_detail, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_stored, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_legacy_values, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_ready, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_stem, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_attachment, m)?)?;
    m.add_function(wrap_pyfunction!(transcript_attachment_view, m)?)?;
    m.add_function(wrap_pyfunction!(voice_gateway, m)?)?;
    m.add_function(wrap_pyfunction!(voice_changes, m)?)?;
    Ok(())
}
