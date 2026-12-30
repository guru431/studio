//! Ответы входа и сессий Open WebUI, статусы канала и маршрутизация событий.
use crate::owui_flow::owui_version;
use crate::schema::{at, is};
use crate::text::space;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyList, PySet, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(crate) fn owui_label(text: &str) -> String {
    text.split(space)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

#[pyfunction]
pub(super) fn owui_base(url: &Value<'_>, ports: &Value<'_>) -> PyResult<Option<String>> {
    let scheme = url.getattr("scheme")?.extract::<String>()?;
    if !ports.contains(&scheme)? || !url.getattr("host")?.is_truthy()? {
        return Ok(None);
    }
    let netloc = url
        .getattr("netloc")?
        .call_method1("decode", ("ascii",))?
        .extract::<String>()?;
    let path = url.getattr("path")?.extract::<String>()?;
    Ok(Some(format!(
        "{scheme}://{netloc}{}",
        path.trim_end_matches('/')
    )))
}

#[pyfunction]
pub(super) fn owui_host(url: &Value<'_>, ports: &Value<'_>) -> PyResult<String> {
    let mut host = url.getattr("host")?.extract::<String>()?;
    if host.contains(':') {
        host = format!("[{host}]");
    }
    let mut port = url.getattr("port")?;
    if !port.is_truthy()? {
        port = ports.get_item(url.getattr("scheme")?)?;
    }
    Ok(format!("{host}:{port}"))
}

#[pyfunction]
pub(super) fn owui_id_valid(value: &Value<'_>, path: bool, upload: bool) -> bool {
    let Ok(s) = value.extract::<&str>() else {
        return false;
    };
    (1..=128).contains(&s.len())
        && s.bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"_.:-".contains(&c))
        && (!path || !s.trim_matches('.').is_empty())
        && (!upload || !s.eq_ignore_ascii_case("all"))
}

#[pyfunction]
pub(super) fn owui_fingerprint(value: &Value<'_>) -> String {
    value
        .cast::<PyString>()
        .map(|s| {
            s.to_string_lossy()
                .bytes()
                .filter(u8::is_ascii_hexdigit)
                .map(|b| b.to_ascii_lowercase() as char)
                .collect()
        })
        .unwrap_or_default()
}

#[pyfunction]
fn owui_cert_error(error: &Value<'_>, certificate_error: &Value<'_>) -> PyResult<bool> {
    let mut current = error.clone();
    for _ in 0..8 {
        if current.is_none() {
            return Ok(false);
        }
        if current.is_instance(certificate_error)? {
            return Ok(true);
        }
        let cause = current.getattr("__cause__")?;
        current = if cause.is_truthy()? {
            cause
        } else {
            current.getattr("__context__")?
        };
    }
    Ok(false)
}

#[pyfunction]
pub(super) fn owui_server<'py>(
    status: i32,
    body: &Dict<'py>,
    minimum: (u64, u64),
) -> PyResult<(bool, Value<'py>)> {
    let py = body.py();
    if let Some(version) = body
        .get_item("version")?
        .filter(|v| v.is_instance_of::<PyString>())
    {
        if status == 200
            && owui_version(py, version.extract()?, minimum)?
            && at(body, &["features", "auth_sessions"]).is_some_and(|v| v.is(PyBool::new(py, true)))
        {
            return Ok((true, version));
        }
        if version.len()? <= 32 {
            return Ok((false, version));
        }
    }
    Ok((false, PyString::new(py, "?").into_any()))
}

fn has_text(body: &Dict<'_>, key: &str) -> bool {
    at(body, &[key]).is_some_and(|v| v.is_instance_of::<PyString>())
}

#[pyfunction]
pub(super) fn owui_signin(status: i32, body: &Dict<'_>) -> &'static str {
    if status != 200 {
        return "invalid";
    }
    if is(body, &["next_step"], "pending") || is(body, &["role"], "pending") {
        return "pending";
    }
    if ["enroll", "verify", "recover"]
        .iter()
        .any(|k| is(body, &["next_step"], k))
    {
        return "mfa";
    }
    if !has_text(body, "token") || !has_text(body, "id") {
        return "invalid";
    }
    "ok"
}

#[pyfunction]
pub(crate) fn owui_identity<'py>(body: &Dict<'py>) -> PyResult<Dict<'py>> {
    Ok(
        obj!(body.py(),"owui_user_id"=>body.as_any().get_item("id")?, "name"=>body.get_item("name")?, "email"=>body.get_item("email")?),
    )
}

#[pyfunction]
pub(super) fn owui_session_valid(status: i32, body: &Dict<'_>, new: bool) -> bool {
    status == 200
        && (!new || has_text(body, "session_id"))
        && has_text(body, "token")
        && has_text(body, "refresh_token")
}

#[pyfunction]
pub(super) fn owui_attempt(
    history: &Dict<'_>,
    uid: &Value<'_>,
    now: f64,
    window: f64,
    limit: usize,
) -> PyResult<bool> {
    let fails = PyList::empty(history.py());
    if let Some(old) = history.get_item(uid)? {
        for t in old.try_iter()? {
            let t = t?;
            if now - t.extract::<f64>()? < window {
                fails.append(t)?;
            }
        }
    }
    history.set_item(uid, &fails)?;
    if fails.len() >= limit {
        return Ok(false);
    }
    fails.append(now)?;
    Ok(true)
}

#[pyfunction]
pub(super) fn owui_merge_chats(found: &Dict<'_>, items: &List<'_>) -> PyResult<bool> {
    // На самой странице повторный id замещает прежнюю запись. Старые страницы неизменны.
    let fresh = PyDict::new(found.py());
    for item in items {
        let id = item.get_item("id")?;
        if !found.contains(&id)? {
            fresh.set_item(id, item)?;
        }
    }
    found.update(fresh.as_mapping())?;
    Ok(!fresh.is_empty())
}

#[pyfunction]
pub(crate) fn owui_model_list<'py>(
    found: &List<'py>,
    default: &Value<'py>,
    lang: &Value<'py>,
    suggestions: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let default = if default.is_truthy()? {
        Some(default.clone())
    } else if !found.is_empty() {
        Some(found.get_item(0)?.get_item("id")?)
    } else {
        None
    };
    let out = obj!(found.py(),"models"=>found,"default"=>default);
    if lang.is_truthy()? {
        out.set_item("suggestions", suggestions)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn owui_file_card<'py>(
    file_id: &Value<'py>,
    name: &Value<'py>,
    image: bool,
    failed: bool,
) -> PyResult<Dict<'py>> {
    let out =
        obj!(file_id.py(),"id"=>file_id,"name"=>name,"kind"=>if image {"image"} else {"file"});
    if failed {
        out.set_item("failed", true)?;
    }
    Ok(out)
}

#[pyfunction]
pub(super) fn owui_link_update<'py>(
    value: &str,
    previous: &Value<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let shown = if value == "unsupported" {
        "down"
    } else {
        value
    };
    if matches!(shown, "up" | "down" | "relogin") && !previous.eq(shown)? {
        return Ok(Some(obj!(previous.py(),"type"=>"link","state"=>shown)));
    }
    Ok(None)
}

fn wire(prefix: &str, data: &Value<'_>) -> PyResult<String> {
    let json = crate::agent_json::default_json(data)?;
    Ok(format!("{prefix}{json}"))
}

#[pyfunction]
pub(super) fn owui_wire_token(token: &Value<'_>, join: bool) -> PyResult<String> {
    let py = token.py();
    let auth = obj!(py,"token"=>token);
    if join {
        let event = PyList::empty(py);
        event.append("user-join")?;
        event.append(obj!(py,"auth"=>auth))?;
        wire("42", &event)
    } else {
        wire("40", &auth)
    }
}

#[pyfunction]
pub(super) fn owui_wire_refusal(callback: &str, refusal: &Value<'_>) -> PyResult<String> {
    let error = obj!(refusal.py(),"error"=>refusal);
    wire(
        &format!("43{callback}"),
        PyList::new(refusal.py(), [error])?.as_any(),
    )
}

#[pyfunction]
pub(super) fn owui_pending_ids<'py>(
    turns: &Dict<'py>,
    chat: &Value<'py>,
) -> PyResult<Bound<'py, PySet>> {
    let pending = PySet::empty(turns.py())?;
    for (mid, cid) in turns {
        if cid.eq(chat)? {
            pending.add(mid)?;
        }
    }
    Ok(pending)
}

#[pyfunction]
pub(super) fn owui_rekey(
    turns: &Dict<'_>,
    started: &Dict<'_>,
    inactive: &Dict<'_>,
    message_id: &Value<'_>,
    chat: &Value<'_>,
) -> PyResult<bool> {
    if !turns.contains(message_id)? {
        return Ok(false);
    }
    let last = inactive.call_method1("pop", (chat, f64::NEG_INFINITY))?;
    if last.ge(started.as_any().get_item(message_id)?)? {
        return Ok(true);
    }
    turns.set_item(message_id, chat)?;
    Ok(false)
}

#[pyfunction]
pub(super) fn owui_waiting(
    waiting: &Dict<'_>,
    event: &Dict<'_>,
    aid: &Value<'_>,
    uid: &Value<'_>,
    now: &Value<'_>,
) -> PyResult<()> {
    let key = || event.as_any().get_item("chat_id");
    if is(event, &["type"], "pending") {
        waiting.call_method1("setdefault", ((aid, key()?), (uid, now)))?;
    } else if is(event, &["type"], "done") {
        waiting.call_method1("pop", ((aid, key()?), waiting.py().None()))?;
    }
    Ok(())
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(owui_label, m)?)?;
    m.add_function(wrap_pyfunction!(owui_base, m)?)?;
    m.add_function(wrap_pyfunction!(owui_host, m)?)?;
    m.add_function(wrap_pyfunction!(owui_id_valid, m)?)?;
    m.add_function(wrap_pyfunction!(owui_fingerprint, m)?)?;
    m.add_function(wrap_pyfunction!(owui_cert_error, m)?)?;
    m.add_function(wrap_pyfunction!(owui_server, m)?)?;
    m.add_function(wrap_pyfunction!(owui_signin, m)?)?;
    m.add_function(wrap_pyfunction!(owui_identity, m)?)?;
    m.add_function(wrap_pyfunction!(owui_session_valid, m)?)?;
    m.add_function(wrap_pyfunction!(owui_attempt, m)?)?;
    m.add_function(wrap_pyfunction!(owui_merge_chats, m)?)?;
    m.add_function(wrap_pyfunction!(owui_model_list, m)?)?;
    m.add_function(wrap_pyfunction!(owui_file_card, m)?)?;
    m.add_function(wrap_pyfunction!(owui_link_update, m)?)?;
    m.add_function(wrap_pyfunction!(owui_wire_token, m)?)?;
    m.add_function(wrap_pyfunction!(owui_wire_refusal, m)?)?;
    m.add_function(wrap_pyfunction!(owui_pending_ids, m)?)?;
    m.add_function(wrap_pyfunction!(owui_rekey, m)?)?;
    m.add_function(wrap_pyfunction!(owui_waiting, m)?)?;
    Ok(())
}
