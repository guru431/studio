//! Страницы диалога, вложения, сжатие истории и продолжение хода.
use crate::context::estimate_tokens;
use crate::text::{lines, space, trim};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySet, PyString};
use std::collections::HashSet;

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn conversation_title(text: &str, limit: usize) -> Option<String> {
    let title = trim(lines(trim(text)).next()?)
        .chars()
        .take(limit)
        .collect::<String>();
    (!title.is_empty()).then(|| title.trim_end_matches(space).to_owned())
}

#[pyfunction]
pub fn edited_files<'py>(
    original: &List<'py>,
    removed: HashSet<String>,
) -> PyResult<Option<List<'py>>> {
    let out = PyList::empty(original.py());
    let mut matched = HashSet::new();
    for row in original {
        let id = row.get_item("id")?.extract::<String>()?;
        if removed.contains(&id) {
            matched.insert(id);
        } else {
            out.append(row)?;
        }
    }
    Ok((matched.len() == removed.len()).then_some(out))
}

type Page<'py> = (List<'py>, Option<Value<'py>>);

#[pyfunction]
pub fn conversation_page<'py>(
    rows: &Value<'py>,
    limit: usize,
    since: &Value<'py>,
) -> PyResult<Page<'py>> {
    let mut pending = !since.is_none();
    let mut count = 0;
    let mut cursor = None;
    let out = PyList::empty(rows.py());
    let mut rows = rows.try_iter()?;
    while let Some(row) = rows.next() {
        let row = row?;
        out.append(&row)?;
        if !row.get_item("unchosen")?.is_truthy()? {
            count += 1;
        }
        if pending && row.get_item("id")?.eq(since)? {
            pending = false;
        }
        if !pending && count >= limit && row.get_item("role")?.eq("user")? {
            if rows.next().transpose()?.is_some() {
                cursor = Some(row.get_item("id")?)
            }
            break;
        }
    }
    out.reverse()?;
    Ok((out, cursor))
}

#[pyfunction]
pub fn scan_groups<'py>(
    rows: &Value<'py>,
    running: &Value<'py>,
) -> PyResult<(Dict<'py>, Bound<'py, PySet>)> {
    let scans = PyDict::new(rows.py());
    let rescan = PySet::empty(rows.py())?;
    for row in rows.try_iter()? {
        let row = row?;
        let aid = row.get_item("attachment_id")?;
        if running.contains(row.get_item("state")?)? {
            if !scans.contains(&aid)? {
                scans.set_item(&aid, PyList::empty(rows.py()))?;
                rescan.discard(&aid)?;
            }
            scans
                .get_item(&aid)?
                .unwrap()
                .cast::<PyList>()?
                .append(row.get_item("id")?)?;
        } else if row.get_item("unread")?.is_truthy()? && !scans.contains(&aid)? {
            rescan.add(aid)?;
        }
    }
    Ok((scans, rescan))
}

#[pyfunction]
pub fn attachment_view<'py>(
    a: &Value<'py>,
    pending: &Value<'py>,
    rescan: bool,
    excerpts: bool,
    exists: bool,
) -> PyResult<Dict<'py>> {
    let py = a.py();
    let out = PyDict::new(py);
    for field in ["id", "kind", "name", "media_id", "chars"] {
        out.set_item(field, a.get_item(field)?)?;
    }
    if a.get_item("kind")?.eq("document")?
        && a.get_item("text")?.is_none()
        && pending.is_truthy()?
    {
        out.set_item("ocr", obj!(py, "id" => pending.get_item(0)?))?;
    }
    if rescan {
        out.set_item("rescan", true)?;
    }
    if excerpts {
        out.set_item("excerpts", true)?;
    }
    let transcript = a.get_item("source_transcript_id")?;
    if !transcript.is_none() {
        out.set_item(
            "source",
            obj!(py, "transcript_id" => transcript, "exists" => exists),
        )?;
    }
    Ok(out)
}

#[pyfunction]
pub fn attachment_views<'py>(
    rows: &List<'py>,
    scans: &Dict<'py>,
    sources: &Value<'py>,
    rescan: &Value<'py>,
    excerpts: &Value<'py>,
    protected: bool,
    preview_kind: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let views = PyDict::new(rows.py());
    for row in rows {
        let aid = row.get_item("id")?;
        let pending = scans
            .get_item(&aid)?
            .unwrap_or_else(|| rows.py().None().into_bound(rows.py()));
        let exists = sources.contains(row.get_item("source_transcript_id")?)?;
        let view = attachment_view(
            &row,
            &pending,
            rescan.contains(&aid)?,
            excerpts.contains(&aid)?,
            exists,
        )?;
        if row.get_item("message_role")?.eq("assistant")? && row.get_item("mime")?.is_truthy()? {
            if row.get_item("artifact_name")?.is_truthy()? {
                view.set_item("saved_to_project", true)?;
            }
            let kind = preview_kind.call1((row.get_item("name")?, row.get_item("mime")?))?;
            if kind.is_truthy()? && !(protected && (kind.eq("html")? || kind.eq("svg")?)) {
                view.set_item("preview_kind", kind)?;
            }
        }
        views.set_item(aid, view)?;
    }
    Ok(views)
}

#[pyfunction]
pub fn summary_boundary(
    request: &List<'_>,
    end: usize,
    ratio: f64,
    target: i64,
    overhead: usize,
    skill_of: &Value<'_>,
) -> PyResult<Option<usize>> {
    boundary_for(request, end, ratio, target, overhead, |i| {
        skill_of.call1((i,))
    })
}

pub(super) fn boundary_for<'py>(
    request: &List<'py>,
    end: usize,
    ratio: f64,
    target: i64,
    overhead: usize,
    skill_of: impl Fn(usize) -> PyResult<Value<'py>>,
) -> PyResult<Option<usize>> {
    let py = request.py();
    let mut boundary = None;
    let mut remaining = estimate_tokens(py, &request.get_slice(end, request.len()), ratio)?;
    for i in (2..=end).rev() {
        let cost = remaining + overhead;
        if cost as i64 > target {
            break;
        }
        if request.get_item(i)?.get_item("role")?.eq("user")? {
            let skill = skill_of(i)?;
            let tokens = if skill.is_none() {
                0
            } else {
                let content = obj!(py, "content" => skill.get_item(1)?);
                estimate_tokens(py, PyList::new(py, [content])?.as_any(), ratio)?
            };
            if (cost + tokens) as i64 <= target {
                boundary = Some(i);
            }
        }
        remaining += estimate_tokens(py, &request.get_slice(i - 1, i), ratio)?;
    }
    Ok(boundary)
}

#[pyfunction]
pub fn summary_candidate(text: &str, previous: &str, chunk: &str, limit: usize) -> Option<String> {
    let candidate = trim(text);
    if candidate.is_empty() {
        return None;
    }
    if candidate.chars().count() < previous.chars().count()
        && chunk
            .trim_end_matches(space)
            .strip_suffix(candidate)
            .is_some_and(|s| s.ends_with("\n\nassistant: "))
    {
        return Some(String::new());
    }
    Some(candidate.chars().take(limit).collect())
}

#[pyfunction]
pub fn resumed_calls<'py>(resume: &Dict<'py>, available: &Dict<'py>) -> PyResult<List<'py>> {
    let py = resume.py();
    let names = PyDict::new(py);
    for (name, spec) in available {
        names.set_item((spec.get_item(0)?.getattr("sid")?, spec.get_item(1)?), name)?;
    }
    let out = PyList::empty(py);
    let targets = resume.as_any().get_item("targets")?.cast_into::<PyDict>()?;
    let first = resume.as_any().get_item("call")?;
    let rest = resume.as_any().get_item("rest")?;
    for raw in std::iter::once(Ok(first)).chain(rest.try_iter()?) {
        let raw = raw?;
        let mut name = raw.get_item("name")?;
        let mut gone = None;
        if let Some(target) = targets.get_item(&name)?.filter(|t| !t.is_none()) {
            let tool = target.get_item(1)?;
            if let Some(found) = names.get_item((target.get_item(0)?, &tool))? {
                name = found;
            } else {
                gone = Some((target.get_item(2)?, tool));
            }
        }
        out.append((raw.get_item("id")?, name, raw.get_item("arguments")?, gone))?;
    }
    Ok(out)
}

#[pyfunction]
pub fn tool_message<'py>(
    calls: &List<'py>,
    text: &Value<'py>,
    count: usize,
    args_of: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = calls.py();
    let tools = PyList::empty(py);
    for (n, call) in calls.iter().enumerate() {
        if !call.getattr("id")?.is_truthy()? {
            call.setattr("id", format!("call_{count}_{n}"))?;
        }
        let mut arguments = call.getattr("arguments")?;
        if args_of.call1((&arguments,))?.is_none() {
            arguments = PyString::new(py, "{}").into_any();
        }
        let function = obj!(py, "name" => call.getattr("name")?, "arguments" => arguments);
        tools.append(
            obj!(py, "type" => "function", "id" => call.getattr("id")?, "function" => function),
        )?;
    }
    Ok(
        obj!(py, "role" => "assistant", "content" => text.is_truthy()?.then_some(text), "tool_calls" => tools),
    )
}

#[pyfunction]
pub fn memory_entry(text: &str, maximum: usize) -> Option<String> {
    let text = text
        .split(space)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    (1..=maximum)
        .contains(&text.chars().count())
        .then_some(text)
}

#[pyfunction]
pub fn memory_target(ids: Vec<String>, handle: &Value<'_>) -> Option<String> {
    let normalized = trim(handle.extract::<&str>().ok()?).to_lowercase();
    let key = normalized
        .strip_prefix('[')
        .and_then(|s| s.strip_suffix(']'))
        .map_or(normalized.as_str(), trim);
    if key.chars().count() < 6 {
        return None;
    }
    let mut found = ids.into_iter().filter(|id| id.starts_with(key));
    let first = found.next()?;
    found.next().is_none().then_some(first)
}

type Query<'py> = (Value<'py>, Option<Value<'py>>, bool);

#[pyfunction]
pub fn knowledge_arguments<'py>(args: &Dict<'py>, limit: usize) -> PyResult<Option<Query<'py>>> {
    let Some(query) = args
        .get_item("query")?
        .filter(|v| v.is_instance_of::<PyString>())
    else {
        return Ok(None);
    };
    let stripped = query.call_method0("strip")?;
    if !stripped.is_truthy()? || query.len()? > limit {
        return Ok(None);
    }
    let ids = args.get_item("kb_ids")?;
    let filtered = args.len() > if ids.is_some() { 2 } else { 1 };
    if let Some(values) = ids.as_ref().filter(|v| !v.is_none()) {
        let Ok(items) = values.cast::<PyList>() else {
            return Ok(None);
        };
        if items.len() > 16 || items.iter().any(|v| !v.is_instance_of::<PyString>()) {
            return Ok(None);
        }
    }
    Ok(Some((stripped, ids, filtered)))
}
