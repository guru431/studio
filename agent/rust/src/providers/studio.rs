//! Отдельный профиль Studio CLI, одобренные параметры запуска и передача Messages.
use super::*;
use data_encoding::BASE64;
use pyo3::exceptions::{PyInterruptedError, PyOSError, PyValueError};
use pyo3::types::{PyBool, PyByteArray, PyBytes, PySet};
use regex::Regex;
use sha2::{Digest, Sha256};
use std::sync::LazyLock;

const MODEL_PATTERN: &str = r"[A-Za-z0-9][A-Za-z0-9._:\[\]/@+-]{0,299}";
static MODEL: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(&format!(r"^{MODEL_PATTERN}$")).unwrap());
static NUMBER: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[1-9]\d{0,8}$").unwrap());

fn bad_profile(py: Python<'_>) -> PyErr {
    crate::values::refused(py, "invalid", "Проверьте параметры Studio CLI")
}

#[pyfunction]
fn studio_profile<'py>(
    frame: &Dict<'py>,
    models: &Bound<'py, PySet>,
    numbers: &Bound<'py, PySet>,
    flags: &Bound<'py, PySet>,
    efforts: &Obj<'py>,
) -> PyResult<Dict<'py>> {
    let py = frame.py();
    let env = frame.object("studio_settings")?.object("env")?;
    let requested = frame.field("effort")?;
    if env.len() != models.len() + numbers.len() + flags.len() + 1
        || !env.field("ANTHROPIC_MODEL")?.eq(frame.field("model")?)?
        || (!requested.is_none() && !efforts.contains(requested)?)
    {
        return Err(bad_profile(py));
    }
    for (key, value) in env.iter() {
        let text = value.extract::<String>().map_err(|_| bad_profile(py))?;
        let valid = if models.contains(&key)? {
            MODEL.is_match(&text)
        } else if numbers.contains(&key)? {
            NUMBER.is_match(&text)
        } else if flags.contains(&key)? {
            matches!(text.as_str(), "true" | "false" | "0" | "1")
        } else {
            key.eq("CLAUDE_CODE_EFFORT_LEVEL")? && efforts.contains(value)?
        };
        if !valid {
            return Err(bad_profile(py));
        }
    }
    if frame.field("op")?.eq("turn")? {
        let turn = frame
            .field("studio_turn")?
            .str()?
            .extract::<String>()
            .map_err(|_| bad_profile(py))?;
        if turn.len() != 32
            || !turn
                .bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        {
            return Err(bad_profile(py));
        }
    }
    env.copy()
}

#[pyfunction]
fn studio_environment<'py>(inherited: &Obj<'py>, launch: &Dict<'py>) -> PyResult<Dict<'py>> {
    let py = launch.py();
    let result = PyDict::new(py);
    let reserved = ("ANTHROPIC_", "CLAUDE", "CCR_", "CODEXL_", "PYTHON");
    for pair in inherited.call_method0("items")?.try_iter()? {
        let pair = pair?;
        let key = pair.get_item(0)?;
        let name = key.call_method0("upper")?;
        if !name.call_method1("startswith", (reserved,))?.is_truthy()?
            && !matches!(
                name.extract::<String>().unwrap_or_default().as_str(),
                "HTTP_PROXY" | "HTTPS_PROXY" | "ALL_PROXY" | "NODE_OPTIONS"
            )
        {
            result.set_item(key, pair.get_item(1)?)?;
        }
    }
    for key in [
        "CLAUDE_AGENT_SDK_VERSION",
        "CLAUDE_AGENT_SDK_CLIENT_APP",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS",
    ] {
        if inherited.contains(key)? {
            result.set_item(key, inherited.get_item(key)?)?;
        }
    }
    result.update(launch.as_mapping())?;
    Ok(result)
}

#[pyfunction]
fn studio_request<'py>(
    method: &[u8],
    target: &[u8],
    headers: &Dict<'py>,
    token: &str,
) -> PyResult<(&'static str, Obj<'py>)> {
    let py = headers.py();
    let path = match target.split(|c| *c == b'?').next() {
        Some(b"/v1/messages") => "/v1/messages",
        Some(b"/v1/messages/count_tokens") => "/v1/messages/count_tokens",
        _ => return Err(PyValueError::new_err(())),
    };
    if method != b"POST" || headers.contains(PyBytes::new(py, b"origin"))? {
        return Err(PyValueError::new_err(()));
    }
    let Some(header) = headers.get_item(PyBytes::new(py, b"authorization"))? else {
        return Err(PyValueError::new_err(()));
    };
    let expected = PyBytes::new(py, format!("Bearer {token}").as_bytes());
    // Токен проверяется здесь и не входит ни в результат, ни в кадр канала.
    if !py
        .import("hmac")?
        .call_method1("compare_digest", (header, expected))?
        .is_truthy()?
    {
        return Err(PyValueError::new_err(()));
    }
    let beta = headers
        .get_item(PyBytes::new(py, b"anthropic-beta"))?
        .map(|v| v.call_method1("decode", ("ascii",)))
        .transpose()?
        .unwrap_or_else(|| PyString::new(py, "").into_any());
    Ok((path, beta))
}

#[pyfunction]
fn studio_receive<'py>(pending: &Dict<'py>, send: &Obj<'py>, frame: &Dict<'py>) -> PyResult<()> {
    let py = pending.py();
    let id = frame.field("id")?;
    if !id.is_instance_of::<PyString>() {
        return Ok(());
    }
    let Some(queue) = pending.get_item(&id)? else {
        return Ok(());
    };
    if queue.call_method0("full")?.is_truthy()? {
        pending.del_item(&id)?;
        send.call1((row!(py,"t"=>"studio_api","id"=>id,"cancel"=>true),))?;
        while !queue.call_method0("empty")?.is_truthy()? {
            queue.call_method0("get_nowait")?;
        }
        queue.call_method1("put_nowait", (py.None(),))?;
    } else {
        queue.call_method1("put_nowait", (frame,))?;
    }
    Ok(())
}

#[pyfunction]
fn studio_forward<'py>(
    send: &Obj<'py>,
    base: &Dict<'py>,
    turn: &Obj<'py>,
    path: &Obj<'py>,
    beta: &Obj<'py>,
    body: &Obj<'py>,
    part: usize,
) -> PyResult<()> {
    let py = body.py();
    let size = body.len()?;
    if part == 0 {
        return Err(PyValueError::new_err(()));
    }
    for start in (0..size).step_by(part) {
        let end = start.saturating_add(part).min(size);
        let chunk = body.get_item(PySlice::new(py, start as isize, end as isize, 1))?;
        let encoded = if let Ok(bytes) = chunk.cast::<PyBytes>() {
            BASE64.encode(bytes.as_bytes())
        } else {
            BASE64.encode(&chunk.cast::<PyByteArray>()?.to_vec())
        };
        let frame = base.copy()?;
        frame.set_item("turn", turn)?;
        frame.set_item("path", path)?;
        frame.set_item("beta", beta)?;
        frame.set_item("body", encoded)?;
        frame.set_item("more", end < size)?;
        if !send.call1((frame,))?.is_truthy()? {
            return Err(PyOSError::new_err(()));
        }
    }
    Ok(())
}

#[pyfunction]
fn studio_response(first: &Obj<'_>) -> PyResult<(u16, Option<&'static str>)> {
    let status = crate::values::get(first, "status")?;
    if !status.eq(200)? {
        let code = status.extract::<u16>().unwrap_or_default();
        return Ok((
            if status.is_exact_instance_of::<PyInt>() && (400..600).contains(&code) {
                code
            } else {
                502
            },
            None,
        ));
    }
    let stream = crate::values::get(first, "stream")?.is_truthy()?;
    Ok((
        200,
        Some(if stream {
            "text/event-stream"
        } else {
            "application/json"
        }),
    ))
}

#[pyfunction]
fn studio_checked<'py>(checks: &Dict<'py>, frame: &Dict<'py>) -> PyResult<()> {
    let py = frame.py();
    let id = frame.field("id")?;
    if !id.is_instance_of::<PyString>() {
        return Ok(());
    }
    let Some(future) = checks.get_item(&id)? else {
        return Ok(());
    };
    if future.call_method0("done")?.is_truthy()? {
        return Ok(());
    }
    let mut info = frame.field("info")?.cast_into::<PyDict>().ok();
    if let Some(data) = &info {
        let model = data.field("model")?;
        let context = data.field("context")?;
        if data.contains("model")?
            && (!model.is_instance_of::<PyString>()
                || !(1..=300).contains(&model.len()?)
                || !context.is_exact_instance_of::<PyInt>()
                || !context.gt(0)?)
        {
            info = Some(row!(py,"warning"=>"network"));
        }
    }
    future.call_method1("set_result", (info,))?;
    Ok(())
}

#[pyfunction]
fn studio_allowed(info: &Obj<'_>) -> PyResult<bool> {
    Ok(crate::values::get(info, "allowed")?.is(PyBool::new(info.py(), true)))
}

#[pyfunction]
fn studio_download<'py>(
    source: &Obj<'py>,
    output: &Obj<'py>,
    expected: &str,
    stop: &Obj<'py>,
) -> PyResult<()> {
    let py = source.py();
    let mut digest = Sha256::new();
    let mut size = output.call_method0("tell")?.extract::<usize>()?;
    loop {
        let chunk = source
            .call_method1("read", (1024 * 1024,))?
            .cast_into::<PyBytes>()?;
        let bytes = chunk.as_bytes();
        if bytes.is_empty() {
            break;
        }
        if stop.call_method0("is_set")?.is_truthy()? {
            return Err(PyInterruptedError::new_err(()));
        }
        size = size.saturating_add(bytes.len());
        if size > 200 * 1024 * 1024 {
            return Err(PyValueError::new_err("size"));
        }
        py.detach(|| digest.update(bytes));
        output.call_method1("write", (chunk,))?;
    }
    if format!("{:x}", digest.finalize()) != expected {
        return Err(PyValueError::new_err("checksum"));
    }
    Ok(())
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("STUDIO_MODEL_PATTERN", MODEL_PATTERN)?;
    expose!(
        module,
        studio_profile,
        studio_environment,
        studio_request,
        studio_receive,
        studio_forward,
        studio_response,
        studio_checked,
        studio_allowed,
        studio_download
    )
}
