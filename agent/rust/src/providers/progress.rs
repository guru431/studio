//! Сводки изменений, плана и подзадач Codex. Тексты диффов не пишутся на диск.
use super::*;
use pyo3::types::PyBytes;
use regex::bytes::Regex;
use std::sync::LazyLock;

pub(super) const AGENTS_MAX: usize = 50;
const DIFF_MAX: isize = 120_000;
const FILES_MAX: usize = 200;

static BREAKS: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?-u:\r\n|[\n\r\x0b\x0c\x1c-\x1e]|\xc2\x85|\xe2\x80[\xa8\xa9])").unwrap()
});
static DESTINATION: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r#"(?-u: ("b/.*"|b/.*)$)"#).unwrap());

fn path_of<'py>(py: Python<'py>, raw: &[u8], prefix: &str) -> PyResult<Obj<'py>> {
    let mut path = PyBytes::new(py, raw).call_method1("decode", ("utf-8", "surrogatepass"))?;
    if raw.starts_with(b"\"") {
        // Git экранирует байты UTF-8 восьмеричными последовательностями.
        let parsed = py.import("ast")?.call_method1("literal_eval", (&path,));
        path = match parsed {
            Ok(value) if value.is_instance_of::<PyString>() => value,
            _ => return Ok(PyString::new(py, "").into_any()),
        };
        if let Ok(decoded) = path
            .call_method1("encode", ("latin1",))
            .and_then(|v| v.call_method1("decode", ("utf-8",)))
        {
            path = decoded;
        }
    }
    path.call_method1("removeprefix", (prefix,))
}

#[derive(Default)]
struct Change<'py> {
    path: Option<Obj<'py>>,
    added: usize,
    removed: usize,
}

impl Change<'_> {
    fn save(self, files: &Dict<'_>) -> PyResult<bool> {
        let Some(key) = self.path else {
            return Ok(true);
        };
        if !key.is_truthy()? {
            return Ok(true);
        }
        let py = files.py();
        let row = if let Some(row) = files.get_item(&key)? {
            row.cast_into::<PyDict>()?
        } else {
            if files.len() >= FILES_MAX {
                return Ok(false);
            }
            let row = row!(py,"path"=>prefix(&key,1024)?,"added"=>0,"removed"=>0);
            files.set_item(key, &row)?;
            row
        };
        row.set_item("added", row.field("added")?.add(self.added)?)?;
        row.set_item("removed", row.field("removed")?.add(self.removed)?)?;
        Ok(true)
    }
}

#[pyfunction]
pub(super) fn codex_patch<'py>(patch: &Bound<'py, PyString>) -> PyResult<Dict<'py>> {
    let py = patch.py();
    let files = PyDict::new(py);
    let mut old = None;
    let mut change: Option<Change<'py>> = None;
    let mut in_hunk = false;
    let mut truncated = patch.len()? > DIFF_MAX as usize;
    let encoded = patch
        .call_method1("encode", ("utf-8", "surrogatepass"))?
        .cast_into::<PyBytes>()?;
    for line in BREAKS.split(encoded.as_bytes()) {
        if line.starts_with(b"diff --git ") {
            if let Some(prev) = change.take() {
                truncated |= !prev.save(&files)?;
            }
            let path = DESTINATION
                .captures(line)
                .map(|cap| path_of(py, &cap[1], "b/"))
                .transpose()?;
            change = Some(Change {
                path,
                ..Default::default()
            });
            old = None;
            in_hunk = false;
        } else if line.starts_with(b"@@ ") {
            in_hunk = true;
        } else if !in_hunk && line.starts_with(b"--- ") {
            old = Some(path_of(py, &line[4..], "a/")?);
        } else if !in_hunk && line.starts_with(b"+++ ") {
            let path = path_of(py, &line[4..], "b/")?;
            change.get_or_insert_default().path = if path.eq("/dev/null")? {
                old.clone()
            } else {
                Some(path)
            };
        } else if let Some(row) = &mut change {
            if !in_hunk && line.starts_with(b"rename to ") {
                row.path = Some(path_of(py, &line[10..], "")?);
            } else if line.starts_with(b"+") {
                row.added += 1;
            } else if line.starts_with(b"-") {
                row.removed += 1;
            }
        }
    }
    if let Some(last) = change {
        truncated |= !last.save(&files)?;
    }
    Ok(row!(py,"diff"=>prefix(patch,DIFF_MAX)?,"files"=>files.values(),"truncated"=>truncated))
}

fn child_row<'py>(
    rows: &Dict<'py>,
    id: &Obj<'py>,
    pattern: &Obj<'py>,
) -> PyResult<Option<Dict<'py>>> {
    if !id.is_instance_of::<PyString>() || pattern.call_method1("fullmatch", (id,))?.is_none() {
        return Ok(None);
    }
    if let Some(previous) = rows.get_item(id)? {
        return Ok(Some(previous.cast_into::<PyDict>()?));
    }
    let row = row!(rows.py(),"id"=>id,"title"=>format!("Агент {}",prefix(id,8)?));
    rows.set_item(id, &row)?;
    Ok(Some(row))
}

#[pyfunction(signature=(items, previous=None, *, limit=Some(AGENTS_MAX)))]
pub(super) fn codex_children<'py>(
    items: &Obj<'py>,
    previous: Option<&Obj<'py>>,
    limit: Option<usize>,
) -> PyResult<List<'py>> {
    let py = items.py();
    let pattern = crate::values::agent_module(py, "limits")?.getattr("CHAT_ID")?;
    let rows = PyDict::new(py);
    if let Some(previous) = previous {
        for row in previous.try_iter()? {
            let row = row?.cast_into::<PyDict>()?;
            rows.set_item(row.field("id")?, row.copy()?)?;
        }
    }
    for item in items.try_iter()? {
        let item = item?.cast_into::<PyDict>()?;
        match item.tag("type")?.as_str() {
            "collabAgentToolCall" => {
                let states = item.object("agentsStates")?;
                let prompt = item.field("prompt")?;
                for child in item.array("receiverThreadIds")?.iter() {
                    let Some(row) = child_row(&rows, &child, &pattern)? else {
                        continue;
                    };
                    let state = states
                        .get_item(&child)?
                        .and_then(|v| v.cast_into::<PyDict>().ok());
                    let status = state
                        .map(|s| s.field("status"))
                        .transpose()?
                        .filter(|v| v.is_instance_of::<PyString>());
                    if let Some(status) = status {
                        row.set_item("status", prefix(&status, 40)?)?;
                    } else if !row.contains("status")? {
                        row.set_item(
                            "status",
                            if item.field("tool")?.eq("spawnAgent")? {
                                "running"
                            } else {
                                "unknown"
                            },
                        )?;
                    }
                    if prompt.is_instance_of::<PyString>() && prompt.is_truthy()? {
                        row.set_item("task", prefix(&prompt, 300)?)?;
                    }
                }
            }
            "subAgentActivity" => {
                let Some(row) = child_row(&rows, &item.field("agentThreadId")?, &pattern)? else {
                    continue;
                };
                let path = item.field("agentPath")?;
                if path.is_instance_of::<PyString>() {
                    row.set_item("title", prefix(&path, 200)?)?;
                }
                row.set_item(
                    "status",
                    match item.tag("kind")?.as_str() {
                        "started" | "interacted" => "running",
                        "interrupted" => "shutdown",
                        "completed" => "completed",
                        _ => "unknown",
                    },
                )?;
            }
            _ => {}
        }
    }
    let Some(limit) = limit.filter(|&n| n < rows.len()) else {
        return Ok(rows.values());
    };
    let (active, rest) = (PyList::empty(py), PyList::empty(py));
    for (_, v) in rows.iter() {
        let status = v.cast::<PyDict>()?.tag("status")?;
        if matches!(
            status.as_str(),
            "running" | "pending" | "waiting" | "inProgress"
        ) {
            active.append(v)?;
        } else {
            rest.append(v)?;
        }
    }
    active.call_method1("extend", (rest,))?;
    Ok(active.get_slice(0, limit))
}

#[pyfunction]
pub(super) fn codex_plan<'py>(value: &List<'py>) -> PyResult<List<'py>> {
    let py = value.py();
    let steps = PyList::empty(py);
    for row in value.iter().take(100) {
        let Ok(row) = row.cast::<PyDict>() else {
            continue;
        };
        let step = row.field("step")?;
        let status = if row.contains("status")? {
            row.tag("status")?
        } else {
            "pending".into()
        };
        if step.is_instance_of::<PyString>()
            && matches!(status.as_str(), "pending" | "inProgress" | "completed")
        {
            steps.append(row!(py,"step"=>prefix(&step,500)?,"status"=>status))?;
        }
    }
    Ok(steps)
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("CODEX_DIFF_MAX", DIFF_MAX)?;
    module.add("CODEX_FILES_MAX", FILES_MAX)?;
    module.add("CODEX_AGENTS_MAX", AGENTS_MAX)?;
    expose!(module, codex_patch, codex_children, codex_plan)
}
