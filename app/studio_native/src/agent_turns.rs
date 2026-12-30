//! Параметры хода и повторной отправки. Отказ возвращает запись, пока её не сменил другой ход.
use crate::{
    computers::agent_hits,
    device_catalog::hex_id,
    schema::{at, is, items, string},
};
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PyString};
use sha2::{Digest, Sha256};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(agent_actions, m)?)?;
    m.add_function(wrap_pyfunction!(agent_search_page, m)?)?;
    m.add_function(wrap_pyfunction!(chat_quota, m)?)?;
    m.add_function(wrap_pyfunction!(studio_session, m)?)?;
    m.add_function(wrap_pyfunction!(recovered_ids, m)?)?;
    m.add_function(wrap_pyfunction!(agent_turn_request, m)?)?;
    m.add_function(wrap_pyfunction!(reserve_turn, m)?)?;
    m.add_function(wrap_pyfunction!(restore_turn, m)?)?;
    m.add_function(wrap_pyfunction!(sync_intent, m)?)?;
    Ok(())
}

#[pyfunction]
fn agent_actions<'py>(
    saved: &Value<'py>,
    defaults: &Value<'py>,
    legacy: &Value<'py>,
) -> PyResult<Value<'py>> {
    if saved.is_none() {
        return Ok(defaults.clone());
    }
    let py = saved.py();
    let result = match crate::agent_json::json_decode(saved) {
        Ok(v) => v,
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyRecursionError>(py) =>
        {
            return Ok(defaults.clone());
        }
        Err(e) => return Err(e),
    };
    let Ok(actions) = result.cast::<PyList>() else {
        return Ok(defaults.clone());
    };
    let out = PyList::empty(py);
    for action in actions {
        if !["title", "text"]
            .into_iter()
            .all(|k| at(&action, &[k]).is_some_and(|s| s.is_instance_of::<PyString>()))
        {
            return Ok(defaults.clone());
        }
        if !action.eq(legacy)? {
            out.append(action)?;
        }
    }
    Ok(out.into_any())
}

#[pyfunction]
pub(super) fn agent_search_page<'py>(
    agent: &Value<'py>,
    data: Option<&Dict<'py>>,
    status: &Value<'py>,
    engines: &Dict<'py>,
) -> PyResult<Dict<'py>> {
    let py = agent.py();
    let result = obj!(py,"aid"=>agent.get_item("id")?,"name"=>agent.get_item("name")?);
    if let Some(data) = data {
        result.set_item("items", agent_hits(data, false, engines)?)?;
        result.set_item(
            "complete",
            at(data, &["complete"]).is_some_and(|v| v.is(PyBool::new(py, true))),
        )?;
        result.set_item("state", "ok")?;
    } else {
        let state = match status.extract::<&str>() {
            Ok(s @ ("offline" | "unsupported")) => s.to_owned(),
            _ => at(status, &["code"])
                .and_then(string)
                .filter(|s| matches!(s.as_str(), "closed" | "offline" | "timeout" | "busy"))
                .unwrap_or_else(|| "error".into()),
        };
        result.set_item("items", PyList::empty(py))?;
        result.set_item("complete", false)?;
        result.set_item("state", state)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn chat_quota(recent: &Value<'_>, now: f64, maximum: usize) -> PyResult<bool> {
    while recent.is_truthy()? && now - recent.get_item(0)?.extract::<f64>()? >= 60.0 {
        recent.call_method0("popleft")?;
    }
    Ok(recent.len()? < maximum)
}

#[pyfunction]
pub(super) fn studio_session(listed: &Value<'_>, chat: &str) -> bool {
    items(Some(listed.clone())).any(|v| is(&v, &["chat"], chat) && is(&v, &["tag"], "studio"))
}

#[pyfunction]
pub(super) fn recovered_ids(items: &Bound<'_, PyList>) -> bool {
    items.iter().all(|v| hex_id(&v, 16))
}

fn receipt(key: &Value<'_>) -> PyResult<String> {
    // Квитанции прежних версий включают пробелы разделителей стандартного JSON.
    let json = crate::agent_json::default_json(key)?;
    Ok(crate::digests::hex(
        Sha256::digest(json.extract::<&str>()?.as_bytes()).into(),
    ))
}

#[pyfunction]
pub(super) fn agent_turn_request<'py>(
    op: &str,
    body: &Value<'py>,
    settings: &Dict<'py>,
    hello: &Value<'py>,
    key: &Value<'py>,
    images: &Value<'py>,
    attachments: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let flag = |name| at(hello, &[name]).is_some_and(|v| v.is_truthy().unwrap_or(false));
    let android = flag("android_v1");
    if android && !key.is_truthy()? {
        return Err(PyValueError::new_err(
            "Для телефона нужен идентификатор отправки",
        ));
    }
    let args = obj!(body.py(),"text"=>body.getattr("text")?);
    if op == "steer" {
        if key.is_truthy()? && flag("steer_receipts") {
            args.set_item("receipt", receipt(key)?)?;
        }
        if body.getattr("mode")?.eq("queue")? {
            args.set_item("mode", "queue")?;
        }
    } else {
        args.set_item("model", body.getattr("model")?)?;
        args.set_item("effort", body.getattr("effort")?)?;
        for (k, v) in settings {
            args.set_item(k, v)?;
        }
        if android {
            args.set_item("turn_receipt", receipt(key)?)?;
        }
        let replace = body.getattr("replace_message_id")?;
        if replace.is_truthy()? {
            args.set_item("replace_message_id", replace)?;
        }
        let access = body.getattr("access")?;
        if !access.is_none() {
            args.set_item("access", access)?;
        }
    }
    if attachments.is_truthy()? {
        args.set_item("attachments", attachments)?;
    }
    if images.is_truthy()? {
        args.set_item("images", images)?;
    }
    Ok(args)
}

#[pyfunction]
pub(super) fn reserve_turn<'py>(
    records: &Dict<'py>,
    key: &Value<'py>,
    mine: &Value<'py>,
    maximum: usize,
) -> PyResult<Value<'py>> {
    let previous = records.call_method1("pop", (key, records.py().None()))?;
    records.set_item(key, mine)?;
    while records.len() > maximum {
        let oldest = records.as_any().try_iter()?.next().transpose()?;
        if let Some(oldest) = oldest {
            records.del_item(oldest)?;
        } else {
            break;
        }
    }
    Ok(previous)
}

#[pyfunction]
pub(super) fn restore_turn(
    records: &Dict<'_>,
    key: &Value<'_>,
    mine: &Value<'_>,
    previous: &Value<'_>,
) -> PyResult<()> {
    if records.get_item(key)?.is_some_and(|held| held.is(mine)) {
        records.del_item(key)?;
        if !previous.is_none() {
            records.set_item(key, previous)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn sync_intent<'py>(
    records: &Dict<'py>,
    kind: &Value<'py>,
    aid: &Value<'py>,
    frame: &Value<'py>,
    recovered: bool,
) -> PyResult<Option<Value<'py>>> {
    let project = frame.get_item("project")?;
    let key = (aid, &project, frame.get_item("chat")?);
    let Some(intent) = records.get_item(&key)? else {
        return Ok(None);
    };
    if !intent.is_instance(kind)? || !intent.getattr("project")?.eq(&project)? {
        return Ok(None);
    }
    let turn = frame.call_method1("get", ("turn",))?;
    let expected = intent.getattr("turn")?;
    if recovered {
        if !turn.is_truthy()? || !expected.eq(&turn)? {
            return Ok(None);
        }
    } else if turn.is_truthy()? && expected.is_truthy()? && !expected.eq(&turn)? {
        return Ok(None);
    }
    records.del_item(key)?;
    if is(frame, &["e", "status"], "done") {
        Ok(Some(intent.getattr("request")?))
    } else {
        Ok(None)
    }
}
