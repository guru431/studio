//! Ответы моста. В каждую карточку копируем только перечисленные поля.
use crate::schema::{at, items, string};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PySlice, PyString, PyTuple};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

pub(super) fn text(row: &Value<'_>, k: &str) -> Option<String> {
    at(row, &[k]).and_then(string)
}
pub(super) fn allowed(row: &Value<'_>, k: &str, choices: &[&str]) -> Option<String> {
    text(row, k).filter(|s| choices.contains(&s.as_str()))
}
fn member(row: &Value<'_>, k: &str, choices: &Bound<'_, PyTuple>) -> Option<String> {
    text(row, k).filter(|s| choices.contains(s).unwrap_or_default())
}
pub(super) fn flag(row: &Value<'_>, k: &str) -> bool {
    at(row, &[k])
        .is_some_and(|v| v.is_exact_instance_of::<PyBool>() && v.is_truthy().unwrap_or_default())
}
pub(super) fn number(row: &Value<'_>, k: &str) -> Option<i64> {
    at(row, &[k])
        .filter(|v| v.is_exact_instance_of::<PyInt>())?
        .extract::<i64>()
        .ok()
        .filter(|v| *v >= 0)
}
fn stamp<'py>(row: &Value<'py>) -> Option<Value<'py>> {
    at(row, &["checked_at"]).filter(|v| {
        (v.is_exact_instance_of::<PyFloat>() || v.is_exact_instance_of::<PyInt>())
            && v.extract::<f64>().is_ok_and(|n| n.is_finite() && n >= 0.)
    })
}
fn installation(row: &Value<'_>) -> Option<String> {
    text(row, "installation").filter(|s| {
        s.len() == 24
            && s.bytes()
                .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
    })
}

fn fields<'py>(row: &Value<'py>, sources: &Bound<'py, PyTuple>) -> PyResult<Dict<'py>> {
    static VERSION: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^[0-9]{1,6}(?:\.[0-9]{1,6}){2,3}(?:-[A-Za-z0-9][A-Za-z0-9.-]{0,48})?$")
            .unwrap()
    });
    let version = |k| text(row, k).filter(|s| VERSION.is_match(s));
    Ok(obj!(row.py(),
        "installed"=>flag(row,"installed"),"version"=>version("version"),
        "cli_version"=>version("cli_version"),"latest"=>version("latest"),
        "source"=>member(row,"source",sources),
        "update_available"=>flag(row,"update_available"),"can_update"=>flag(row,"can_update"),
        "reason"=>allowed(row,"reason",&["not_installed","bridge","manager","manual","check","node","unusable","license"])
    ))
}

#[pyfunction]
pub fn software<'py>(
    data: &Dict<'py>,
    visible: &Bound<'py, PyTuple>,
    software: &Bound<'py, PyTuple>,
    agents: &Bound<'py, PyTuple>,
    sources: &Bound<'py, PyTuple>,
    failures: &Bound<'py, PyTuple>,
) -> PyResult<Dict<'py>> {
    let py = data.py();
    let result = PyList::empty(py);
    let mut seen = HashSet::new();
    for row in items(data.get_item("items")?).take(software.len()) {
        let Some(id) = member(&row, "id", visible) else {
            continue;
        };
        if !seen.insert(id.clone()) {
            continue;
        }
        let item = obj!(py, "id"=>id);
        item.update(fields(&row, sources)?.as_mapping())?;
        let variants = PyList::empty(py);
        let mut keys = HashSet::new();
        for v in items(at(&row, &["installations"])).take(12) {
            let Some(key) = installation(&v) else {
                continue;
            };
            if !keys.insert(key.clone()) {
                continue;
            }
            let entry = fields(&v, sources)?;
            entry.set_item("installation", key)?;
            entry.set_item("used", flag(&v, "used"))?;
            entry.set_item("desktop", flag(&v, "desktop"))?;
            variants.append(entry)?;
        }
        if !variants.is_empty() {
            item.set_item("installations", variants)?;
        }
        result.append(item)?;
    }
    let raw = data
        .get_item("update")?
        .unwrap_or_else(|| py.None().into_bound(py));
    let tool =
        text(&raw, "tool").filter(|v| v == "all" || software.contains(v).unwrap_or_default());
    let state = allowed(
        &raw,
        "state",
        &["idle", "waiting", "updating", "done", "error", "cancelled"],
    );
    let update = obj!(py,"tool"=>&tool,"state"=>state.as_deref().unwrap_or("error"));
    if let Some(key) = installation(&raw) {
        update.set_item("installation", key)?;
    }
    let details = PyList::empty(py);
    for row in items(at(&raw, &["details"])).take(12 * agents.len()) {
        let (Some(tool), Some(source), Some(status)) = (
            member(&row, "tool", software),
            member(&row, "source", sources),
            allowed(&row, "state", &["updated", "current", "pending", "error"]),
        ) else {
            continue;
        };
        let detail = obj!(py,"tool"=>tool,"source"=>source,"state"=>&status);
        if let Some(key) = installation(&row) {
            detail.set_item("installation", key)?;
        }
        if status == "error" {
            if let Some(reason) = member(&row, "reason", failures) {
                detail.set_item("reason", reason)?;
            }
            if let Some(code) = number(&row, "code").filter(|n| *n <= u32::MAX as i64) {
                detail.set_item("code", code)?;
            }
        }
        details.append(detail)?;
    }
    if !details.is_empty() {
        update.set_item("details", details)?;
    }
    if tool.as_deref() == Some("all") {
        let results = PyDict::new(py);
        for id in agents.iter() {
            let name = id.extract::<&str>()?;
            if let Some(value) = at(&raw, &["results", name])
                .and_then(string)
                .filter(|s| matches!(s.as_str(), "done" | "error"))
            {
                results.set_item(name, value)?;
            }
        }
        update.set_item("results", results)?;
    }
    Ok(obj!(py,"items"=>result,"update"=>update))
}

#[pyfunction]
pub fn self_check<'py>(data: &Dict<'py>, checks: &Bound<'py, PyTuple>) -> PyResult<Dict<'py>> {
    static CODE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[a-z_]{1,24}$").unwrap());
    static VERSION: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^[0-9]{1,6}(?:\.[0-9]{1,6}){1,3}$").unwrap());
    let py = data.py();
    let result = PyList::empty(py);
    let mut seen = HashSet::new();
    for row in items(data.get_item("items")?).take(checks.len()) {
        let Some(id) = member(&row, "id", checks) else {
            continue;
        };
        if !seen.insert(id.clone()) {
            continue;
        }
        let state = allowed(&row, "state", &["ok", "warn", "fail", "off"]);
        result.append(obj!(py,"id"=>id,"state"=>state.as_deref().unwrap_or("fail"),
            "code"=>text(&row,"code").filter(|v|CODE.is_match(v)),
            "version"=>text(&row,"version").filter(|v|VERSION.is_match(v)),
            "login"=>allowed(&row,"login",&["yes","no","unknown"]),
            "count"=>number(&row,"count"),"total"=>number(&row,"total"),"free"=>number(&row,"free")))?;
    }
    Ok(obj!(py,"items"=>result,"checked_at"=>stamp(data)))
}

#[pyfunction]
pub fn log_lines<'py>(data: &Dict<'py>, count: usize, limit: usize) -> PyResult<Dict<'py>> {
    let py = data.py();
    let lines = PyList::empty(py);
    if let Some(list) = at(data, &["lines"]).and_then(|v| v.cast_into::<PyList>().ok()) {
        for i in list.len().saturating_sub(count)..list.len() {
            let value = list.get_item(i)?;
            if !value.is_instance_of::<PyString>() {
                continue;
            }
            if let Ok(line) = value.extract::<&str>() {
                lines.append(
                    line.chars()
                        .filter(|c| !c.is_ascii_control() || *c == '\t')
                        .take(limit)
                        .collect::<String>(),
                )?;
            } else {
                let bytes = value.call_method1("encode", ("utf-8", "surrogatepass"))?;
                let clean: Vec<_> = bytes
                    .extract::<&[u8]>()?
                    .iter()
                    .copied()
                    .filter(|b| !b.is_ascii_control() || *b == b'\t')
                    .collect();
                let line =
                    PyBytes::new(py, &clean).call_method1("decode", ("utf-8", "surrogatepass"))?;
                lines.append(line.get_item(PySlice::new(py, 0, limit as isize, 1))?)?;
            }
        }
    }
    Ok(obj!(py,"lines"=>lines))
}

// Windows допускает одиночный суррогат в пути. Вернуть исходную строку без потерь.
fn clean(v: Value<'_>, max: usize) -> Option<Value<'_>> {
    if !v.is_instance_of::<PyString>() || !(1..=max).contains(&v.len().ok()?) {
        return None;
    }
    let bytes = v.call_method1("encode", ("utf-8", "surrogatepass")).ok()?;
    (!bytes
        .extract::<&[u8]>()
        .ok()?
        .iter()
        .any(u8::is_ascii_control))
    .then_some(v)
}

#[pyfunction]
pub fn computer_snapshot<'py>(data: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = data.py();
    let mut memory = None;
    if let Some(row) = data.get_item("memory")? {
        if let (Some(total), Some(available), Some(used)) = (
            number(&row, "total"),
            number(&row, "available"),
            number(&row, "used"),
        ) {
            if total > 0 && used.checked_add(available) == Some(total) {
                memory = Some(obj!(py,"total"=>total,"available"=>available,"used"=>used));
            }
        }
    }
    let disks = PyList::empty(py);
    for row in items(data.get_item("disks")?).take(64) {
        if let Some(path) = at(&row, &["path"]).and_then(|v| clean(v, 4096)) {
            let total = number(&row, "total");
            let free = number(&row, "free").filter(|f| total.is_some_and(|n| *f <= n));
            disks.append(obj!(py,"path"=>path,"total"=>total,"free"=>free))?;
        }
    }
    let paths = PyDict::new(py);
    for path in items(data.get_item("projects_roots")?)
        .take(64)
        .filter_map(|v| clean(v, 4096))
    {
        paths.set_item(path, py.None())?;
    }
    let roots = paths.keys();
    let field = |k| at(data, &[k]).and_then(|v| clean(v, 512));
    Ok(
        obj!(py,"hostname"=>field("hostname"),"username"=>field("username"),"os"=>field("os"),
        "memory"=>memory,"disks"=>disks,"projects_roots"=>roots,"checked_at"=>stamp(data)),
    )
}

fn label<'py>(row: &Value<'py>, k: &str, max: isize) -> PyResult<Value<'py>> {
    let Some(value) = at(row, &[k]).filter(|v| !v.is_none()) else {
        return Ok(PyString::new(row.py(), "").into_any());
    };
    value.str()?.get_item(PySlice::new(row.py(), 0, max, 1))
}

#[pyfunction]
pub fn agent_hits<'py>(
    data: &Dict<'py>,
    single: bool,
    engines: &Dict<'py>,
) -> PyResult<Bound<'py, PyList>> {
    static CHAT: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$").unwrap());
    static PID: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[0-9a-f]{16}$").unwrap());
    let py = data.py();
    let result = PyList::empty(py);
    for row in items(data.get_item("items")?).take(60) {
        let Some(chat) = text(&row, "chat").filter(|c| CHAT.is_match(c)) else {
            continue;
        };
        let engine = match at(&row, &["engine"]) {
            Some(v) => {
                let Some(name) = string(v) else { continue };
                name
            }
            None => "claude".into(),
        };
        if !engines.contains(&engine)? {
            continue;
        }
        let project = text(&row, "project").filter(|p| PID.is_match(p));
        if !single && project.is_none() {
            continue;
        }
        let snippets = PyList::empty(py);
        for s in items(at(&row, &["snippets"])).take(3) {
            if let Some(role) = allowed(&s, "role", &["user", "assistant"]) {
                snippets.append(obj!(py,"text"=>label(&s,"text",400)?,"role"=>role))?;
            }
        }
        let item = obj!(py,"chat"=>chat,"engine"=>engine,"title"=>label(&row,"title",200)?,"snippets"=>snippets);
        if !single {
            item.set_item("project", project)?;
            item.set_item("project_name", label(&row, "project_name", 255)?)?;
        }
        result.append(item)?;
    }
    Ok(result)
}
