//! Приём контрактов MCP, ограничения загрузки и выбор получателя данных.
use crate::instructions::upload_hint;
use crate::sqlite::Obj;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyRecursionError, PyStopIteration, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet, PyTuple};
type Set<'py> = Bound<'py, PySet>;

// Имена и типы аргументов инструментов должны совпадать у каталога,
// проверки выбора, загрузки вложений и сохранения истории.
#[pyfunction]
fn mcp_section_definitions(py: Python<'_>) -> PyResult<Obj<'_>> {
    let videos = ["video_create", "generate_video"];
    let edits = ["image_edit", "edit_image"];
    let sources = edits.into_iter().chain(["upscale_image"]);
    let photos = sources.clone().chain([
        "image_generate",
        "image_describe",
        "generate_image",
        "describe_image",
    ]);
    let tools = obj!(py,
        "chat" => PySet::new(py, ["llm_ask"])?,
        "photo" => PySet::new(py, photos)?,
        "video" => PySet::new(py, videos.into_iter().chain(["video_estimate"]))?,
        "speech" => PySet::new(py, ["speech_synthesize", "synthesize_speech", "text_to_speech"])?,
        "transcribe" => PySet::new(py, ["audio_transcribe", "transcribe_audio"])?,
        "ocr" => PySet::new(py, ["document_read", "read_document", "ocr_image"])?,
        "translate" => PySet::new(py, ["text_translate", "translate_text"])?);
    let fields = PyDict::new(py);
    for section in ["photo", "video", "ocr"] {
        fields.set_item(section, obj!(py, "artifact_id" => "image"))?;
    }
    fields.set_item("speech", obj!(py, "reference_artifact_id" => "audio"))?;
    fields.set_item("transcribe", obj!(py, "artifact_id" => "audio"))?;
    (
        tools,
        fields,
        PySet::new(py, videos)?,
        PySet::new(py, edits)?,
        PySet::new(py, sources)?,
    )
        .into_bound_py_any(py)
}

#[pyfunction]
fn mcp_result_mimes<'py>(
    extensions: &Bound<'py, PyDict>,
    docx: &Obj<'py>,
) -> PyResult<(Set<'py>, Set<'py>)> {
    let py = docx.py();
    let inline = PySet::empty(py)?;
    for (mime, _) in extensions {
        let name = mime.extract::<&str>()?;
        if ["image/", "audio/", "video/"]
            .iter()
            .any(|prefix| name.starts_with(*prefix))
        {
            inline.add(mime)?;
        }
    }
    let tickets = PySet::new(py, inline.iter())?;
    for mime in [
        "text/plain",
        "text/markdown",
        "application/json",
        "application/octet-stream",
    ] {
        tickets.add(mime)?;
    }
    tickets.add(docx)?;
    Ok((inline, tickets))
}

#[pyfunction]
pub(super) fn mcp_observe_tools<'py>(
    session: &Obj<'py>,
    tools: &Obj<'py>,
    policy: &Obj<'py>,
    forget: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let py = session.py();
    if session.getattr("owner_id")?.is_none() {
        let sid = session.getattr("sid")?;
        if !policy
            .call_method1("rule", (&sid,))?
            .get_item(0)?
            .eq("inherit")?
        {
            session.call_method0("headers")?;
            let catalog = match policy.call_method1("inventory", (tools,)) {
                Ok(value) => value,
                Err(e)
                    if e.is_instance_of::<PyValueError>(py)
                        || e.is_instance_of::<PyRecursionError>(py) =>
                {
                    return Err(PyErr::from_value(refused.call1((
                        "MCP вернул неверный контракт инструментов",
                        "catalog_changed",
                    ))?));
                }
                Err(e) => return Err(e),
            };
            if policy
                .call_method1("observe", (&sid, catalog))?
                .is_truthy()?
            {
                forget.call1((sid,))?;
            }
        }
    }
    Ok(tools.clone())
}

#[pyfunction]
pub(super) fn mcp_offer_status<'py>(
    item: &Obj<'py>,
    tool: &Obj<'py>,
    rules: &Obj<'py>,
    web: &Obj<'py>,
    effective: &Obj<'py>,
    off: &Obj<'py>,
) -> PyResult<(Obj<'py>, Option<Obj<'py>>)> {
    let rule = if item.get_item("user_id")?.is_none() {
        rules.call_method1("get", (tool.get_item("name")?,))?
    } else {
        item.py().None().into_bound(item.py())
    };
    let hint = effective.call1((tool, rule))?;
    let blocked = hint.get_item("open_world")?.is_truthy()? && !web.is_truthy()?;
    Ok((hint, blocked.then(|| off.clone())))
}

#[pyfunction]
pub(super) fn mcp_shared_clause<'py>(
    uid: &Obj<'py>,
    shared: &Obj<'py>,
) -> PyResult<(String, Obj<'py>)> {
    if uid.is_none() {
        return Ok((String::new(), PyTuple::empty(uid.py()).into_any()));
    }
    let pair = shared.call1((uid, "mcp", "mcp_servers.id"))?;
    Ok((format!(" AND {}", pair.get_item(0)?), pair.get_item(1)?))
}

#[pyfunction]
pub(super) fn mcp_address_key<'py>(url: &Obj<'py>, ports: &Obj<'py>) -> PyResult<Obj<'py>> {
    let scheme = url.getattr("scheme")?;
    let mut port = url.getattr("port")?;
    if !port.is_truthy()? {
        port = ports.call_method1("get", (&scheme,))?;
    }
    (scheme, url.getattr("host")?, port, url.getattr("path")?).into_bound_py_any(url.py())
}

#[pyfunction]
pub(super) fn mcp_media_header<'py>(
    value: &Obj<'py>,
    maximum: usize,
    unquote: &Obj<'py>,
    validate: &Obj<'py>,
    invalid: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    if value.is_none() {
        return Ok(None);
    }
    if value.len()? <= maximum {
        match unquote.call1((value,)).and_then(|v| validate.call1((v,))) {
            Ok(v) => return Ok(Some(v)),
            Err(e) if e.matches(value.py(), invalid)? => {}
            Err(e) => return Err(e),
        }
    }
    Err(PyErr::from_value(refused.call1((
        "Неверные параметры инструмента MCP",
        "invalid",
        422,
    ))?))
}

#[pyfunction]
pub(super) fn mcp_read_restriction<'py>(
    uid: &Obj<'py>,
    origin: &Obj<'py>,
    url: &Obj<'py>,
    restriction: &Obj<'py>,
    external: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let rule = restriction.call1((uid, origin))?;
    Ok((rule.is_truthy()? && external.call1((url,))?.is_truthy()?).then_some(rule))
}

#[pyfunction]
pub(super) fn mcp_section_names<'py>(
    section: &Obj<'py>,
    tools: &Obj<'py>,
    refused: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    if !tools.contains(section)? {
        return Err(PyErr::from_value(refused.call1((
            "Такого раздела MCP нет",
            "not_found",
            404,
        ))?));
    }
    tools.get_item(section)
}

#[pyfunction]
pub(super) fn mcp_user_scope<'py>(session: &Obj<'py>, user: &Obj<'py>) -> PyResult<Obj<'py>> {
    let uid = session.getattr("uid")?;
    if session.getattr("owner_id")?.is_none() {
        user.call1((uid, session.getattr("sid")?))
    } else {
        format!("user:{uid}").into_bound_py_any(session.py())
    }
}

#[pyfunction]
pub(super) fn mcp_upload_limit<'py>(
    found: &Obj<'py>,
    maximum: &Obj<'py>,
) -> PyResult<Option<Obj<'py>>> {
    let Some(limit) = upload_hint(&found.getattr("tools")?)? else {
        return Ok(None);
    };
    Ok(Some(if limit.gt(maximum)? {
        maximum.clone()
    } else {
        limit
    }))
}

#[pyfunction]
pub(super) fn mcp_media_tool<'py>(found: &Obj<'py>, name: &Obj<'py>) -> PyResult<Obj<'py>> {
    for item in found.getattr("tools")?.try_iter()? {
        let item = item?;
        if item.is_instance_of::<PyDict>() && item.call_method1("get", ("name",))?.eq(name)? {
            return Ok(item);
        }
    }
    Err(PyStopIteration::new_err(()))
}

pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mcp_section_definitions, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_result_mimes, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_observe_tools, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_offer_status, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_shared_clause, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_address_key, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_media_header, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_read_restriction, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_section_names, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_user_scope, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_upload_limit, m)?)?;
    m.add_function(wrap_pyfunction!(mcp_media_tool, m)?)?;

    Ok(())
}
