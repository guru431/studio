//! Маршрутизация кадров и выбор наблюдателей, просроченных карточек и непрочитанных завершений.
use crate::{
    events::{bridge_event, event_place, event_words},
    schema::{at, is},
    wire::frame_within_budget,
};
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySet};

type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(agent_welcome, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_frame_json, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_frame_kind, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_event_done, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_event_targets, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_watchers, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_unsubscribe, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_close_targets, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_push_body, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_reminders, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_prune_cards, m)?)?;
    m.add_function(wrap_pyfunction!(bridge_unread, m)?)?;
    Ok(())
}

fn flag(hello: &Value<'_>, key: &str) -> bool {
    at(hello, &[key]).is_some_and(|v| v.is_truthy().unwrap_or(false))
}

#[pyfunction]
pub(super) fn agent_welcome<'py>(
    aid: i64,
    name: &Value<'py>,
    login: &Value<'py>,
    hello: &Dict<'py>,
    apk: &Value<'py>,
    version: &Value<'py>,
    info: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let welcome = obj!(hello.py(),"t"=>"welcome","agent_id"=>aid,"name"=>name,"login"=>login);
    if flag(hello, "android_v1") {
        welcome.set_item("android_v1", true)?;
        welcome.set_item("android_release", apk)?;
    }
    welcome.set_item("studio_version", version)?;
    for key in [
        "completions",
        "pending_asks",
        "open_asks",
        "completion_turn",
    ] {
        welcome.set_item(key, true)?;
    }
    if hello.contains("studio_install")? {
        welcome.set_item("studio_info", info)?;
    }
    Ok(welcome)
}

#[pyfunction]
pub(super) fn bridge_frame_json<'py>(text: &Value<'py>, maximum: usize) -> PyResult<Dict<'py>> {
    let py = text.py();
    let bad = || PyValueError::new_err("json");
    if !frame_within_budget(text.extract::<&str>()?, maximum) {
        return Err(PyValueError::new_err("frame"));
    }
    let loads = || crate::agent_json::json_decode(text);
    let frame = if text.len()? >= 65536 {
        let options = obj!(py,"cache_strings"=>false);
        match py
            .import("pydantic_core")?
            .call_method("from_json", (text,), Some(&options))
        {
            // Старый мост может прислать одиночный суррогат в имени файла Windows.
            Err(e) if e.is_instance_of::<PyValueError>(py) => loads(),
            result => result,
        }
    } else {
        loads()
    };
    match frame {
        Ok(value) => value.cast_into::<PyDict>().map_err(|_| bad()),
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py) =>
        {
            Err(bad())
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub(super) fn bridge_frame_kind(
    frame: &Dict<'_>,
    hello: &Dict<'_>,
) -> PyResult<Option<&'static str>> {
    let kind = frame.get_item("t")?;
    let installed = hello.contains("studio_install")?;
    Ok(match kind.as_ref().and_then(|v| v.extract::<&str>().ok()) {
        Some("res") => Some("res"),
        Some("ev") => Some("ev"),
        Some("studio_check") if installed => {
            let valid = frame.get_item("id")?.is_some_and(|v| {
                v.extract::<&str>().is_ok_and(|s| {
                    (1..=64).contains(&s.len())
                        && s.bytes()
                            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
                })
            });
            valid.then_some("studio_check")
        }
        Some("studio_status") if installed && !flag(hello, "android_v1") => {
            let state = frame.get_item("state")?;
            if let Some(s @ ("installing" | "ready" | "error")) =
                state.as_ref().and_then(|v| v.extract::<&str>().ok())
            {
                hello.set_item("studio_install", s)?;
                hello.set_item("studio", s == "ready")?;
                Some("studio_status")
            } else {
                None
            }
        }
        Some("studio_api")
            if at(hello, &["studio"]).is_some_and(|v| v.is(PyBool::new(hello.py(), true))) =>
        {
            Some("studio_api")
        }
        Some("completions") if flag(hello, "completions") => Some("completions"),
        _ => return Err(PyValueError::new_err("t")),
    })
}

#[pyfunction]
pub(super) fn bridge_event_done(frame: &Value<'_>, kinds: &Value<'_>) -> Option<bool> {
    bridge_event(frame, kinds).then(|| {
        is(frame, &["e", "k"], "done")
            && at(frame, &["e", "status"])
                .is_some_and(|v| matches!(v.extract::<&str>(), Ok("done" | "stopped" | "error")))
    })
}

#[pyfunction]
pub(super) fn bridge_event_targets<'py>(
    watchers: &Dict<'py>,
    aid: i64,
    frame: &Dict<'py>,
    attention: &Value<'py>,
) -> PyResult<(Dict<'py>, List<'py>)> {
    let out = if !attention.is_none() {
        let out = frame.copy()?;
        let event = frame
            .as_any()
            .get_item("e")?
            .cast_into::<PyDict>()?
            .copy()?;
        event.set_item("attention", attention)?;
        out.set_item("e", event)?;
        out
    } else {
        frame.clone()
    };
    let queues = PyList::empty(frame.py());
    let project = frame.as_any().get_item("project")?;
    if let Some(subscribed) = watchers.get_item((aid, frame.as_any().get_item("chat")?))? {
        for q in subscribed.try_iter()? {
            let q = q?;
            let scope = q.getattr("project")?;
            if scope.is_none() || scope.eq(&project)? {
                queues.append(q)?;
            }
        }
    }
    Ok((out, queues))
}

#[pyfunction]
pub(super) fn bridge_watchers<'py>(watchers: &Dict<'py>, aid: i64) -> PyResult<List<'py>> {
    let out = PyList::empty(watchers.py());
    for (key, queues) in watchers {
        if key.get_item(0)?.eq(aid)? {
            out.call_method1("extend", (queues,))?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn bridge_unsubscribe<'py>(
    watchers: &Dict<'py>,
    session: &Value<'py>,
) -> PyResult<List<'py>> {
    let closed = PyList::empty(watchers.py());
    let mut empty = Vec::new();
    for (key, queues) in watchers {
        let queues = queues.cast::<PySet>()?;
        let start = closed.len();
        for queue in queues {
            if queue.getattr("session")?.eq(session)? {
                closed.append(queue)?;
            }
        }
        for i in start..closed.len() {
            queues.discard(closed.get_item(i)?)?;
        }
        if queues.is_empty() {
            empty.push(key);
        }
    }
    for key in empty {
        watchers.del_item(key)?;
    }
    Ok(closed)
}

#[pyfunction]
pub(super) fn bridge_close_targets<'py>(
    links: &Dict<'py>,
    uid: i64,
    session: &Value<'py>,
    computers: bool,
) -> PyResult<List<'py>> {
    let out = PyList::empty(links.py());
    for (_, link) in links {
        if link.getattr("user_id")?.eq(uid)?
            && (computers || flag(&link.getattr("hello")?, "desktop"))
        {
            let kind = if computers { "close" } else { "desktop_close" };
            out.append((link, obj!(links.py(),"t"=>kind,"session"=>session)))?;
        }
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn bridge_push_body<'py>(
    frame: &Value<'py>,
    name: &str,
    android: bool,
    ask: &Dict<'py>,
    done: &Dict<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let Some(words) = event_words(&frame.get_item("e")?, ask, done)? else {
        return Ok(None);
    };
    if !words.is_truthy()? {
        return Ok(None);
    }
    let place = event_place(
        name,
        android,
        &frame.call_method1("get", ("project_name",))?,
    );
    let out = PyDict::new(frame.py());
    for (lang, text) in words.cast::<PyDict>()? {
        out.set_item(lang, format!("{place}: {}", text.extract::<&str>()?))?;
    }
    Ok(Some(out))
}

#[pyfunction]
pub(super) fn bridge_reminders<'py>(
    cards: &Dict<'py>,
    links: &Dict<'py>,
    now: f64,
    timeout: f64,
) -> PyResult<List<'py>> {
    let active = PyList::empty(cards.py());
    let mut expired = Vec::new();
    for (key, card) in cards {
        let Some(link) = links.get_item(key.get_item(0)?)?.filter(|v| !v.is_none()) else {
            continue;
        };
        if let Some(start) = at(&card, &["check"]) {
            if now - start.extract::<f64>()? >= timeout {
                expired.push(key);
            }
        } else {
            active.append((key, card, link))?;
        }
    }
    for key in expired {
        cards.del_item(key)?;
    }
    Ok(active)
}

#[pyfunction]
pub(super) fn bridge_prune_cards(
    cards: &Dict<'_>,
    aid: i64,
    hello: &Dict<'_>,
    received: usize,
    maximum: usize,
) -> PyResult<()> {
    if received >= maximum
        || !at(hello, &["open_asks"]).is_some_and(|v| v.is(PyBool::new(hello.py(), true)))
    {
        return Ok(());
    }
    let mut stale = Vec::new();
    for (key, card) in cards {
        if key.get_item(0)?.eq(aid)? && card.contains("check")? {
            stale.push(key);
        }
    }
    for key in stale {
        cards.del_item(key)?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn bridge_unread<'py>(
    rows: &List<'py>,
    since: Option<&Dict<'py>>,
) -> PyResult<List<'py>> {
    let Some(since) = since else {
        return Ok(rows.clone());
    };
    let out = PyList::empty(rows.py());
    for row in rows {
        if let Some(granted) = since.get_item(row.get_item("project")?)? {
            if row.get_item("finished")?.ge(granted)? {
                out.append(row)?;
            }
        }
    }
    Ok(out)
}
