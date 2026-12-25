//! Параметры модели и состав запроса Open WebUI.
use crate::schema::{at, is, items};
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn enabled(root: &Value<'_>, keys: &[&str]) -> bool {
    at(root, keys).is_some_and(|v| v.is_truthy().unwrap_or(false))
}
#[pyfunction]
pub fn owui_raster(mime: &Value<'_>) -> bool {
    mime.extract::<&str>()
        .is_ok_and(|s| s.starts_with("image/") && !s.contains("svg"))
}

#[pyfunction]
pub fn owui_features<'py>(
    config: &Value<'py>,
    meta: &Value<'py>,
    ui: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = config.py();
    let allowed = |name: &str| {
        enabled(config, &["features", &format!("enable_{name}")])
            && !at(meta, &["capabilities", name]).is_some_and(|v| {
                v.is_exact_instance_of::<PyBool>() && !v.is_truthy().unwrap_or(true)
            })
    };
    let on = |name: &str| {
        allowed(name)
            && items(at(meta, &["defaultFeatureIds"])).any(|v| v.eq(name).unwrap_or(false))
    };
    let out = obj!(py, "voice" => false);
    for (name, model) in [
        ("image_generation", "imageModelId"),
        ("video_generation", "videoModelId"),
    ] {
        let active = on(name);
        let chosen = at(meta, &[model])
            .filter(|v| active && v.is_instance_of::<PyString>() && v.is_truthy().unwrap_or(false));
        if let Some(chosen) = chosen {
            out.set_item(name, obj!(py, "model" => chosen))?;
        } else {
            out.set_item(name, active)?;
        }
    }
    if at(config, &["code", "interpreter_engine"]).is_some_and(|v| {
        !v.is_none() && !v.eq("").unwrap_or(false) && !v.eq("pyodide").unwrap_or(false)
    }) {
        out.set_item("code_interpreter", on("code_interpreter"))?;
    }
    let always = is(ui, &["webSearch"], "always") && allowed("web_search");
    out.set_item(
        "web_search",
        (on("web_search") || always)
            && !enabled(config, &["features", "enable_web_search_confirmation"]),
    )?;
    if at(ui, &["memory"]).filter(|v| !v.is_none()).map_or_else(
        || enabled(config, &["features", "enable_memories"]),
        |v| v.is_truthy().unwrap_or(false),
    ) {
        out.set_item("memory", true)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn owui_tool_ids<'py>(
    config: &Value<'py>,
    meta: &Value<'py>,
    ui: &Value<'py>,
) -> PyResult<List<'py>> {
    let ids = at(meta, &["toolIds"])
        .filter(|v| v.is_instance_of::<PyList>())
        .or_else(|| at(ui, &["tools"]));
    let out = PyList::empty(config.py());
    for id in items(ids) {
        let Ok(s) = id.extract::<&str>() else {
            continue;
        };
        let key = if s.starts_with("server:") {
            "enable_tool_servers"
        } else {
            "enable_tools"
        };
        if enabled(config, &["features", key]) {
            out.append(id)?;
        }
    }
    Ok(out)
}

type Turn<'py> = (
    Value<'py>,
    Value<'py>,
    Value<'py>,
    Value<'py>,
    Value<'py>,
    Value<'py>,
    Value<'py>,
    i64,
);

#[pyfunction]
pub fn owui_payload<'py>(
    config: &Value<'py>,
    meta: &Value<'py>,
    ui: &Value<'py>,
    turn: Turn<'py>,
    previous: &List<'py>,
    attachments: &List<'py>,
    modes: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = config.py();
    let (model, text, sid, chat, parent, id, answer, now) = turn;
    let user = obj!(py, "id" => id,"parentId"=>&parent,"childrenIds"=>PyList::empty(py),
        "role" => "user", "content" => &text,
        "timestamp" => now, "models" => PyList::new(py, [&model])?);
    if !attachments.is_empty() {
        user.set_item("files", attachments)?;
    }
    let messages = PyList::empty(py);
    if let Some(system) =
        at(ui, &["system"]).filter(|v| v.extract::<&str>().is_ok_and(|s| !trim(s).is_empty()))
    {
        messages.append(obj!(py, "role" => "system", "content" => system))?;
    }
    messages.append(obj!(py, "role" => "user", "content" => text))?;
    let payload = obj!(py, "stream" => true, "model" => model, "messages" => messages,
        "tool_ids" => owui_tool_ids(config, meta, ui)?, "features" => owui_features(config, meta, ui)?,
        "session_id" => sid, "id" => answer, "parent_id" => parent, "user_message" => user);
    let files = PyDict::new(py);
    for item in previous {
        files.set_item(item.get_item("id")?, item)?;
    }
    for item in attachments {
        if !owui_raster(&item.get_item("content_type")?) {
            let id = item.get_item("id")?;
            if !files.contains(&id)? {
                files.set_item(id, item)?;
            }
        }
    }
    if !files.is_empty() {
        payload.set_item("files", files.values())?;
    }
    if chat.is_none() {
        payload.set_item("background_tasks", obj!(py, "title_generation" => true))?;
    } else {
        payload.set_item("chat_id", chat)?;
    }
    if let Some(mode) =
        at(ui, &["params", "tool_approval_mode"]).filter(|v| modes.contains(v).unwrap_or(false))
    {
        payload.set_item("params", obj!(py, "tool_approval_mode" => mode))?;
    }
    Ok(payload)
}
