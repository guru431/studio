//! Встроенные инструменты и учёт хода. Операции с файлами и проверка доступа выполняются на сервере.
use crate::context::{estimate_tokens, history_end};
use crate::document_request::{document_formats, document_names, document_title};
use crate::knowledge_view::knowledge_snippets;
use crate::schema::at;
use crate::text::{space, trim};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PySet, PySlice, PyString};
use std::collections::HashSet;
use std::fmt::Write;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Documents = (Vec<(String, String)>, HashSet<&'static str>);

#[pyfunction]
pub fn reply_markdown(text: &Bound<'_, PyString>) -> PyResult<String> {
    // У одиночного суррогата один заменяющий символ. UTF-8 с потерями дал бы три.
    let repaired;
    let source = match text.to_str() {
        Ok(value) => value,
        Err(_) => {
            repaired = text
                .call_method1("encode", ("utf-32-le", "surrogatepass"))?
                .call_method1("decode", ("utf-32-le", "replace"))?;
            repaired.extract::<&str>()?
        }
    };
    let clean = source.replace(
        |c| matches!(c,'\0'..='\x08'|'\x0b'|'\x0c'|'\x0e'..='\x1f'|'\u{fffe}'|'\u{ffff}'),
        "�",
    );
    Ok(trim(&clean).into())
}

#[pyfunction]
pub fn reply_documents(request: &str, filename: &str, formats: Vec<String>) -> Documents {
    let mut missing = document_formats(request);
    let names = document_names(request);
    let default = document_title(filename);
    let mut selected = Vec::new();
    for suffix in formats {
        if missing.remove(suffix.as_str()) {
            let name = names.get(&suffix).unwrap_or(&default).clone();
            selected.push((suffix, name));
        }
    }
    (selected, missing)
}

#[pyfunction]
pub fn reply_documents_step<'py>(
    py: Python<'py>,
    names: Vec<String>,
    missing: HashSet<String>,
) -> PyResult<Dict<'py>> {
    let mut text = format!("Под ответом доступны вложения: {}", names.join(", "));
    if !missing.is_empty() {
        let mut missing = Vec::from_iter(missing);
        missing.sort();
        text.push_str(". Для завершения запроса подготовь ещё: ");
        text.push_str(&missing.join(", "));
    }
    Ok(obj!(py,"kind"=>"document","documents"=>names.len(),"text"=>text))
}

#[pyfunction]
pub fn project_commands(text: &str, names: &Value<'_>) -> PyResult<HashSet<String>> {
    let text = text.trim_start_matches(space);
    let text = text.strip_prefix('/').unwrap_or(text);
    let command = text.split(space).next().unwrap_or_default();
    let mut out = HashSet::new();
    if !command.is_empty()
        && command.bytes().all(|c| c.is_ascii_lowercase() || c == b'_')
        && names.contains(command)?
    {
        out.insert(command.to_owned());
    }
    Ok(out)
}

#[pyfunction]
pub fn job_tool_request(action: &str, args: &Dict<'_>) -> PyResult<(usize, String)> {
    let invalid = || PyValueError::new_err(());
    let limit = match args.get_item("limit")? {
        None => 10,
        Some(v) if v.is_exact_instance_of::<PyInt>() => {
            v.extract::<usize>().map_err(|_| invalid())?
        }
        _ => return Err(invalid()),
    };
    if !(1..=50).contains(&limit) {
        return Err(invalid());
    }
    let id = if action == "job_status" {
        args.get_item("id")?
            .and_then(|v| v.extract::<String>().ok())
            .filter(|v| !v.is_empty())
            .ok_or_else(invalid)?
    } else {
        String::new()
    };
    Ok((limit, id))
}

#[pyfunction]
pub fn job_tool_rows<'py>(items: &Value<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(items.py());
    for row in items.try_iter()? {
        let row = row?;
        let item = PyDict::new(items.py());
        for key in ["id", "section", "state", "started", "finished"] {
            item.set_item(key, row.call_method1("get", (key,))?)?;
        }
        out.append(item)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn library_command(
    text: &str,
    action: &str,
    code: &Value<'_>,
    number: &Value<'_>,
) -> PyResult<bool> {
    let Ok(code) = code.extract::<&str>() else {
        return Ok(false);
    };
    if code.len() != 12
        || !code.bytes().all(|b| matches!(b,b'a'..=b'f'|b'0'..=b'9'))
        || !number.is_exact_instance_of::<PyInt>()
    {
        return Ok(false);
    }
    let mut words = trim(text)
        .trim_start_matches('/')
        .split(space)
        .filter(|s| !s.is_empty());
    Ok(words.next() == Some(action)
        && words.next() == Some(code)
        && words.next() == Some(number.str()?.to_str()?))
}

#[pyfunction]
pub fn part_rejected<'py>(
    args: &Value<'py>,
    words: &Value<'py>,
    limit: usize,
) -> PyResult<Dict<'py>> {
    let title = if let Some(value) = at(args, &["title"]).filter(|v| v.is_instance_of::<PyString>())
    {
        value
            .call_method0("strip")?
            .get_item(PySlice::new(args.py(), 0, limit as isize, 1))?
    } else {
        PyString::new(args.py(), "").into_any()
    };
    Ok(obj!(args.py(),"kind"=>"part","title"=>title,"state"=>"error","error"=>words))
}

#[pyfunction]
pub fn knowledge_tool_result<'py>(
    query: &str,
    hits: &List<'py>,
    refs: &Value<'py>,
    nothing: &str,
) -> PyResult<Dict<'py>> {
    let py = hits.py();
    let seen = PySet::empty(py)?;
    let sources = PyList::empty(py);
    let mut text = if hits.is_empty() {
        nothing.into()
    } else {
        knowledge_snippets(hits, false, false)?
    };
    for hit in hits {
        let name = hit.getattr("doc_name")?;
        if !seen.contains(&name)? {
            seen.add(&name)?;
            sources.append(name)?;
        }
        writeln!(
            text,
            "Документ {} · часть {}",
            hit.getattr("doc_id")?.str()?,
            hit.getattr("n")?.str()?
        )
        .unwrap();
    }
    Ok(
        obj!(py,"kind"=>"knowledge","query"=>query,"found"=>hits.len(),"sources"=>sources,"hits"=>refs,"text"=>text),
    )
}

fn mark<'py>(raw: &Value<'py>) -> PyResult<Option<Value<'py>>> {
    let py = raw.py();
    match py.import("json")?.call_method1("loads", (raw,)) {
        Ok(value) => Ok(Some(value)),
        Err(e) if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyTypeError>(py) => {
            Ok(None)
        }
        Err(e) => Err(e),
    }
}

#[pyfunction]
pub fn skill_parts(raw: &Value<'_>) -> PyResult<bool> {
    Ok(mark(raw)?
        .and_then(|m| at(&m, &["parts"]))
        .is_some_and(|v| v.is(PyBool::new(raw.py(), true))))
}

#[pyfunction]
pub fn skill_prefix<'py>(row: &Value<'py>) -> PyResult<Option<(Value<'py>, Value<'py>)>> {
    if row.is_none() {
        return Ok(None);
    }
    let Some(chars) = mark(&row.get_item("skill")?)?.and_then(|m| at(&m, &["chars"])) else {
        return Ok(None);
    };
    let py = row.py();
    let count = match py.import("builtins")?.call_method1("int", (chars,)) {
        Ok(n) if n.gt(0)? => n.extract::<isize>().unwrap_or(isize::MAX),
        Ok(_) => return Ok(None),
        Err(e) if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyTypeError>(py) => {
            return Ok(None);
        }
        Err(e) => return Err(e),
    };
    let text = row
        .get_item("content")?
        .get_item(PySlice::new(py, 0, count, 1))?;
    Ok(text.is_truthy()?.then_some((row.get_item("id")?, text)))
}

#[pyfunction]
pub fn saved_summary<'py>(
    row: &Value<'py>,
    rows: &Value<'py>,
) -> PyResult<Option<(Value<'py>, usize)>> {
    if row.is_none() || row.get_item("summary")?.is_none() {
        return Ok(None);
    }
    let upto = row.get_item("summary_upto")?;
    for (i, item) in rows.try_iter()?.enumerate() {
        if item?.get_item("id")?.eq(&upto)? {
            return Ok(Some((row.get_item("summary")?, i)));
        }
    }
    Ok(None)
}

#[pyfunction]
pub fn summary_fits(
    messages: &List<'_>,
    limit: i64,
    ratio: f64,
    extra: i64,
    reserve: i64,
    tokens: i64,
    threshold: f64,
) -> PyResult<bool> {
    let end = history_end(messages)?;
    if end <= 1 {
        return Ok(false);
    }
    let kept = messages.get_slice(end, messages.len());
    kept.insert(0, messages.get_item(0)?)?;
    let used =
        estimate_tokens(messages.py(), &kept, ratio)? as i128 + extra as i128 + tokens as i128;
    Ok(used <= ((limit - reserve) as f64 * threshold) as i128)
}

#[pyfunction]
pub fn tool_positions(calls: &Value<'_>, start: usize) -> PyResult<Vec<usize>> {
    let mut out = Vec::new();
    let mut n = start;
    for call in calls.try_iter()? {
        out.push(n);
        n += usize::from(!call?.getattr("name")?.eq("run_part")?);
    }
    Ok(out)
}

#[pyfunction]
pub fn answered_cache(
    cache: &Dict<'_>,
    message: &Value<'_>,
    value: &Value<'_>,
    ttl: f64,
    maximum: usize,
) -> PyResult<()> {
    let now = value.get_item(2)?.extract::<f64>()?;
    let mut expired = Vec::new();
    for (key, row) in cache {
        if now - row.get_item(2)?.extract::<f64>()? >= ttl {
            expired.push(key);
        }
    }
    for key in expired {
        cache.del_item(key)?;
    }
    cache.set_item(message, value)?;
    if cache.len() > maximum {
        if let Some((oldest, _)) = cache.iter().next() {
            cache.del_item(oldest)?;
        }
    }
    Ok(())
}
