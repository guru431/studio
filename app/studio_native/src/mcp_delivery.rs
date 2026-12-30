//! Ответы и задания MCP, разбиение источников и сохранение метаданных результата.
use crate::contracts::clean;
use crate::gallery::mcp_photo_metadata;
use crate::phrases::speech_parts;
use crate::schema::{at, is, items};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList, PyString};
use regex::Regex;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Handshake<'py> = (Value<'py>, Option<Value<'py>>, Dict<'py>);
pub(super) type Chunk = (usize, usize, String, usize);

#[pyfunction]
pub fn rpc_payload<'py>(
    seq: &Value<'py>,
    method: &str,
    params: &Value<'py>,
    notification: bool,
) -> PyResult<Dict<'py>> {
    let payload = obj!(seq.py(), "jsonrpc" => "2.0", "method" => method);
    if !params.is_none() {
        payload.set_item("params", params)?;
    }
    if !notification {
        payload.set_item("id", seq)?;
    }
    Ok(payload)
}

#[pyfunction]
pub fn rpc_initialized<'py>(
    result: &Dict<'py>,
    protocols: &Value<'py>,
) -> PyResult<Option<Handshake<'py>>> {
    let Some(version) = result.get_item("protocolVersion")? else {
        return Ok(None);
    };
    if !protocols.contains(&version)? {
        return Ok(None);
    }
    let instructions = result
        .get_item("instructions")?
        .filter(|v| v.is_instance_of::<PyString>());
    let instructions = match instructions {
        Some(text) if text.call_method0("strip")?.is_truthy()? => Some(text),
        _ => None,
    };
    let capabilities = result
        .get_item("capabilities")?
        .and_then(|v| v.cast_into::<PyDict>().ok())
        .unwrap_or_else(|| PyDict::new(result.py()));
    Ok(Some((version, instructions, capabilities)))
}

#[pyfunction]
pub fn mcp_contract_flags<'py>(features: &Value<'py>, tools: &List<'py>) -> PyResult<Dict<'py>> {
    let out = obj!(features.py(), "files" => !features.getattr("files")?.is_none(),
                   "user_files" => features.getattr("user_files")?.is_truthy()?, "status" => features.getattr("status")?);
    if features.getattr("jobs")?.is_truthy()?
        && tools.iter().any(|tool| is(&tool, &["name"], "job_list"))
    {
        out.set_item("jobs", true)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn mcp_output<'py>(
    result: &Dict<'py>,
    mimes: &Value<'py>,
    limits: (usize, usize, usize),
    only_images: &str,
    empty: &str,
    json_head: &Value<'py>,
) -> PyResult<(bool, Value<'py>, List<'py>)> {
    let py = result.py();
    let (maximum, image_max, count) = limits;
    let failed = result
        .get_item("isError")?
        .is_some_and(|v| v.is_truthy().unwrap_or(false));
    let lines = PyList::empty(py);
    let images = PyList::empty(py);
    if let Some(content) = result.get_item("content")? {
        for item in content.try_iter()? {
            let item = item?;
            if is(&item, &["type"], "text") {
                if let Some(text) = at(&item, &["text"]).filter(|v| v.is_instance_of::<PyString>())
                {
                    lines.append(text)?;
                }
            } else if !failed && images.len() < count && is(&item, &["type"], "image") {
                let Some(data) = at(&item, &["data"]).filter(|v| v.is_instance_of::<PyString>())
                else {
                    continue;
                };
                if let Some(mime) = at(&item, &["mimeType"]) {
                    if mimes.contains(&mime)? && data.len()? <= image_max {
                        images.append((data, mime))?;
                    }
                }
            }
        }
    }
    let mut text = PyString::new(py, "\n").call_method1("join", (lines,))?;
    let unknown = failed && text.call_method0("lower")?.contains("unknown tool")?;
    if let Some(value) = result
        .get_item("structuredContent")?
        .filter(|v| !v.is_none())
    {
        let room = maximum as isize - text.len()? as isize - 1;
        let head = json_head.call1((value, room))?;
        text = text.add(PyString::new(py, "\n").add(head)?)?;
    }
    if !text.is_truthy()? {
        text = PyString::new(
            py,
            if images.is_empty() {
                empty
            } else {
                only_images
            },
        )
        .into_any();
    }
    Ok((unknown, text, images))
}

#[pyfunction]
pub fn copied_results<'py>(
    steps: &List<'py>,
    sid: &Value<'py>,
    stamp: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let saved = PyDict::new(steps.py());
    for step in steps {
        if !step.call_method1("get", ("sid",))?.eq(sid)?
            || !step.call_method1("get", ("stamp",))?.eq(stamp)?
        {
            continue;
        }
        for file in items(at(&step, &["files"])) {
            if let Some(mid) =
                at(&file, &["local_media"]).filter(|v| v.is_truthy().unwrap_or(false))
            {
                let key = at(&file, &["aid"])
                    .filter(|v| v.is_truthy().unwrap_or(false))
                    .or_else(|| at(&file, &["path"]));
                saved.set_item(key, mid)?;
            }
        }
    }
    Ok(saved)
}

pub(super) fn mcp_chunk_size(offered: &Value<'_>, maximum: usize) -> PyResult<Option<usize>> {
    if !offered.is_exact_instance_of::<PyInt>() || offered.lt(64 << 10)? || maximum == 0 {
        return Ok(None);
    }
    Ok(Some(
        offered.extract::<usize>().unwrap_or(maximum).min(maximum),
    ))
}

pub(super) fn mcp_upload_part(total: usize, start: usize, chunk: usize) -> Chunk {
    let end = start.saturating_add(chunk).min(total);
    (
        start,
        end,
        format!("bytes {start}-{}/{total}", end - 1),
        (end - start).div_ceil(512 << 10),
    )
}

#[pyfunction]
pub fn mcp_upload_ranges(
    total: usize,
    offered: &Value<'_>,
    maximum: usize,
) -> PyResult<Option<Vec<Chunk>>> {
    Ok(mcp_chunk_size(offered, maximum)?.map(|chunk| {
        (0..total)
            .step_by(chunk)
            .map(|start| mcp_upload_part(total, start, chunk))
            .collect()
    }))
}

#[pyfunction]
pub fn mcp_run_arguments<'py>(
    tool: &Dict<'py>,
    arguments: &Dict<'py>,
    files: &Dict<'py>,
    replay: bool,
) -> PyResult<Dict<'py>> {
    let out = PyDict::new(tool.py());
    let properties = at(tool, &["schema", "properties"]).and_then(|v| v.cast_into::<PyDict>().ok());
    for (key, value) in arguments {
        if !files.contains(&key)?
            && (!replay
                || properties
                    .as_ref()
                    .is_some_and(|p| p.contains(&key).unwrap_or(false)))
        {
            out.set_item(key, value)?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn mcp_speech_parts(
    tool: &Dict<'_>,
    text: &str,
    maximum: usize,
    count: usize,
) -> PyResult<Option<Vec<String>>> {
    let limit = at(tool, &["schema", "properties", "text", "maxLength"])
        .filter(|cap| cap.is_exact_instance_of::<PyInt>())
        .and_then(|v| v.extract::<usize>().ok())
        .filter(|n| *n > 0)
        .unwrap_or(maximum)
        .min(maximum);
    let len = text.chars().count();
    if len <= limit {
        return Ok(Some(Vec::new()));
    }
    if len > limit.saturating_mul(count) {
        return Ok(None);
    }
    let parts = speech_parts(text, limit)?;
    Ok((!parts.is_empty() && parts.len() <= count).then_some(parts))
}

fn seed<'py>(data: &Value<'py>) -> Option<Value<'py>> {
    at(data, &["seed"]).filter(|v| {
        v.is_exact_instance_of::<PyInt>() && v.extract::<u64>().is_ok_and(|n| n < 1 << 53)
    })
}

#[pyfunction]
pub fn mcp_job_initial<'py>(
    section: &str,
    args: &Dict<'py>,
    source: &Value<'py>,
    mask: &Value<'py>,
    batch: &Value<'py>,
    video: bool,
    limit: usize,
) -> PyResult<(String, String, Dict<'py>)> {
    static SIZE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^[1-9][0-9]{0,4}x[1-9][0-9]{0,4}$").unwrap());
    let py = args.py();
    let initial = PyDict::new(py);
    let prompt = match args
        .get_item("prompt")?
        .filter(|v| v.is_truthy().unwrap_or(false))
    {
        Some(value) => Some(value),
        None if batch.is_truthy()? => {
            Some(PyString::new(py, "\n\n").call_method1("join", (batch.get_item("parts")?,))?)
        }
        None => args.get_item("text")?,
    };
    if section == "photo" {
        let meta = PyDict::new(py);
        if !source.is_none() {
            meta.set_item("source_media_id", source)?;
        }
        if !mask.is_none() {
            meta.set_item("mask_media_id", mask)?;
        }
        if let Some(size) = args
            .get_item("size")?
            .filter(|v| v.extract::<&str>().is_ok_and(|s| SIZE.is_match(s)))
        {
            meta.set_item("size", size)?;
        }
        if let Some(value) = seed(args) {
            if args.call_method1("get", ("n", 1))?.eq(1)? {
                meta.set_item("seed", value)?;
            }
        }
        if let Some(strength) = args.get_item("strength")? {
            if (strength.is_exact_instance_of::<PyFloat>()
                || strength.is_exact_instance_of::<PyInt>())
                && strength.ge(0)?
                && strength.le(1)?
            {
                meta.set_item("strength", strength)?;
            }
        }
        if !meta.is_empty() {
            initial.set_item("photo", meta)?;
        }
    }
    if batch.is_truthy()? {
        initial.set_item("speech_batch", batch)?;
    }
    if section == "video" && video {
        let params = PyDict::new(py);
        for (key, value) in args {
            if !key.eq("artifact_id")? && !key.eq("prompt")? {
                params.set_item(key, value)?;
            }
        }
        initial.set_item(
            "video",
            obj!(py,"source_media_id" => source,"arguments" => params),
        )?;
    }
    Ok((
        clean(prompt, 24000)?,
        clean(args.get_item("model")?, limit)?,
        initial,
    ))
}

fn has_mime(files: &List<'_>, prefix: &str) -> bool {
    files.iter().any(|item| {
        at(&item, &["mime"]).is_some_and(|v| {
            v.extract::<&str>()
                .is_ok_and(|mime| mime.starts_with(prefix))
        })
    })
}

#[pyfunction]
pub fn mcp_job_finish<'py>(
    section: &str,
    output: &Dict<'py>,
    previous: &Dict<'py>,
    data: &Value<'py>,
    saved: &List<'py>,
    progress: (bool, List<'py>, Value<'py>),
    required: Option<&str>,
) -> PyResult<(&'static str, &'static str)> {
    let (missing, retryable, now) = progress;
    let batch = previous
        .get_item("speech_batch")?
        .filter(|v| v.is_truthy().unwrap_or(false));
    if batch.is_some() {
        let files = previous
            .get_item("files")?
            .unwrap_or_else(|| PyList::empty(previous.py()).into_any());
        output.set_item("files", files.add(saved)?)?;
    } else {
        output.set_item("files", saved)?;
    }
    if !retryable.is_empty() {
        output.set_item("retry_artifacts", retryable)?;
    }
    if section == "photo" {
        let merged = output.copy()?;
        merged.update(previous.as_mapping())?;
        let meta = mcp_photo_metadata(&merged)?;
        if let Some(value) = seed(data).filter(|_| saved.len() == 1) {
            meta.set_item("seed", value)?;
        }
        output.set_item("photo", meta)?;
    } else if section == "video" {
        if let Some(meta) = previous.get_item("video")?.filter(|v| !v.is_none()) {
            meta.set_item("finished", now)?;
            if let Some(value) = seed(data) {
                meta.set_item("seed", value)?;
            }
            output.set_item("video", meta)?;
        }
    }
    let audio_missing = batch.is_some() && !has_mime(saved, "audio/");
    if let Some(batch) = batch.as_ref().filter(|_| !audio_missing && !missing) {
        let parts = batch.get_item("parts")?.cast_into::<PyList>()?;
        if parts.len() > 1 {
            let next = batch.cast::<PyDict>()?.copy()?;
            next.set_item("parts", parts.get_slice(1, parts.len()))?;
            output.set_item("speech_batch", next)?;
        }
    }
    let required_missing = required.is_some_and(|kind| !has_mime(saved, kind));
    let failed = audio_missing
        || required_missing
        || missing
            && (batch.is_some()
                || saved.is_empty() && !output.as_any().get_item("text")?.is_truthy()?);
    let error = if audio_missing {
        "MCP не вернул аудио для части озвучки"
    } else if missing && output.as_any().get_item("files")?.is_truthy()? {
        "Часть файлов MCP не удалось сохранить"
    } else if missing {
        "Файлы MCP не удалось сохранить"
    } else if required_missing {
        "MCP не вернул файл результата"
    } else {
        ""
    };
    Ok((if failed { "failed" } else { "completed" }, error))
}
