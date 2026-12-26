//! Ответы форм Open WebUI, представление подборок, снимки и протокол сокета.
use crate::owui::{chat_item, folder_item, model_item, normalize};
use crate::schema::{at, is, items};
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList, PyString};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Dict<'py> = Bound<'py, PyDict>;

#[pyfunction]
pub fn owui_version(py: Python<'_>, version: &str, minimum: (u64, u64)) -> PyResult<bool> {
    static VERSION: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^(\d+)\.(\d+)").unwrap());
    let Some(parts) = VERSION.captures(version) else {
        return Ok(false);
    };
    let number = py.get_type::<PyInt>();
    let major = number.call1((&parts[1],))?;
    let minor = number.call1((&parts[2],))?;
    Ok(major.gt(minimum.0)? || major.eq(minimum.0)? && minor.ge(minimum.1)?)
}

#[pyfunction]
pub fn owui_account<'py>(
    row: &Value<'py>,
    who: &Dict<'py>,
    cert: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = row.py();
    let reenter = !who.contains("owui_user_id")?;
    let public = obj!(py, "name" => who.get_item("name")?, "email" => who.get_item("email")?);
    let state = if reenter {
        PyString::new(py, "relogin").into_any()
    } else {
        row.get_item("state")?
    };
    Ok(
        obj!(py, "id" => row.get_item("id")?, "label" => row.get_item("label")?, "url" => row.get_item("base_url")?,
        "who" => public, "state" => state, "reenter" => reenter, "version" => row.get_item("version")?, "cert" => cert),
    )
}

#[pyfunction]
pub fn owui_lists<'py>(rows: &List<'py>, folders: bool) -> PyResult<Vec<Dict<'py>>> {
    rows.iter()
        .map(|row| {
            if folders {
                folder_item(rows.py(), &row)
            } else {
                chat_item(rows.py(), &row)
            }
        })
        .collect()
}

#[pyfunction]
pub fn owui_catalog<'py>(
    rows: &List<'py>,
    lang: Option<&str>,
) -> PyResult<(List<'py>, HashSet<String>, bool)> {
    let out = PyList::empty(rows.py());
    let mut ids = HashSet::new();
    let mut need_suggestions = false;
    for row in rows {
        if let Some(item) = model_item(rows.py(), &row, lang)? {
            ids.insert(item.as_any().get_item("id")?.extract()?);
            need_suggestions |= item.get_item("suggestions")?.is_some_and(|s| s.is_none());
            out.append(item)?;
        }
    }
    Ok((out, ids, need_suggestions))
}

fn nested<'py>(row: &Value<'py>, keys: &[&str]) -> Dict<'py> {
    at(row, keys)
        .and_then(|v| v.cast_into::<PyDict>().ok())
        .unwrap_or_else(|| PyDict::new(row.py()))
}

#[pyfunction]
pub fn owui_options<'py>(
    listed: &Value<'py>,
    settings: &Value<'py>,
    model: &str,
) -> Option<(Dict<'py>, Dict<'py>)> {
    if model.starts_with("agent:") {
        return None;
    }
    let raw = items(Some(listed.clone())).find(|item| is(item, &["id"], model))?;
    Some((nested(&raw, &["info", "meta"]), nested(settings, &["ui"])))
}

#[pyfunction]
pub fn owui_attachment<'py>(body: &Dict<'py>, file_id: &str) -> PyResult<Dict<'py>> {
    let py = body.py();
    let meta = nested(body, &["meta"]);
    let first = |key, other, default: &str| -> PyResult<Value<'py>> {
        for v in [meta.get_item(key)?, body.get_item(other)?]
            .into_iter()
            .flatten()
        {
            if v.is_truthy()? {
                return Ok(v);
            }
        }
        Ok(PyString::new(py, default).into_any())
    };
    let mut name = first("name", "filename", file_id)?;
    if !name.is_instance_of::<PyString>() {
        name = PyString::new(py, file_id).into_any();
    }
    Ok(
        obj!(py, "type" => "file", "id" => file_id, "url" => file_id, "name" => name,
        "collection_name" => first("collection_name", "collection_name", "")?, "status" => "uploaded",
        "size" => meta.get_item("size")?, "error" => "", "content_type" => meta.get_item("content_type")?),
    )
}

#[pyfunction]
pub fn owui_answers<'py>(
    questions: &List<'py>,
    submitted: &Dict<'py>,
) -> PyResult<Option<Dict<'py>>> {
    let py = questions.py();
    let index = PyDict::new(py);
    for q in questions {
        index.set_item(q.get_item("id")?, q)?;
    }
    if submitted.is_empty() || submitted.len() != index.len() {
        return Ok(None);
    }
    let answers = PyDict::new(py);
    for (key, answer) in submitted {
        let Some(q) = index.get_item(&key)? else {
            return Ok(None);
        };
        let value = if is(&answer, &["type"], "option") {
            let raw = answer.get_item("option_index")?;
            let Ok(n) = raw.extract::<usize>() else {
                return Ok(None);
            };
            let options = q.get_item("options")?;
            if !raw.is_exact_instance_of::<PyInt>() || n >= options.len()? {
                return Ok(None);
            }
            let result = obj!(py, "type" => "option", "option_index" => n);
            // Подпись и описание только из свежего ответа сервера.
            for (field, value) in options.get_item(n)?.cast::<PyDict>()? {
                result.set_item(field, value)?;
            }
            result
        } else if is(&answer, &["type"], "other") && q.get_item("allow_other")?.is_truthy()? {
            obj!(py, "type" => "other", "text" => answer.get_item("text")?)
        } else {
            return Ok(None);
        };
        answers.set_item(key, value)?;
    }
    Ok(Some(answers))
}

#[pyfunction]
pub fn owui_snapshot<'py>(view: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = view.py();
    let messages = PyList::empty(py);
    for item in view.get_item("messages")?.try_iter()? {
        let item = item?;
        let role = item.get_item("role")?;
        if !role.eq("user")? && !role.eq("assistant")? {
            continue;
        }
        let files = PyList::empty(py);
        for f in item.get_item("files")?.try_iter()? {
            let name = f?.get_item("name")?;
            if name.is_truthy()? {
                files.append(name)?;
            }
        }
        let steps = PyList::empty(py);
        for t in item.get_item("tools")?.try_iter()? {
            let t = t?;
            let mut result = t.get_item("result")?;
            if !result.is_truthy()? {
                result = PyString::new(py, "").into_any();
            }
            steps.append(obj!(py, "name" => t.get_item("name")?, "text" => result))?;
        }
        let status = if item.get_item("done")?.is_truthy()? {
            "done"
        } else {
            "streaming"
        };
        messages.append(obj!(py, "role" => role, "text" => item.get_item("text")?, "attachments" => PyList::empty(py),
            "files" => files, "steps" => steps, "reasoning" => py.None(), "status" => status, "tools" => PyList::empty(py),
            "error" => item.get_item("error")?, "todo" => py.None()))?;
    }
    Ok(obj!(py, "title" => view.get_item("title")?, "messages" => messages))
}

fn parsed<'py>(py: Python<'py>, body: &str) -> PyResult<Option<Value<'py>>> {
    match crate::mcp::rpc_json(py, body.as_bytes(), 512) {
        Ok(value) => Ok(Some(value)),
        Err(e)
            if e.is_instance_of::<PyRecursionError>(py) || e.is_instance_of::<PyValueError>(py) =>
        {
            match py.import("json")?.call_method1("loads", (body,)) {
                Ok(value) => Ok(Some(value)),
                Err(e) if e.is_instance_of::<PyValueError>(py) => Ok(None),
                Err(e) => Err(e),
            }
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub fn owui_silence(
    py: Python<'_>,
    opening: &str,
    low: f64,
    high: f64,
    default: f64,
) -> PyResult<f64> {
    let Some(info) = parsed(py, opening)? else {
        return Ok(default);
    };
    let mut total = 0.;
    for field in ["pingInterval", "pingTimeout"] {
        let Some(ms) = at(&info, &[field])
            .filter(|v| v.is_exact_instance_of::<PyFloat>() || v.is_exact_instance_of::<PyInt>())
            .and_then(|v| v.extract::<f64>().ok())
            .filter(|&n| n > 0. && n <= high * 1000.)
        else {
            return Ok(default);
        };
        total += ms;
    }
    Ok((total / 1000.).max(low).min(high))
}

#[pyfunction]
pub fn owui_frame<'py>(py: Python<'py>, body: &str) -> PyResult<(String, Vec<Dict<'py>>)> {
    let body = body.strip_prefix("/,").unwrap_or(body);
    if body.starts_with('/') {
        return Ok((String::new(), vec![]));
    }
    let digits = body.bytes().take_while(u8::is_ascii_digit).count();
    if digits > 0 {
        return Ok((body[..digits].to_owned(), vec![]));
    }
    if let Some(args) = parsed(py, body)?.and_then(|value| value.cast_into::<PyList>().ok()) {
        if args.len() >= 2 && args.get_item(0)?.eq("events")? {
            return Ok((String::new(), normalize(py, &args.get_item(1)?)?));
        }
    }
    Ok((String::new(), vec![]))
}

type Release<'py> = (List<'py>, bool, Option<&'static str>);

#[pyfunction]
pub fn owui_release<'py>(event: &Value<'py>, turns: &Dict<'py>) -> PyResult<Option<Release<'py>>> {
    let py = event.py();
    let kind = event.get_item("type")?;
    let pending = kind.eq("pending")?;
    if pending || kind.eq("done")? {
        if let Some(mid) = at(event, &["message_id"]) {
            if turns.contains(&mid)? {
                return Ok(Some((
                    PyList::new(py, [mid])?,
                    false,
                    Some(if pending { "ask" } else { "done" }),
                )));
            }
        }
    } else if kind.eq("active")? && !event.get_item("active")?.is_truthy()? {
        let chat = event.get_item("chat_id")?;
        let ids = PyList::empty(py);
        let mut unknown = false;
        for (mid, cid) in turns {
            unknown |= cid.eq("")?;
            if cid.eq(&chat)? {
                ids.append(mid)?;
            }
        }
        return Ok(Some((ids, unknown, None)));
    }
    Ok(None)
}
