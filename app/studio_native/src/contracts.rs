//! Представление ответов MCP и объявленных версий контрактов Studio.
use crate::schema::{at, is, items, string};
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PySlice, PyString};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Features<'py> = (Option<Dict<'py>>, List<'py>, bool, bool);
type Artifact = (String, String, String);

fn text(v: Option<Value<'_>>, limit: usize) -> String {
    static HIDDEN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{C}\p{Z}&&[^ ]]").unwrap());
    let Some(s) = v.and_then(string) else {
        return String::new();
    };
    trim(&HIDDEN.replace_all(&s, ""))
        .chars()
        .take(limit)
        .collect()
}

fn positive(v: &Value<'_>) -> bool {
    v.is_exact_instance_of::<PyInt>() && v.gt(0).unwrap_or(false)
}

fn contract<'py>(data: &Value<'py>, key: &str) -> Option<Value<'py>> {
    let item = at(data, &["experimental", key])?;
    let version = at(&item, &["version"])?;
    (version.is_exact_instance_of::<PyInt>() && version.eq(1).ok()?).then_some(item)
}

#[pyfunction]
pub fn mcp_features<'py>(
    py: Python<'py>,
    data: &Value<'py>,
    limits: (usize, usize, usize, usize),
) -> PyResult<Features<'py>> {
    static KEY: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^[a-z0-9][a-z0-9_-]{0,63}$").unwrap());
    let (maximum, count, title_max, accept_max) = limits;
    let mut files = None;
    if let Some(item) = contract(data, "studio/files") {
        if let (Some(size), Some(chunk)) = (
            at(&item, &["max_upload"]).filter(positive),
            at(&item, &["chunk"]).filter(positive),
        ) {
            let d = PyDict::new(py);
            d.set_item("max_upload", size)?;
            d.set_item("chunk", chunk)?;
            files = Some(d);
        }
    }
    let users = PyList::empty(py);
    let mut keys = HashSet::new();
    let listed = contract(data, "studio/user-files").and_then(|v| at(&v, &["files"]));
    for v in items(listed) {
        let Some(key) = at(&v, &["key"])
            .and_then(string)
            .filter(|s| KEY.is_match(s))
        else {
            continue;
        };
        let Some(size) = at(&v, &["max_bytes"]).filter(positive) else {
            continue;
        };
        if !keys.insert(key.clone()) {
            continue;
        }
        let d = PyDict::new(py);
        let title = text(at(&v, &["title"]), title_max);
        d.set_item("key", &key)?;
        d.set_item("title", if title.is_empty() { key } else { title })?;
        d.set_item("accept", text(at(&v, &["accept"]), accept_max))?;
        d.set_item(
            "max_bytes",
            size.extract::<usize>().unwrap_or(maximum).min(maximum),
        )?;
        users.append(d)?;
        if users.len() >= count {
            break;
        }
    }
    Ok((
        files,
        users,
        contract(data, "studio/status").is_some(),
        contract(data, "studio/jobs").is_some(),
    ))
}

fn number(v: &Value<'_>) -> bool {
    (v.is_exact_instance_of::<PyInt>() || v.is_exact_instance_of::<PyFloat>())
        && v.ge(0).unwrap_or(false)
}

#[pyfunction]
pub fn mcp_file_item<'py>(spec: &Dict<'py>, reply: &Value<'py>) -> PyResult<Dict<'py>> {
    let out = spec.copy()?;
    let present =
        at(reply, &["present"]).is_some_and(|v| v.cast::<PyBool>().is_ok_and(|b| b.is_true()));
    out.set_item("present", present)?;
    if let Some(size) =
        at(reply, &["size"]).filter(|v| v.is_exact_instance_of::<PyInt>() && number(v))
    {
        out.set_item("size", size)?;
    } else {
        out.set_item("size", 0)?;
    }
    out.set_item("mtime", at(reply, &["mtime"]).filter(number))?;
    Ok(out)
}

#[pyfunction]
pub fn mcp_state<'py>(
    py: Python<'py>,
    body: &Value<'py>,
    states: &Value<'py>,
    queue_max: usize,
    message_max: usize,
) -> PyResult<Option<Dict<'py>>> {
    let Some(state) = at(body, &["state"]).and_then(string) else {
        return Ok(None);
    };
    if !states.contains(&state)? {
        return Ok(None);
    }
    let queue = |v: Option<Value<'py>>| {
        v.filter(|n| n.is_exact_instance_of::<PyInt>())
            .and_then(|n| n.extract::<usize>().ok())
            .filter(|n| *n <= queue_max)
    };
    let out = PyDict::new(py);
    out.set_item("state", state)?;
    out.set_item("queue", queue(at(body, &["queue"])).unwrap_or_default())?;
    out.set_item("message", text(at(body, &["message"]), message_max))?;
    if let Some(queues) = at(body, &["queues"]).filter(|v| v.is_instance_of::<PyDict>()) {
        let d = PyDict::new(py);
        for key in ["aitools", "models"] {
            d.set_item(key, queue(at(&queues, &[key])))?;
        }
        out.set_item("queues", d)?;
    }
    Ok(Some(out))
}

pub(super) fn valid_id(s: &str, prefix: &str) -> bool {
    s.strip_prefix(prefix).is_some_and(|tail| {
        tail.len() == 32
            && tail
                .bytes()
                .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
    })
}

pub(super) fn id(value: &Value<'_>, key: &str, prefix: &str) -> Option<String> {
    at(value, &[key])
        .and_then(string)
        .filter(|s| valid_id(s, prefix))
}

#[pyfunction]
pub fn mcp_jobs<'py>(
    py: Python<'py>,
    body: &Value<'py>,
    states: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let jobs = PyList::empty(py);
    for v in items(at(body, &["jobs"])) {
        let Some(key) = id(&v, "id", "job_") else {
            continue;
        };
        let d = PyDict::new(py);
        let status = text(at(&v, &["status"]), 32);
        d.set_item("id", key)?;
        d.set_item("source", text(at(&v, &["source"]), 24))?;
        d.set_item(
            "status",
            if states.contains(&status)? {
                &status
            } else {
                "unknown"
            },
        )?;
        d.set_item("tool", text(at(&v, &["tool"]), 64))?;
        d.set_item(
            "created",
            at(&v, &["created_at"]).filter(|n| number(n) && n.lt(4102444800u64).unwrap_or(false)),
        )?;
        jobs.append(d)?;
    }
    let out = PyDict::new(py);
    out.set_item("jobs", jobs)?;
    if let Some(next) = id(body, "next_cursor", "job_") {
        out.set_item("next_cursor", next)?;
    }
    Ok(out)
}

// Некорректные суррогаты в JSON заменяются так же, как при encode("utf-8", "replace").
pub(super) fn clean(v: Option<Value<'_>>, limit: usize) -> PyResult<String> {
    let Some(v) = v.filter(|s| s.is_instance_of::<PyString>()) else {
        return Ok(String::new());
    };
    if let Ok(s) = v.extract::<&str>() {
        return Ok(s.chars().take(limit).collect());
    }
    let slice = PySlice::new(v.py(), 0, limit.min(isize::MAX as usize) as isize, 1);
    v.get_item(slice)?
        .call_method1("encode", ("utf-8", "replace"))?
        .call_method0("decode")?
        .extract()
}

#[pyfunction]
pub fn mcp_first_text(result: &Value<'_>, limit: usize) -> PyResult<String> {
    let mut out = String::new();
    let mut first = true;
    let mut left = limit;
    for item in items(at(result, &["content"])) {
        if left == 0 {
            break;
        }
        if !is(&item, &["type"], "text") {
            continue;
        }
        let Some(v) = at(&item, &["text"]).filter(|v| v.is_instance_of::<PyString>()) else {
            continue;
        };
        if !first {
            out.push('\n');
            left -= 1;
        }
        first = false;
        let s = clean(Some(v), left)?;
        left -= s.chars().count();
        out.push_str(&s);
    }
    Ok(out)
}

#[pyfunction]
pub fn mcp_artifacts(data: &Value<'_>) -> PyResult<Vec<Artifact>> {
    Ok(artifact_items(data)?
        .into_iter()
        .map(|(file, _)| file)
        .collect())
}

pub(super) fn artifact_items<'py>(data: &Value<'py>) -> PyResult<Vec<(Artifact, Value<'py>)>> {
    let mut found = vec![];
    for a in items(at(data, &["artifacts"])).take(128) {
        let Some(key) = id(&a, "id", "art_") else {
            continue;
        };
        let Some(mime) = at(&a, &["mime_type"]).and_then(string) else {
            continue;
        };
        if is(&a, &["download_path"], &format!("/artifacts/{key}/content")) {
            let file = (key, mime, clean(at(&a, &["name"]), 120)?);
            found.push((file, a));
        }
    }
    Ok(found)
}

fn choice<'py>(data: &Value<'py>) -> Option<Value<'py>> {
    items(at(data, &["choices"])).next()
}

#[pyfunction]
pub fn mcp_result_text<'py>(
    py: Python<'py>,
    data: &Value<'py>,
    limit: usize,
) -> PyResult<Value<'py>> {
    let lines = PyList::empty(py);
    for row in items(at(data, &["segments"])) {
        if let Some(s) = at(&row, &["text"]).filter(|v| v.is_instance_of::<PyString>()) {
            let speaker = clean(at(&row, &["speaker"]), 80)?;
            if speaker.is_empty() {
                lines.append(s)?;
            } else {
                lines.append(PyString::new(py, &format!("{speaker}: ")).add(s)?)?;
            }
        }
    }
    if !lines.is_empty() {
        let joined = PyString::new(py, "\n").call_method1("join", (lines,))?;
        return Ok(PyString::new(py, &clean(Some(joined), limit)?).into_any());
    }
    for key in ["text", "markdown", "translation"] {
        if let Some(s) = at(data, &[key]).filter(|v| v.is_instance_of::<PyString>()) {
            return Ok(PyString::new(py, &clean(Some(s), limit)?).into_any());
        }
    }
    let content = choice(data).and_then(|v| at(&v, &["message", "content"]));
    Ok(PyString::new(py, &clean(content, limit)?).into_any())
}

type Reply<'py> = (Value<'py>, Option<Value<'py>>, Dict<'py>, Dict<'py>);
#[pyfunction]
pub fn mcp_chat_reply<'py>(
    py: Python<'py>,
    data: &Value<'py>,
    applied: &Dict<'py>,
) -> PyResult<Reply<'py>> {
    let choice = choice(data).unwrap_or_else(|| py.None().into_bound(py));
    let mut message = at(&choice, &["message"])
        .and_then(|v| v.cast_into::<PyDict>().ok())
        .unwrap_or_else(|| PyDict::new(py));
    if !applied.is_empty() {
        message = message.copy()?;
        message.set_item("applied_parameters", applied)?;
    }
    let content = match message
        .get_item("content")?
        .filter(|s| s.is_instance_of::<PyString>())
    {
        Some(s) => s,
        None => mcp_result_text(py, data, 60000)?,
    };
    let ending = at(&choice, &["finish_reason"]).filter(|s| s.is_instance_of::<PyString>());
    let usage = at(data, &["usage"])
        .and_then(|v| v.cast_into::<PyDict>().ok())
        .unwrap_or_else(|| PyDict::new(py));
    Ok((content, ending, usage, message))
}
