//! История расшифровок, правки говорящих и перенос старых результатов MCP.
use crate::generation::stream_json;
use crate::speech::speech_segments;
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList};
use std::collections::HashSet;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn transcript_edits<'py>(raw: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = raw.py();
    let data = if raw.is_truthy()? {
        stream_json(py, raw.extract()?)?
    } else {
        PyDict::new(py).into_any()
    };
    let result = PyDict::new(py);
    for key in ["texts", "names", "speakers"] {
        let values = data.call_method1("get", (key,))?;
        let mapping = if values.is_truthy()? {
            py.get_type::<PyDict>().call1((values,))?
        } else {
            PyDict::new(py).into_any()
        };
        result.set_item(key, mapping)?;
    }
    result.set_item(
        "speaker_count",
        data.call_method1("get", ("speaker_count",))?,
    )?;
    Ok(result)
}

#[pyfunction]
pub fn speaker_names<'py>(rows: &Value<'py>, limit: usize) -> PyResult<Vec<Value<'py>>> {
    let mut names = Vec::new();
    let mut unique = HashSet::new();
    if limit == 0 {
        return Ok(names);
    }
    for row in rows.try_iter()? {
        let edits = transcript_edits(&row?.get_item("edits")?)?;
        let saved = edits.as_any().get_item("names")?;
        for (_, name) in saved.cast::<PyDict>()? {
            if unique.insert(name.call_method0("casefold")?.extract::<String>()?) {
                names.push(name);
                if names.len() == limit {
                    return Ok(names);
                }
            }
        }
    }
    Ok(names)
}

#[pyfunction]
pub fn transcript_name(py: Python<'_>, raw: &str, limit: usize) -> PyResult<String> {
    let decoded = py.import("urllib.parse")?.call_method1("unquote", (raw,))?;
    let name = py
        .import("unicodedata")?
        .call_method1("normalize", ("NFC", decoded))?;
    let clean: String = trim(name.extract()?)
        .chars()
        .filter(|&c| c != '\0')
        .take(limit)
        .collect();
    Ok(if clean.is_empty() {
        "запись".to_owned()
    } else {
        clean
    })
}

#[pyfunction]
pub fn transcript_limits<'py>(
    step: &Value<'py>,
    options: &Dict<'py>,
    minimum: usize,
    language: &Value<'py>,
) -> PyResult<(Value<'py>, Dict<'py>)> {
    let mut seconds = step.clone();
    if let Some(value) = options.get_item("max_seconds")? {
        if value.is_exact_instance_of::<PyInt>() && value.ge(minimum)? && value.lt(step)? {
            seconds = value;
        }
    }
    let params = PyDict::new(step.py());
    if !language.is_none() {
        params.set_item("language", language)?;
    }
    Ok((seconds, params))
}

// Разрешённые файлы получает вызывающая сторона. Первый аудиофайл идёт в плеер,
// остальные остаются вложениями. Старые вызовы не хранят политику источника.
#[pyfunction]
pub fn legacy_transcript<'py>(
    row: &Value<'py>,
    saved: &Dict<'py>,
    valid: bool,
    files: &Bound<'py, PyList>,
    limit: usize,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let status = row.get_item("status")?;
    let (state, label) = if valid && status.eq("completed")? {
        ("done", "готово")
    } else if valid && status.eq("cancelled")? {
        ("cancelled", "отменено")
    } else {
        ("error", "ошибка")
    };
    let input = obj!(py, "segments"=>saved.get_item("turns")?,"text"=>saved.get_item("text")?);
    let segments = PyList::empty(py);
    let mut voices = HashSet::new();
    let mut text = String::new();
    for (start, end, speaker, line) in speech_segments(&input)? {
        if let Some(name) = speaker.as_ref().filter(|s| !s.is_empty()) {
            voices.insert(name.clone());
        }
        if !text.is_empty() {
            text.push(' ');
        }
        text.push_str(&line);
        segments.append(obj!(py,"start"=>start,"end"=>end,"speaker"=>speaker,"text"=>line))?;
    }
    let mut playback = None;
    let mut title = String::new();
    for file in files.iter() {
        if file
            .get_item("mime")?
            .extract::<&str>()?
            .starts_with("audio/")
        {
            playback = Some(file.get_item("id")?);
            title = file
                .get_item("download_name")?
                .extract::<Option<String>>()?
                .unwrap_or_default();
            break;
        }
    }
    if title.is_empty() {
        title = format!("Расшифровка · {}", row.get_item("server")?);
    }
    let mut attachments = Vec::new();
    for file in files.iter() {
        let id = file.get_item("id")?;
        if let Some(played) = &playback {
            if played.eq(&id)? {
                continue;
            }
        }
        attachments.push((row.get_item("id")?, row.get_item("user_id")?, id));
    }
    let source = obj!(py, "server_id"=>row.get_item("server_id")?,"tool"=>row.get_item("tool")?,"arguments"=>PyDict::new(py),"protected"=>true);
    Ok(
        obj!(py,"name"=>transcript_name(py,&title,limit)?,"state"=>state,"label"=>label,"segments"=>segments,
        "text"=>text,"speakers"=>voices.len(),"playback"=>playback,"attachments"=>attachments,"source"=>source),
    )
}
