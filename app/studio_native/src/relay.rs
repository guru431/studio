//! Части POST для Studio CLI. Буфер и задачи принадлежат циклу сервера.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyString, PyTuple};
type Dict<'py> = Bound<'py, PyDict>;
type Value<'py> = Bound<'py, PyAny>;

use pyo3::exceptions::PyPermissionError;
type Decision<'py> = (Value<'py>, &'static str, Option<Dict<'py>>, bool);

pub(super) fn valid_id(id: &Value<'_>) -> bool {
    id.extract::<&str>().is_ok_and(|s| {
        s.len() == 32
            && s.bytes()
                .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    })
}
fn invalid() -> PyErr {
    PyValueError::new_err(())
}
fn flag(frame: &Dict<'_>, k: &str) -> PyResult<bool> {
    Ok(frame
        .get_item(k)?
        .is_some_and(|v| v.is(PyBool::new(frame.py(), true))))
}

#[pyfunction]
pub fn cli_part<'py>(
    frame: &Dict<'py>,
    pending: &Dict<'py>,
    discarding: &Dict<'py>,
    free: i64,
    limits: (usize, usize, usize, usize),
) -> PyResult<Option<Decision<'py>>> {
    let py = frame.py();
    let (chars, parts, maximum, per_turn) = limits;
    let Some(rid) = frame.get_item("id")?.filter(valid_id) else {
        return Ok(None);
    };
    let reject = |action| Ok(Some((rid.clone(), action, None, false)));
    if flag(frame, "cancel")? {
        if discarding.contains(&rid)? {
            discarding.del_item(&rid)?;
        }
        return reject("cancel");
    }
    let body = frame.get_item("body")?.ok_or_else(invalid)?;
    if !body.is_instance_of::<PyString>()
        || body.len()? > chars
        || !body.call_method0("isascii")?.is_truthy()?
    {
        return Err(invalid());
    }
    let turn = frame
        .get_item("turn")?
        .filter(valid_id)
        .ok_or_else(invalid)?;
    let complete = !flag(frame, "more")?;
    // После 429 принимаем хвост запроса до конца, не создавая новую задачу.
    if let Some(old) = discarding.get_item(&rid)? {
        discarding.del_item(&rid)?;
        let (previous, count) = old.extract::<(Value<'_>, usize)>()?;
        if !previous.eq(&turn)? || count >= parts {
            return Err(invalid());
        }
        if !complete {
            discarding.set_item(rid, (turn, count + 1))?;
        }
        return Ok(None);
    }
    let purpose = frame
        .get_item("purpose")?
        .unwrap_or_else(|| py.None().into_bound(py));
    let request = pending.get_item(&rid)?;
    let mut count = 0;
    let mut full = free < 0 || body.len()? > free as usize;
    if let Some(req) = &request {
        if !purpose.eq(req.getattr("purpose")?)? {
            return Err(invalid());
        }
        count = req.getattr("parts")?.extract()?;
        if req.getattr("complete")?.is_truthy()?
            || !req.getattr("turn")?.eq(&turn)?
            || count >= parts
        {
            return reject("invalid");
        }
    } else if !full {
        full = pending.len() >= maximum || per_turn == 0;
        if !full {
            let mut active = 0;
            for (_, req) in pending {
                if req.getattr("turn")?.eq(&turn)? {
                    active += 1;
                    if active >= per_turn {
                        full = true;
                        break;
                    }
                }
            }
        }
    }
    if full {
        if !complete {
            if discarding.len() >= maximum {
                return reject("overflow");
            }
            discarding.set_item(&rid, (&turn, count + 1))?;
        }
        return reject("busy");
    }
    let first = if request.is_none() {
        let path = frame.get_item("path")?.ok_or_else(invalid)?;
        let beta = frame
            .get_item("beta")?
            .unwrap_or_else(|| PyString::new(py, "").into_any());
        if !path.is_instance_of::<PyString>()
            || path.len()? > 64
            || !beta.is_instance_of::<PyString>()
            || beta.len()? > 2048
        {
            return Err(invalid());
        }
        Some(obj!(py,"path"=>path,"turn"=>turn,"beta"=>beta,"purpose"=>purpose))
    } else {
        None
    };
    Ok(Some((rid, "accept", first, complete)))
}

#[pyfunction]
pub fn cli_route<'py>(
    first: &Dict<'py>,
    paths: &Bound<'py, PyTuple>,
) -> PyResult<Bound<'py, PyTuple>> {
    let py = first.py();
    let path = first.get_item("path")?.ok_or_else(invalid)?;
    let turn = first
        .get_item("turn")?
        .filter(valid_id)
        .ok_or_else(invalid)?;
    let beta = first
        .get_item("beta")?
        .unwrap_or_else(|| PyString::new(py, "").into_any());
    if !paths.contains(&path)?
        || !beta.extract::<&str>().is_ok_and(|s| {
            s.len() <= 2048
                && s.bytes()
                    .all(|b| b.is_ascii_alphanumeric() || b".,_ -".contains(&b))
        })
    {
        return Err(invalid());
    }
    PyTuple::new(
        py,
        [
            path,
            turn,
            beta,
            first
                .get_item("purpose")?
                .unwrap_or_else(|| py.None().into_bound(py)),
        ],
    )
}

#[pyfunction]
pub fn cli_request<'py>(
    body: &Dict<'py>,
    path: &str,
    beta: &str,
    purpose: &Value<'py>,
    initial: &Value<'py>,
    config: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let model = config.getattr("model")?;
    let requested = body
        .get_item("model")?
        .unwrap_or_else(|| body.py().None().into_bound(body.py()));
    if purpose.is_truthy()?
        && (!model.eq(initial.getattr("model")?)?
            || !config.getattr("api_url")?.eq(initial.getattr("api_url")?)?
            || !model.eq(&requested)?)
    {
        return Err(PyPermissionError::new_err(()));
    }
    if purpose.is_truthy()?
        || !requested.is_truthy()?
        || (!requested.eq(&model)?
            && !config
                .getattr("aliases")?
                .call_method0("values")?
                .contains(&requested)?)
    {
        body.set_item("model", &model)?;
    }
    if path == "/v1/messages" {
        if let Some(tokens) = body
            .get_item("max_tokens")?
            .filter(|t| t.is_exact_instance_of::<PyInt>())
        {
            let output = config.getattr("output")?;
            if tokens.gt(&output)? {
                body.set_item("max_tokens", output)?;
            }
        }
    }
    let headers =
        obj!(body.py(),"anthropic-version"=>"2023-06-01","Content-Type"=>"application/json");
    if !beta.is_empty() {
        headers.set_item("anthropic-beta", beta)?;
    }
    Ok(headers)
}
