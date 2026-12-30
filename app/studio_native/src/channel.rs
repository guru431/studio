//! Профиль телефона, ограничения ввода и восстановление карточек при переподключении.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySet, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

use crate::schema::{at, is};
use std::collections::BTreeSet;

#[pyfunction]
pub fn bridge_runtime<'py>(
    frame: &Dict<'py>,
    result: &Dict<'py>,
    engines: &Bound<'py, PyTuple>,
) -> PyResult<Dict<'py>> {
    let flag = |name| at(result, &[name]).is_some_and(|v| v.is_truthy().unwrap_or(false));
    let invalid = || PyValueError::new_err("hello");
    if flag("bridge_terminal")
        && (!flag("passive_requests")
            || !(is(result, &["platform"], "linux") || is(result, &["platform"], "android")))
    {
        return Err(invalid());
    }
    if is(result, &["platform"], "android") {
        if !is(frame, &["studio_runtime"], "android")
            || ![
                "android_v1",
                "studio",
                "agent_version",
                "has_pin",
                "pin_timeout",
                "passive_requests",
            ]
            .into_iter()
            .all(flag)
            || !at(result, &["claude_installed"])
                .is_some_and(|v| v.is(PyBool::new(frame.py(), false)))
            || [
                "models",
                "efforts",
                "projects_root",
                "project_sharing",
                "project_mirror",
                "terminal",
                "worktrees",
                "agent_update",
                "codex",
                "deepseek",
            ]
            .into_iter()
            .any(flag)
            || (flag("desktop_touch") && !flag("desktop"))
        {
            return Err(invalid());
        }
        for engine in engines {
            if result
                .get_item(engine)?
                .is_some_and(|v| v.is_truthy().unwrap_or(false))
            {
                return Err(invalid());
            }
        }
        result.set_item("studio_runtime", "android")?;
    } else if frame.contains("studio_runtime")?
        || flag("android_v1")
        || flag("desktop_touch")
        || flag("android_system")
        || flag("android_projects")
    {
        return Err(invalid());
    }
    Ok(result.clone())
}

#[pyfunction]
pub fn turn_answers<'py>(
    value: Option<&Dict<'py>>,
    maximum: usize,
    length: usize,
) -> PyResult<Option<Dict<'py>>> {
    let Some(value) = value else { return Ok(None) };
    let invalid = || PyValueError::new_err("answers");
    if value.len() > maximum {
        return Err(invalid());
    }
    for (key, answer) in value {
        if key.len()? > length {
            return Err(invalid());
        }
        if let Ok(parts) = answer.cast::<PyList>() {
            if parts.len() > 100 {
                return Err(invalid());
            }
            let mut left = length;
            for part in parts {
                left = left.checked_sub(part.len()?).ok_or_else(invalid)?;
            }
        } else if answer.len()? > length {
            return Err(invalid());
        }
    }
    Ok(Some(value.clone()))
}

#[pyfunction]
pub fn attachment_error(
    counts: &Value<'_>,
    images: usize,
    attachments: usize,
) -> PyResult<Option<String>> {
    let max_images = counts.get_item("images")?.extract::<usize>()?;
    let max_files = counts.get_item("attachments")?.extract::<usize>()?;
    Ok(if images > max_images {
        Some(format!("можно прикрепить до {max_images} изображений"))
    } else if images.saturating_add(attachments) > max_files {
        Some(format!("можно прикрепить до {max_files} файлов"))
    } else {
        None
    })
}

#[pyfunction]
pub fn completion_notice<'py>(
    item: &Dict<'py>,
    held: Option<&Dict<'py>>,
    question: bool,
) -> PyResult<(Option<Dict<'py>>, bool)> {
    let py = item.py();
    let status = item.as_any().get_item("status")?;
    let mut notify = true;
    let event = if question {
        let id = item.get_item("request_id")?;
        notify = !item
            .get_item("known")?
            .is_some_and(|v| v.is(PyBool::new(py, true)));
        if let Some(held) = held {
            if held.contains("check")? {
                held.del_item("check")?;
            }
            if !notify {
                let previous = held.as_any().get_item("request_id")?;
                if previous.is_none() || previous.eq(&id)? {
                    return Ok((None, false));
                }
            }
        }
        obj!(py,"k"=>"ask","kind"=>status,"request_id"=>id)
    } else {
        obj!(py,"k"=>"done","status"=>status)
    };
    let notice = obj!(py,"project"=>item.get_item("project")?,"chat"=>item.get_item("chat")?,
 "project_name"=>item.get_item("project_name")?,"e"=>event);
    Ok((Some(notice), notify))
}

#[pyfunction]
pub fn reminder_due<'py>(
    card: &Value<'py>,
    intervals: &Dict<'py>,
    muted: &Value<'py>,
    now: f64,
    maximum: usize,
) -> PyResult<Bound<'py, PySet>> {
    let due = PySet::empty(card.py())?;
    let sent = card.get_item("sent")?.cast_into::<PyDict>()?;
    let start = card.get_item("at")?.extract::<f64>()?;
    let seen = card.get_item("seen")?.extract::<f64>()?;
    for (digest, interval) in intervals {
        if !interval.is_truthy()? || muted.contains(&digest)? {
            continue;
        }
        let (times, last) = match sent.get_item(&digest)? {
            Some(v) => v.extract::<(usize, f64)>()?,
            None => (0, start),
        };
        if times < maximum && now - last.max(seen) >= interval.extract::<f64>()? {
            due.add(&digest)?;
            sent.set_item(digest, (times + 1, now))?;
        }
    }
    Ok(due)
}

#[pyfunction]
pub fn watching_chat(
    queues: &Value<'_>,
    user_id: &Value<'_>,
    project: &Value<'_>,
) -> PyResult<bool> {
    for q in queues.try_iter()? {
        let q = q?;
        if !user_id.is_none() && !user_id.eq(q.getattr("user_id")?)? {
            continue;
        }
        let pid = q.getattr("project")?;
        if project.is_none() || pid.is_none() || pid.eq(project)? {
            return Ok(true);
        }
    }
    Ok(false)
}

#[pyfunction]
pub fn chat_windows(
    queues: &Value<'_>,
    project: &Value<'_>,
    limit: usize,
) -> PyResult<Vec<String>> {
    let mut windows = BTreeSet::new();
    for q in queues.try_iter()? {
        let q = q?;
        let window = q.getattr("window")?;
        if window.is_truthy()? && project.eq(q.getattr("project")?)? {
            windows.insert(window.extract()?);
        }
    }
    Ok(windows.into_iter().take(limit).collect())
}
