//! Указания модели и пометки каталога MCP. Итоговую политику задаёт сервер.
use crate::context::attribute;
use crate::text::{space, trim};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString};
use regex::Regex;
use std::fmt::Write;
use std::sync::LazyLock;

#[pyfunction]
pub fn clean_instructions(text: &str, limit: usize, cut: &str) -> String {
    static BLANKS: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\n(?:[ \t]*\n){3,}").unwrap());
    static TAG: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)<([\s\x1c-\x1f]*/?[\s\x1c-\x1f]*)(mcp-rules)").unwrap());
    let visible=text.chars().filter(|c|!matches!(c,'\0'..='\u{8}'|'\u{b}'..='\u{1f}'|'\u{202a}'..='\u{202e}'|'\u{2066}'..='\u{2069}'|'\u{200b}'..='\u{200f}'|'\u{2060}'|'\u{feff}')).collect::<String>();
    let text = BLANKS.replace_all(&visible, "\n\n\n");
    let text = TAG.replace_all(&text, "‹$1$2");
    let text = trim(&text);
    if text.chars().count() <= limit {
        return text.to_owned();
    }
    let mut out = text
        .chars()
        .take(limit.saturating_sub(cut.chars().count()))
        .collect::<String>();
    out.truncate(out.trim_end_matches(space).len());
    out.push_str(cut);
    out
}

#[pyfunction]
pub fn mcp_instructions(
    servers: Vec<(String, String)>,
    files: Vec<String>,
    frame: &str,
    cut: &str,
    limit: usize,
    mut remaining: usize,
) -> String {
    let mut parts = vec![];
    for (name, instructions) in servers {
        if remaining <= cut.chars().count() {
            break;
        }
        let text = clean_instructions(&instructions, limit.min(remaining), cut);
        if text.is_empty() {
            continue;
        }
        remaining -= text.chars().count();
        if parts.is_empty() {
            parts.push(frame.to_owned());
        }
        let mut rule = String::from("<mcp-rules server=\"");
        attribute(&mut rule, &clean_instructions(&name, 200, cut));
        write!(rule, "\">\n{text}\n</mcp-rules>").unwrap();
        parts.push(rule);
    }
    parts.extend(files.into_iter().filter(|line| !line.is_empty()));
    parts.join("\n\n")
}

#[pyfunction]
pub fn knowledge_text(mut rows: Vec<(String, usize, String)>, excerpts: bool) -> String {
    let mut out = String::new();
    if excerpts {
        rows.sort_by_key(|r| r.1);
    }
    for (name, n, text) in rows {
        if excerpts {
            if !out.is_empty() {
                out.push_str("\n\n");
            }
            write!(out, "[кусок {n}]\n{text}").unwrap();
        } else {
            out.push_str("<excerpt source=\"");
            attribute(&mut out, &name);
            write!(out, "\" n=\"{n}\">\n{text}\n</excerpt>\n").unwrap();
        }
    }
    out
}

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

fn flag(v: Option<Value<'_>>) -> bool {
    v.is_some_and(|v| v.cast::<PyBool>().is_ok_and(|b| b.is_true()))
}

fn number(v: &Value<'_>) -> PyResult<bool> {
    Ok(v.is_exact_instance_of::<PyInt>()
        || (v.is_exact_instance_of::<PyFloat>() && v.extract::<f64>()?.is_finite()))
}

fn condition<'py>(py: Python<'py>, v: &Value<'py>) -> PyResult<Option<Dict<'py>>> {
    let Ok(d) = v.cast::<PyDict>() else {
        return Ok(None);
    };
    let Some(arg) = d.get_item("arg")?.and_then(|v| v.extract::<String>().ok()) else {
        return Ok(None);
    };
    if d.len() != 2
        || !(1..=128).contains(&arg.len())
        || !arg
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_.-".contains(&c))
    {
        return Ok(None);
    }
    let out = PyDict::new(py);
    out.set_item("arg", arg)?;
    if let Some(gt) = d.get_item("gt")? {
        if !number(&gt)? {
            return Ok(None);
        }
        out.set_item("gt", gt)?;
    } else if flag(d.get_item("nonempty")?) {
        out.set_item("nonempty", true)?;
    } else {
        return Ok(None);
    }
    Ok(Some(out))
}

#[pyfunction]
pub fn mcp_confirmation<'py>(
    py: Python<'py>,
    raw: &Value<'py>,
    message_max: usize,
    when_max: usize,
) -> PyResult<Option<Dict<'py>>> {
    let mut when = vec![];
    let mut message = None;
    if let Ok(d) = raw.cast::<PyDict>() {
        if let Some(s) = d
            .get_item("message")?
            .and_then(|v| v.extract::<String>().ok())
        {
            message = Some(trim(&s).chars().take(message_max).collect::<String>())
                .filter(|s| !s.is_empty());
        }
        if let Some(items) = d
            .get_item("when")?
            .and_then(|v| v.cast_into::<PyList>().ok())
            .filter(|v| v.len() <= when_max)
        {
            for v in items.iter() {
                let Some(test) = condition(py, &v)? else {
                    // Ошибка любого условия делает подтверждение безусловным.
                    when.clear();
                    break;
                };
                when.push(test);
            }
        }
    } else if !flag(Some(raw.clone())) {
        return Ok(None);
    }
    let result = PyDict::new(py);
    result.set_item("message", message)?;
    result.set_item("when", when)?;
    Ok(Some(result))
}

#[pyfunction]
pub fn mcp_hints<'py>(
    py: Python<'py>,
    tool: &Dict<'py>,
    public: &Value<'py>,
    message_max: usize,
    when_max: usize,
) -> PyResult<Dict<'py>> {
    let meta = tool
        .get_item("_meta")?
        .and_then(|d| d.cast_into::<PyDict>().ok())
        .unwrap_or_else(|| PyDict::new(py));
    let name = tool
        .get_item("name")?
        .and_then(|v| v.extract::<String>().ok());
    let web = if let Some(s) = name {
        public.contains(s.to_lowercase().replace('-', "_"))?
    } else {
        false
    };
    let world = match tool
        .get_item("annotations")?
        .and_then(|v| v.cast_into::<PyDict>().ok())
    {
        Some(d) => flag(d.get_item("openWorldHint")?),
        None => false,
    };
    let confirm = match meta.get_item("studio/confirm")? {
        Some(raw) => mcp_confirmation(py, &raw, message_max, when_max)?,
        None => None,
    };
    let out = PyDict::new(py);
    out.set_item("open_world", web || world)?;
    out.set_item("confirm", confirm)?;
    out.set_item("chat_files", upload_limit(tool))?;
    out.set_item("poll", flag(meta.get_item("studio/poll")?))?;
    Ok(out)
}

#[pyfunction]
pub fn mcp_effective<'py>(
    py: Python<'py>,
    tool: &Dict<'py>,
    rule: &Value<'py>,
    public: &Value<'py>,
    message_max: usize,
    when_max: usize,
) -> PyResult<Dict<'py>> {
    let hint = mcp_hints(py, tool, public, message_max, when_max)?;
    if rule.is_none() {
        return Ok(hint);
    }
    let world = rule.get_item("open_world")?;
    if !world.is_none() {
        hint.set_item("open_world", world.is_truthy()?)?;
    }
    let raw = rule.get_item("confirm")?;
    if raw.eq("never")? {
        hint.set_item("confirm", py.None())?;
    } else if !raw.is_none() {
        let confirmation = py
            .import("json")?
            .getattr("loads")?
            .call1((raw,))
            .and_then(|v| mcp_confirmation(py, &v, message_max, when_max));
        // Только явное never снимает подтверждение. Битое правило требует его при каждом вызове.
        let confirm = match confirmation {
            Ok(Some(d)) => d,
            Err(e) if !e.is_instance_of::<pyo3::exceptions::PyValueError>(py) => return Err(e),
            _ => obj!(py,"message"=>py.None(),"when"=>PyList::empty(py)),
        };
        hint.set_item("confirm", confirm)?;
    }
    Ok(hint)
}

fn upload_limit<'py>(tool: &Value<'py>) -> Option<Value<'py>> {
    crate::schema::at(tool, &["_meta", "studio/chat-files", "max_bytes"])
        .filter(|v| v.is_exact_instance_of::<PyInt>() && v.gt(0).unwrap_or(false))
}

#[pyfunction]
pub fn upload_hint<'py>(tools: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    for tool in tools.try_iter()? {
        let tool = tool?;
        if crate::schema::is(&tool, &["name"], "artifact_upload") {
            return Ok(upload_limit(&tool));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn mcp_card<'py>(row: &Value<'py>, editor: bool) -> PyResult<Dict<'py>> {
    let shared = row.get_item("user_id")?.is_none();
    let py = row.py();
    let card = obj!(py, "id"=>row.get_item("id")?, "name"=>row.get_item("name")?,
        "enabled"=>row.get_item("enabled")?.is_truthy()?);
    if shared && !editor {
        card.set_item("url", "")?;
    } else {
        card.set_item("url", row.get_item("url")?)?;
    }
    if shared {
        card.set_item("shared", true)?;
        card.set_item(
            "dialog_default",
            row.get_item("dialog_default")?.is_truthy()?,
        )?;
        if editor {
            card.set_item("protected", row.get_item("protected")?.is_truthy()?)?;
        }
    }
    Ok(card)
}

fn exceeds(py: Python<'_>, value: &Value<'_>, bound: &Value<'_>) -> PyResult<bool> {
    let numeric = if value.is_instance_of::<PyString>() {
        match py.get_type::<PyFloat>().call1((value,)) {
            Ok(n) => n,
            Err(e) if e.is_instance_of::<pyo3::exceptions::PyValueError>(py) => return Ok(false),
            Err(e) => return Err(e),
        }
    } else {
        value.clone()
    };
    Ok(number(&numeric)? && numeric.gt(bound)?)
}

fn filled(value: &Value<'_>) -> PyResult<bool> {
    if let Ok(s) = value.extract::<&str>() {
        return Ok(!trim(s).is_empty());
    }
    if value.is_instance_of::<PyList>()
        || value.is_instance_of::<PyDict>()
        || value.is_instance_of::<PyBool>()
    {
        return value.is_truthy();
    }
    Ok(!value.is_none())
}

#[pyfunction]
pub fn confirm_needed(py: Python<'_>, hint: &Dict<'_>, args: &Value<'_>) -> PyResult<bool> {
    let Some(confirm) = hint.get_item("confirm")?.filter(|v| !v.is_none()) else {
        return Ok(false);
    };
    let items = confirm.get_item("when")?.cast_into::<PyList>()?;
    if items.is_empty() {
        return Ok(true);
    }
    let Ok(args) = args.cast::<PyDict>() else {
        return Ok(true);
    };
    for item in items.iter() {
        let d = item.cast::<PyDict>()?;
        let Some(value) = args.get_item(item.get_item("arg")?)? else {
            continue;
        };
        let needed = match d.get_item("gt")? {
            Some(bound) => exceeds(py, &value, &bound)?,
            None => filled(&value)?,
        };
        if needed {
            return Ok(true);
        }
    }
    Ok(false)
}
