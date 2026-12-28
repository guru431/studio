//! Представление голосов и очереди синтеза, обработка реплик озвучки.
use crate::activity::speech_view;
use crate::gallery::fields;
use crate::phrases::speech_parts;
use crate::schema::at;
use crate::subtitles::voiced_pcm;
use crate::text::{space, trim};
use pyo3::exceptions::{PyValueError, PyZeroDivisionError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Choice<'py> = (Value<'py>, Value<'py>);

#[pyfunction(signature=(row,with_text=false))]
pub fn voice_card<'py>(row: &Value<'py>, with_text: bool) -> PyResult<Dict<'py>> {
    let out = fields(row, &["id", "name", "duration", "created", "sample_count"])?;
    if with_text {
        out.set_item("text", row.get_item("ref_text")?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn voice_catalog<'py>(rows: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = rows.py();
    let nfc = py.import("unicodedata")?.getattr("normalize")?;
    let mut list = Vec::new();
    for row in rows.try_iter()? {
        let row = row?;
        let key = nfc
            .call1(("NFC", row.get_item("name")?))?
            .call_method0("casefold")?
            .extract::<&str>()?
            .replace('ё', "е");
        list.push((key, voice_card(&row, false)?));
    }
    list.sort_by(|a, b| a.0.cmp(&b.0));
    let items = PyList::new(py, list.into_iter().map(|(_, card)| card))?;
    Ok(obj!(py,"items"=>items))
}

#[pyfunction]
pub fn voice_details<'py>(
    row: &Value<'py>,
    samples: &Value<'py>,
    revision: &str,
) -> PyResult<Dict<'py>> {
    let card = voice_card(row, true)?;
    let records = PyList::empty(row.py());
    let active = row.get_item("media_id")?;
    for sample in samples.try_iter()? {
        let sample = sample?;
        let item = fields(&sample, &["id", "media_id", "duration", "created"])?;
        item.set_item("text", sample.get_item("ref_text")?)?;
        item.set_item("active", sample.get_item("media_id")?.eq(&active)?)?;
        records.append(item)?;
    }
    card.set_item("revision", revision)?;
    card.set_item("samples", records)?;
    Ok(card)
}

#[pyfunction]
pub fn voice_first<'py>(rows: &Value<'py>) -> PyResult<Choice<'py>> {
    let mut best = None;
    let mut best_key = None;
    for row in rows.try_iter()? {
        let row = row?;
        let id = row.get_item("id")?;
        let name = row.get_item("name")?;
        let key = (
            name.call_method0("casefold")?.extract::<String>()?,
            id.extract::<String>()?,
        );
        if best_key.as_ref().is_none_or(|current| &key < current) {
            best = Some((id, name));
            best_key = Some(key);
        }
    }
    best.ok_or_else(|| PyValueError::new_err("min() iterable argument is empty"))
}

#[pyfunction]
pub fn voice_default<'py>(
    presets: &Dict<'py>,
    last: &Value<'py>,
    no_default: bool,
    fallback: &Value<'py>,
) -> PyResult<Option<Choice<'py>>> {
    let latest = if last.is_none() {
        None
    } else {
        Some(last.get_item("voice")?)
    };
    if !presets.is_empty() {
        let voice = match latest {
            Some(voice) if presets.contains(&voice)? => voice,
            _ => presets.keys().get_item(0)?,
        };
        return Ok(Some((voice.clone(), presets.as_any().get_item(voice)?)));
    }
    if let Some(voice) = latest {
        return Ok(Some((voice.clone(), voice)));
    }
    Ok((!no_default).then(|| (fallback.clone(), fallback.clone())))
}

#[pyfunction]
pub fn speech_service_voice<'py>(presets: &Dict<'py>, voice: &Value<'py>) -> PyResult<Value<'py>> {
    if !presets.is_empty() {
        return presets
            .get_item(voice)?
            .ok_or_else(|| PyValueError::new_err("Выберите голос"));
    }
    if !voice.is_truthy()? {
        return Err(PyValueError::new_err("назовите голос сервиса"));
    }
    Ok(voice.clone())
}

#[pyfunction]
pub fn speech_card<'py>(
    row: &Value<'py>,
    job: &Value<'py>,
    position: &Value<'py>,
    queued: &str,
    waiting: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let state = row.get_item("state")?;
    let (detail, ready) = if !job.is_none() && state.eq("working")? {
        (job.getattr("stage")?, job.getattr("ready")?.extract()?)
    } else if state.eq("queued")? {
        let detail = if position.is_truthy()? {
            PyString::new(row.py(), &format!("{queued} · {position}")).into_any()
        } else {
            waiting.call1((row,))?
        };
        (detail, 0)
    } else {
        (row.get_item("detail")?, 0)
    };
    speech_view(row, &detail, ready)
}

#[pyfunction]
pub fn speech_outcome<'py>(
    row: &Value<'py>,
    state_: &str,
    detail: &str,
    now: f64,
    extra: &Dict<'py>,
    kept_note: &str,
) -> PyResult<(Dict<'py>, Option<Value<'py>>)> {
    let py = row.py();
    let mut cols = obj!(py,"state"=>state_,"detail"=>detail,"finished"=>now);
    cols.update(extra.as_mapping())?;
    if row.is_none() {
        return Ok((cols, None));
    }
    let previous = row.get_item("previous")?;
    if previous.is_none() {
        return Ok((cols, None));
    }
    let media = row.get_item("previous_media_id")?;
    let dropped = if state_ == "done" {
        Some(media)
    } else {
        cols = crate::agent_json::json_decode(&previous)?.cast_into::<PyDict>()?;
        cols.set_item("media_id", media)?;
        if !cols.contains("mcp_source")? {
            cols.set_item("mcp_source", py.None())?;
        }
        if state_ == "error" {
            cols.set_item("state", "error")?;
            cols.set_item("detail", format!("{detail} — {kept_note}"))?;
            cols.set_item("finished", now)?;
        }
        None
    };
    cols.set_item("previous", py.None())?;
    cols.set_item("previous_media_id", py.None())?;
    Ok((cols, dropped))
}

#[pyfunction]
pub fn speech_capacity(tool: &Value<'_>, maximum: usize) -> usize {
    at(tool, &["schema", "properties", "text", "maxLength"])
        .filter(|n| n.is_exact_instance_of::<PyInt>())
        .and_then(|n| n.extract::<usize>().ok())
        .filter(|n| *n > 0)
        .unwrap_or(maximum)
        .min(maximum)
}

#[pyfunction]
pub fn speech_options<'py>(
    source: &Value<'py>,
    language: &Value<'py>,
    voice: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let out = source.get_item("arguments")?.cast::<PyDict>()?.copy()?;
    if !language.is_none() {
        out.set_item("language", language)?;
    }
    if source.call_method1("get", ("voice_id",))?.is_truthy()? {
        if out.contains("voice")? {
            out.del_item("voice")?;
        }
    } else if voice.is_truthy()? {
        out.set_item("voice", voice)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn speech_input(raw: &Value<'_>, limit: usize) -> PyResult<Option<String>> {
    let normalized = raw
        .py()
        .import("unicodedata")?
        .call_method1("normalize", ("NFC", raw))?;
    let text = trim(normalized.extract()?);
    Ok((!text.is_empty() && text.chars().count() <= limit).then(|| text.to_owned()))
}

#[pyfunction]
pub fn speech_queue<'py>(
    text: &str,
    limit: usize,
    remote: bool,
    chat: &Value<'py>,
    now: f64,
    step: f64,
    new_id: &Value<'py>,
) -> PyResult<Option<List<'py>>> {
    let count = text.chars().count();
    if remote && count > limit.saturating_mul(256) {
        return Ok(None);
    }
    let pieces = if count > limit {
        speech_parts(text, limit)?
    } else {
        vec![text.to_owned()]
    };
    if pieces.len() > 256 {
        return Ok(None);
    }
    let py = chat.py();
    let (mut chat_id, created) = if chat.is_truthy()? {
        (chat.get_item("chat_id")?, chat.get_item("chat_created")?)
    } else {
        (
            py.None().into_bound(py),
            pyo3::types::PyFloat::new(py, now).into_any(),
        )
    };
    let plan = PyList::empty(py);
    for (n, piece) in pieces.into_iter().enumerate() {
        let sid = new_id.call0()?;
        if !chat_id.is_truthy()? {
            chat_id = sid.clone();
        }
        plan.append((sid, piece, now + n as f64 * step, &chat_id, &created))?;
    }
    Ok(Some(plan))
}

#[pyfunction]
pub fn speech_filename(text: &str, limit: usize) -> String {
    let mut head = String::new();
    let mut remaining = limit;
    for (i, piece) in text.split(space).filter(|s| !s.is_empty()).enumerate() {
        if remaining == 0 {
            break;
        }
        if i != 0 {
            head.push(' ');
            remaining -= 1;
        }
        for c in piece
            .chars()
            .filter(|c| *c >= '\x20' && !"\\/:*?\"<>|".contains(*c))
            .take(remaining)
        {
            head.push(c);
            remaining -= 1;
        }
    }
    let head = head.trim_matches([' ', '.']);
    format!("{}.mp3", if head.is_empty() { "speech" } else { head })
}

#[pyfunction]
pub fn speech_ready<'py>(rows: &Value<'py>) -> PyResult<List<'py>> {
    let ready = PyList::empty(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        if row.get_item("state")?.eq("done")? {
            let id = row.get_item("media_id")?;
            if id.is_truthy()? {
                ready.append(id)?;
            }
        }
    }
    Ok(ready)
}

#[pyfunction]
pub fn asr_tool_seconds<'py>(tool: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    if let Some(sec) = at(tool, &["_meta", "studio/limits", "max_seconds"]) {
        if sec.is_exact_instance_of::<PyInt>() && sec.gt(0)? {
            return Ok(Some(sec));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn asr_language<'py>(
    value: &Value<'py>,
    languages: &Value<'py>,
) -> PyResult<Option<Value<'py>>> {
    if value.is_none() || value.eq("")? || value.eq("auto")? {
        return Ok(None);
    }
    if !languages.contains(value)? {
        return Err(PyValueError::new_err((value.clone().unbind(),)));
    }
    Ok(Some(value.clone()))
}

#[pyfunction]
pub fn dub_batches<'py>(cues: &Value<'py>) -> PyResult<List<'py>> {
    let py = cues.py();
    let groups = PyList::empty(py);
    let mut current = PyList::empty(py);
    for cue in cues.try_iter()? {
        if current.len() == 6 {
            groups.append(current)?;
            current = PyList::empty(py);
        }
        current.append(cue?.get_item(2)?)?;
    }
    if !current.is_empty() {
        groups.append(current)?;
    }
    Ok(groups)
}

#[pyfunction]
pub fn dub_compact(text: &str, compact: &str) -> String {
    let compact = trim(compact);
    if !compact.is_empty() && compact.chars().count() < text.chars().count() {
        compact
            .split(space)
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join(" ")
            .replace("-->", "→")
    } else {
        text.to_owned()
    }
}

#[pyfunction]
pub fn dub_audible(
    width: u32,
    channels: u32,
    rate: u32,
    frames: u64,
    seconds: f64,
    read: &Value<'_>,
) -> PyResult<bool> {
    count_voiced(width, channels, rate, frames, seconds, |count| {
        let chunk = read.call1((count,))?;
        let samples = chunk.extract::<&[u8]>()?;
        if samples.is_empty() {
            return Ok(None);
        }
        voiced_pcm(samples).map(Some)
    })
}

pub(super) fn count_voiced(
    width: u32,
    channels: u32,
    rate: u32,
    frames: u64,
    seconds: f64,
    mut next: impl FnMut(u32) -> PyResult<Option<bool>>,
) -> PyResult<bool> {
    if width != 2 || channels != 1 {
        return Ok(false);
    }
    if rate == 0 {
        return Err(PyZeroDivisionError::new_err("division by zero"));
    }
    if !(0.75 * seconds..=seconds * 1.15).contains(&(frames as f64 / f64::from(rate))) {
        return Ok(false);
    }
    let (mut blocks, mut voiced) = (0u64, 0u64);
    while let Some(sound) = next(rate / 4)? {
        blocks += 1;
        voiced += u64::from(sound);
    }
    Ok(blocks > 0 && voiced as f64 >= blocks as f64 * 0.1)
}
