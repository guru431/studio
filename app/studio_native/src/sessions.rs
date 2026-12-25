//! Сеансы компьютера, черновики Studio и активность проектов.
use crate::computers::{flag, number, text};
use crate::events::{chat_id, scope};
use crate::schema::{at, is, items};
use crate::workspace::event_time;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice, PyString};
use std::collections::HashSet;
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

fn truth(v: &Value<'_>, k: &str) -> bool {
    at(v, &[k]).is_some_and(|v| v.is_truthy().unwrap_or(false))
}

#[pyfunction]
pub fn agent_chats<'py>(
    data: &Value<'py>,
    marks: &Dict<'py>,
    pid: &str,
    studio: bool,
    access: &Value<'py>,
) -> PyResult<(Dict<'py>, List<'py>)> {
    let py = data.py();
    let raw = at(data, &["items"]);
    let complete = raw.as_ref().is_some_and(|r| r.is_instance_of::<PyList>())
        && at(data, &["complete"]).and_then(|v| v.extract::<bool>().ok()) != Some(false);
    let mut seen = HashSet::new();
    let drafts = PyList::empty(py);
    let mut rows = Vec::new();
    for row in items(raw) {
        let Some(id) = at(&row, &["chat"]).filter(chat_id) else {
            continue;
        };
        let chat = id.extract::<&str>()?;
        if seen.contains(chat) {
            continue;
        }
        let engine =
            at(&row, &["engine"]).unwrap_or_else(|| PyString::new(py, "claude").into_any());
        if !engine.is_instance_of::<PyString>() || !access.contains(&engine)? {
            continue;
        }
        let (engine, state, local) = if let Some(mark) = marks.get_item(chat)? {
            let engine = mark.get_item("engine")?;
            if !studio && engine.eq("studio")? {
                continue;
            }
            if mark.get_item("new_draft")?.is_truthy()? {
                drafts.append(chat)?;
            }
            (
                engine,
                mark.get_item("state")?,
                mark.get_item("origin")?.eq("studio")?,
            )
        } else {
            (engine, PyString::new(py, "open").into_any(), false)
        };
        seen.insert(chat.to_owned());
        let running = truth(&row, "running");
        let out = obj!(py, "chat" => chat, "engine" => engine,
            "title" => at(&row, &["title"]).filter(|v|v.is_instance_of::<PyString>()),
            "created" => at(&row, &["created"]).as_ref().and_then(event_time),
            "modified" => at(&row, &["modified"]).as_ref().and_then(event_time),
            "origin" => if local||is(&row, &["tag"],"studio"){"studio" } else { "other" }, "state" => state,
            "running" => running, "asking" => truth(&row,"asking"));
        if running && flag(&row, "queue_paused") {
            out.set_item("queue_paused", true)?;
        }
        rows.push(out);
    }
    for (chat, mark) in marks.iter() {
        if seen.contains(chat.extract::<&str>()?)
            || !mark.get_item("project")?.eq(pid)?
            || !mark.get_item("state")?.eq("open")?
        {
            continue;
        }
        let engine = mark.get_item("engine")?;
        if !studio && engine.eq("studio")? {
            continue;
        }
        let out = obj!(py, "chat" => chat, "engine" => engine, "title" => py.None(),
            "created" => mark.get_item("created")?,
            "modified" => mark.get_item("updated")?, "origin" => mark.get_item("origin")?,
            "state" => "open", "running" => false, "asking" => false);
        out.set_item(
            if complete && mark.get_item("new_draft")?.is_truthy()? {
                "empty"
            } else {
                "unknown"
            },
            true,
        )?;
        rows.push(out);
    }
    let mut sorted: Vec<_> = rows
        .into_iter()
        .map(|row| {
            let stamp = at(&row, &["modified"])
                .and_then(|v| v.extract::<f64>().ok())
                .unwrap_or_default();
            (is(&row, &["state"], "closed"), stamp, row)
        })
        .collect();
    sorted.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| b.1.total_cmp(&a.1)));
    let out = obj!(py, "items" => PyList::new(py, sorted.into_iter().map(|(_, _, row)|row))?);
    if !complete {
        out.set_item("complete", false)?;
    }
    Ok((out, drafts))
}

#[pyfunction]
pub fn agent_activity<'py>(
    data: &Value<'py>,
    hello: &Value<'py>,
    deepseek: &Value<'py>,
    opencode: &Value<'py>,
    unread: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = data.py();
    let out = PyDict::new(py);
    for row in items(at(data, &["items"])) {
        if !scope(&row) || !(truth(&row, "running") || truth(&row, "asking")) {
            continue;
        }
        let clean = row.cast::<PyDict>()?.copy()?;
        let engine = text(&row, "engine").unwrap_or_default();
        let pattern = if engine == "deepseek" {
            deepseek
        } else {
            opencode
        };
        if let Some(model) = clean.get_item("model")? {
            clean.del_item("model")?;
            if model.is_instance_of::<PyString>()
                && pattern.call_method1("fullmatch", (&model,))?.is_truthy()?
            {
                let mut label = model.clone();
                if matches!(engine.as_str(), "deepseek" | "antigravity" | "pi") {
                    for entry in items(at(hello, &[&engine, "models"])) {
                        if entry.get_item("id")?.eq(&model)? {
                            label = entry.get_item("label")?;
                            break;
                        }
                    }
                }
                clean.set_item("model", label)?;
            }
        }
        let count = number(&row, "queue_count").is_some_and(|n| (1..=20).contains(&n));
        let remaining = at(&row, &["queue_remaining"])
            .as_ref()
            .and_then(event_time)
            .and_then(|v| v.extract::<f64>().ok())
            .is_some_and(|t| (0.0..=3600.).contains(&t));
        for (k, ok) in [
            ("queue_paused", flag(&row, "queue_paused")),
            ("queue_count", count),
            ("queue_remaining", remaining),
        ] {
            if !ok && clean.contains(k)? {
                clean.del_item(k)?;
            }
        }
        clean.set_item("running", true)?;
        clean.set_item("title", py.None())?;
        out.set_item(row.get_item("chat")?, clean)?;
    }
    for row in unread.try_iter()? {
        let row = row?;
        let chat = row.get_item("chat")?;
        let item = match out.get_item(&chat)? {
            Some(found) => found.cast_into::<PyDict>()?,
            None => {
                let new = obj!(py, "project" => row.get_item("project")?, "chat" => &chat,
                    "running" => false, "asking" => false, "engine" => "claude",
                    "title" => py.None());
                out.set_item(&chat, &new)?;
                new
            }
        };
        item.set_item("unread", true)?;
        item.set_item("attention", row.get_item("revision")?)?;
        item.set_item("finished", row.get_item("finished")?)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn activity_titles(
    items: &Dict<'_>,
    project: &str,
    rows: &Value<'_>,
    access: &Value<'_>,
) -> PyResult<()> {
    let slice = PySlice::new(items.py(), 0, 500, 1);
    for row in rows.try_iter()? {
        let row = row?;
        let Some(chat) = text(&row, "chat") else {
            continue;
        };
        let Some(item) = items.get_item(chat)? else {
            continue;
        };
        if !item.get_item("project")?.eq(project)? {
            continue;
        }
        let title = at(&row, &["title"])
            .filter(|v| v.is_instance_of::<PyString>())
            .map(|s| s.get_item(&slice))
            .transpose()?;
        item.set_item("title", title)?;
        if !item.get_item("running")?.is_truthy()? {
            if let Some(engine) =
                text(&row, "engine").filter(|s| access.contains(s).unwrap_or(false))
            {
                item.set_item("engine", engine)?;
            }
        }
    }
    Ok(())
}
