//! Извлечение ответов заданий и план загрузки файлов разделов MCP.
use crate::arguments::history_view;
use crate::binary::{base64_data, base64_text};
use crate::contracts::{clean, id, mcp_artifacts, mcp_file_item, mcp_first_text};
use crate::schema::{at, declared_models, is, items, valid_model_id};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Audio<'py> = (Bound<'py, PyBytes>, Value<'py>);

#[pyfunction]
pub(super) fn mcp_clean_text(value: &Value<'_>, limit: usize) -> PyResult<String> {
    clean(Some(value.clone()), limit)
}

#[pyfunction]
pub(super) fn mcp_user_files<'py>(declared: &List<'py>, body: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = declared.py();
    let found = PyDict::new(py);
    for item in items(Some(body.clone())) {
        if let Some(key) = at(&item, &["key"]).filter(|k| k.is_instance_of::<PyString>()) {
            found.set_item(key, item)?;
        }
    }
    let out = PyList::empty(py);
    for spec in declared {
        let reply = found
            .get_item(spec.get_item("key")?)?
            .unwrap_or_else(|| py.None().into_bound(py));
        out.append(mcp_file_item(spec.cast()?, &reply)?)?;
    }
    Ok(obj!(py, "items" => out))
}

#[pyfunction]
pub(super) fn mcp_section_models(
    tools: &List<'_>,
    limit: usize,
    maximum: usize,
) -> PyResult<Vec<String>> {
    let mut seen = HashSet::new();
    let mut models = Vec::new();
    for tool in tools {
        for model in declared_models(&tool, limit, maximum)? {
            if seen.insert(model.clone()) {
                models.push(model);
                if models.len() == maximum {
                    return Ok(models);
                }
            }
        }
    }
    Ok(models)
}

#[pyfunction]
pub(crate) fn mcp_model_settings<'py>(
    tools: &Dict<'py>,
    sections: &Dict<'py>,
    saved: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = tools.py();
    let result = PyDict::new(py);
    for (key, _) in tools {
        let available = sections.get_item(&key)?;
        let selected = saved.get_item(&key)?;
        if available.is_some() || selected.is_some() {
            let available = available.unwrap_or_else(|| PyList::empty(py).into_any());
            result.set_item(key, obj!(py, "available"=>available, "selected"=>selected))?;
        }
    }
    Ok(result)
}

#[pyfunction]
pub(crate) fn mcp_selected_models(
    models: &List<'_>,
    section: &str,
    limit: usize,
) -> PyResult<Option<Vec<String>>> {
    let mut seen = HashSet::new();
    let mut chosen = Vec::new();
    for model in models {
        if !valid_model_id(&model, limit)? {
            return Ok(None);
        }
        let model = model.extract::<String>()?;
        if section != "chat" && matches!(model.as_str(), "auto" | "default") {
            return Ok(None);
        }
        if seen.insert(model.clone()) {
            chosen.push(model);
        }
    }
    Ok(Some(chosen))
}

#[pyfunction]
pub(super) fn mcp_tool_error(
    name: &str,
    result: &Dict<'_>,
) -> PyResult<Option<(String, &'static str, u16)>> {
    if !result
        .get_item("isError")?
        .is_some_and(|v| v.is_truthy().unwrap_or(false))
    {
        return Ok(None);
    }
    let mut message = clean(at(result, &["structuredContent", "error", "message"]), 600)?;
    if name == "llm_ask"
        && is(
            result,
            &["structuredContent", "error", "code"],
            "queue_full",
        )
    {
        if message.is_empty() {
            message = "Очередь модели MCP занята".into();
        }
        return Ok(Some((message, "queue_full", 429)));
    }
    if message.is_empty() {
        message = mcp_first_text(result, 600)?;
    }
    if message.is_empty() {
        message = "Инструмент MCP вернул ошибку".into();
    }
    Ok(Some((message, "mcp", 409)))
}

#[pyfunction]
pub(super) fn mcp_job_id(result: &Dict<'_>) -> Option<String> {
    id(&at(result, &["structuredContent"])?, "id", "job_")
}

#[pyfunction]
pub(crate) fn mcp_job_status<'py>(job: &Value<'py>, active: &Value<'py>) -> PyResult<Dict<'py>> {
    let status = at(job, &["status"]).filter(|v| v.is_instance_of::<PyString>());
    let running = status
        .as_ref()
        .map(|s| active.contains(s))
        .transpose()?
        .unwrap_or(false);
    let status = status.map(|value| clean(Some(value), 80)).transpose()?;
    let error = clean(at(job, &["error", "message"]), 600)?;
    Ok(obj!(job.py(), "status"=>status, "active"=>running, "error"=>error))
}

#[pyfunction]
pub(super) fn mcp_job_result<'py>(reply: &Dict<'py>) -> PyResult<Option<Dict<'py>>> {
    let Some(result) =
        at(reply, &["structuredContent", "result"]).filter(|v| v.is_instance_of::<PyDict>())
    else {
        return Ok(None);
    };
    Ok(Some(obj!(reply.py(), "structuredContent"=>result)))
}

#[pyfunction]
pub(crate) fn mcp_inline_audio<'py>(result: &Dict<'py>) -> PyResult<Option<Audio<'py>>> {
    for block in items(at(result, &["content"])) {
        if !is(&block, &["type"], "audio") {
            continue;
        }
        let Some(mime) = at(&block, &["mimeType"]) else {
            continue;
        };
        if !mime.eq("audio/wav")? && !mime.eq("audio/mpeg")? {
            continue;
        }
        let Some(encoded) = at(&block, &["data"]).filter(|v| v.is_instance_of::<PyString>()) else {
            continue;
        };
        match base64_data(&encoded) {
            Ok(data) if !data.as_bytes().is_empty() => return Ok(Some((data, mime))),
            Ok(_) => (),
            Err(err) if err.is_instance_of::<PyValueError>(result.py()) => break,
            Err(err) => return Err(err),
        }
    }
    Ok(None)
}

#[pyfunction]
pub(crate) fn mcp_upload_payload<'py>(
    data: &Value<'py>,
    mime: &Value<'py>,
    name: &Value<'py>,
) -> PyResult<(Dict<'py>, usize)> {
    let encoded = base64_text(data)?;
    let extra = encoded.len().div_ceil(512 << 10);
    let args = obj!(data.py(), "data_base64"=>encoded, "mime_type"=>mime);
    if name.is_truthy()? {
        args.set_item("name", name)?;
    }
    Ok((args, extra))
}

#[pyfunction]
pub(crate) fn mcp_clone_supported(
    section: &str,
    tool: &Dict<'_>,
    files: &Dict<'_>,
) -> PyResult<bool> {
    let Some(props) = at(tool, &["schema", "properties"]) else {
        return Ok(false);
    };
    let Some(engine) = at(&props, &["engine", "enum"]).filter(|v| v.is_instance_of::<PyList>())
    else {
        return Ok(false);
    };
    Ok(section == "speech"
        && files.is_empty()
        && tool
            .get_item("files")?
            .is_some_and(|f| f.contains("reference_artifact_id").unwrap_or(false))
        && props.contains("reference_text")?
        && engine.contains("clone")?)
}

#[pyfunction]
pub(super) fn mcp_history_files<'py>(
    data: &Value<'py>,
    files: &List<'py>,
    extensions: &Dict<'py>,
) -> PyResult<(List<'py>, bool)> {
    let mut sources = mcp_artifacts(data)?.into_iter();
    let plan = PyList::empty(data.py());
    let mut missing = false;
    for file in files {
        let mime = file.get_item("mime")?;
        let source_name = clean(at(&file, &["name"]), 120)?;
        let mut name = source_name
            .rsplit(['/', '\\'])
            .next()
            .unwrap_or_default()
            .to_owned();
        if name.is_empty() {
            let extension = extensions
                .get_item(&mime)?
                .map(|v| v.extract::<String>())
                .transpose()?;
            name = format!("result{}", extension.as_deref().unwrap_or(".bin"));
        }
        let aid = if file.contains("url")? {
            let Some((aid, _, _)) = sources.next() else {
                missing = true;
                continue;
            };
            Some(aid)
        } else {
            None
        };
        plan.append((file, mime, name, aid))?;
    }
    Ok((plan, missing))
}

#[pyfunction]
pub(crate) fn mcp_history_page<'py>(rows: &List<'py>, maximum: usize) -> PyResult<Dict<'py>> {
    let page = PyList::empty(rows.py());
    for row in rows.iter().take(maximum) {
        page.append(history_view(&row, false)?)?;
    }
    let next = if rows.len() > maximum {
        Some(
            rows.get_item(if maximum == 0 {
                rows.len() - 1
            } else {
                maximum - 1
            })?
            .get_item("id")?,
        )
    } else {
        None
    };
    Ok(obj!(rows.py(),"items"=>page,"next"=>next))
}

#[pyfunction]
pub(super) fn mcp_retry_ids<'py>(saved: &Value<'py>) -> PyResult<Option<List<'py>>> {
    let Some(pending) = at(saved, &["retry_artifacts"]).and_then(|v| v.cast_into::<PyList>().ok())
    else {
        return Ok(None);
    };
    let Some(files) = at(saved, &["files"]).and_then(|v| v.cast_into::<PyList>().ok()) else {
        return Ok(None);
    };
    if pending.is_empty()
        || pending.iter().any(|file| {
            ["id", "mime", "name"]
                .iter()
                .any(|key| !at(&file, &[key]).is_some_and(|v| v.is_instance_of::<PyString>()))
        })
    {
        return Ok(None);
    }
    let ids = PyList::empty(saved.py());
    for file in files {
        let Some(url) = at(&file, &["url"]).filter(|v| v.is_instance_of::<PyString>()) else {
            return Ok(None);
        };
        ids.append(url.call_method1("removeprefix", ("/api/media/",))?)?;
    }
    Ok(Some(ids))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_clean_text, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_user_files, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_section_models, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_model_settings, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_selected_models, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_tool_error, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_job_id, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_job_status, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_job_result, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_inline_audio, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_payload, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_clone_supported, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_history_files, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_history_page, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_retry_ids, m)?)?;
    Ok(())
}
