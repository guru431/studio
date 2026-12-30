//! Ответы /embeddings и /rerank, ссылки на фрагменты и выдача поиска по доступным документам.
use crate::instructions::knowledge_text;
use crate::lookup::{date_bound, iso};
use crate::records::dated;
use pyo3::exceptions::{PyKeyError, PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList};
use regex::Regex;
use std::collections::HashSet;
use std::fmt::Write;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn shape() -> PyErr {
    PyValueError::new_err("shape")
}

#[pyfunction]
pub fn embedding_batch<'py>(
    data: &Value<'py>,
    expected: usize,
    pack: &Value<'py>,
) -> PyResult<Vec<Value<'py>>> {
    pack_batch(data, expected, |values| pack.call1((values,)))
}

pub(super) fn pack_batch<'py>(
    data: &Value<'py>,
    expected: usize,
    pack: impl Fn(Value<'py>) -> PyResult<Value<'py>>,
) -> PyResult<Vec<Value<'py>>> {
    let py = data.py();
    let data = data.cast::<PyList>().map_err(|_| shape())?;
    if data.len() != expected {
        return Err(shape());
    }
    let mut keys = Vec::with_capacity(data.len());
    for row in data.iter() {
        let index = row.get_item("index").map_err(|_| shape())?;
        if let Ok(value) = index.extract::<i64>() {
            keys.push((value, row));
        } else {
            // Старые подключения иногда возвращали строковые индексы. Сохраняем порядок сравнения Python.
            let key = py
                .import("operator")?
                .call_method1("itemgetter", ("index",))?;
            let ordered = py
                .import("builtins")?
                .call_method("sorted", (data,), Some(&obj!(py,"key"=>key)))
                .map_err(|_| shape())?;
            keys.clear();
            for item in ordered.try_iter()? {
                keys.push((0, item?));
            }
            break;
        }
    }
    keys.sort_by_key(|(index, _)| *index);
    keys.into_iter()
        .map(|(_, row)| {
            pack(row.get_item("embedding").map_err(|_| shape())?).map_err(|err| {
                if err.is_instance_of::<PyTypeError>(py) || err.is_instance_of::<PyKeyError>(py) {
                    shape()
                } else {
                    err
                }
            })
        })
        .collect()
}

#[pyfunction]
pub fn rerank_scores(results: &Value<'_>, count: usize) -> PyResult<Vec<f64>> {
    let float = results.py().get_type::<PyFloat>();
    let mut scores = vec![None; count];
    for item in results.try_iter().map_err(|_| shape())? {
        let item = item?;
        let key = item.get_item("index").map_err(|_| shape())?;
        if !key.is_exact_instance_of::<PyInt>() {
            return Err(shape());
        }
        let index = key.extract::<usize>().map_err(|_| shape())?;
        let slot = scores.get_mut(index).ok_or_else(shape)?;
        let value = item.get_item("relevance_score").map_err(|_| shape())?;
        let score = float
            .call1((value,))
            .map_err(|_| shape())?
            .extract::<f64>()?;
        if slot.is_some() || !score.is_finite() {
            return Err(shape());
        }
        *slot = Some(score);
    }
    scores.into_iter().map(|s| s.ok_or_else(shape)).collect()
}

#[pyfunction]
pub fn hit_references<'py>(
    hits: &Value<'py>,
    attachments: &Dict<'py>,
    digest: &Value<'py>,
) -> PyResult<Vec<Dict<'py>>> {
    let py = hits.py();
    let mut seen = HashSet::new();
    let mut references = Vec::new();
    for hit in hits.try_iter()? {
        let hit = hit?;
        let id = hit.getattr("doc_id")?.extract::<String>()?;
        let n = hit.getattr("n")?.extract::<usize>()?;
        if !seen.insert((id.clone(), n)) {
            continue;
        }
        let reference =
            if let Some(attachment) = attachments.get_item(&id)?.filter(|v| !v.is_none()) {
                let hash = digest.call1((hit.getattr("text")?,))?.extract::<String>()?;
                format!("attachment:{}:{hash}", attachment.str()?)
            } else {
                id
            };
        references.push(obj!(py,"doc"=>hit.getattr("doc_name")?,"n"=>n,"id"=>reference));
    }
    Ok(references)
}

#[pyfunction]
pub fn knowledge_dates<'py>(
    rows: &Value<'py>,
    docs: &Value<'py>,
    opts: &Value<'py>,
    uploaded: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let dates = PyDict::new(rows.py());
    let source = opts.getattr("source")?.call_method0("casefold")?;
    let kind = opts
        .getattr("kind")?
        .call_method0("lower")?
        .extract::<String>()?;
    let suffix = format!(".{}", kind.trim_start_matches('.'));
    let (start, end) = (date_bound(opts, "start")?, date_bound(opts, "end")?);
    for row in rows.try_iter()? {
        let row = row?;
        let id = row.get_item("id")?;
        let name = docs.get_item(&id)?;
        let intro = row.get_item("intro")?;
        let day = match dated(name.extract()?)
            .or_else(|| dated(intro.extract::<&str>().unwrap_or_default()))
        {
            Some(d) => iso(d),
            None => uploaded
                .call1((row.get_item("created")?,))?
                .call_method0("isoformat")?
                .extract()?,
        };
        if !kind.is_empty()
            && !name
                .call_method0("lower")?
                .extract::<&str>()?
                .ends_with(&suffix)
            || !name.call_method0("casefold")?.contains(&source)?
            || start.as_ref().is_some_and(|s| s > &day)
            || end.as_ref().is_some_and(|e| e < &day)
        {
            continue;
        }
        dates.set_item(id, day)?;
    }
    Ok(dates)
}

#[pyfunction]
pub fn knowledge_result<'py>(
    query: &str,
    hits: &Bound<'py, PyList>,
    view: &Bound<'py, PyList>,
    dates: &Value<'py>,
    marked_page: &Value<'py>,
    nothing: &str,
) -> PyResult<Dict<'py>> {
    knowledge_result_by(
        query,
        hits,
        view,
        dates,
        |id, n| marked_page.call1((id, n)),
        nothing,
    )
}

pub(super) fn knowledge_result_by<'py>(
    query: &str,
    hits: &Bound<'py, PyList>,
    view: &Bound<'py, PyList>,
    dates: &Value<'py>,
    marked_page: impl Fn(&str, usize) -> PyResult<Value<'py>>,
    nothing: &str,
) -> PyResult<Dict<'py>> {
    static PAGE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\[стр\. (\d+)]").unwrap());
    let py = hits.py();
    let mut sources = Vec::new();
    let mut seen = HashSet::new();
    let mut text = String::new();
    for (i, hit) in hits.iter().enumerate() {
        let name = hit.getattr("doc_name")?.extract::<String>()?;
        if seen.insert(name.clone()) {
            sources.push(name.clone());
        }
        if i >= view.len() {
            continue;
        }
        let reference = view.get_item(i)?;
        let id = hit.getattr("doc_id")?.extract::<String>()?;
        let n = hit.getattr("n")?.extract::<usize>()?;
        let content = hit.getattr("text")?.extract::<String>()?;
        let day = dates.get_item(&id)?.extract::<String>()?;
        reference.set_item("date", &day)?;
        if name.to_ascii_lowercase().ends_with(".pdf") {
            let row = marked_page(&id, n)?;
            if row.is_truthy()? {
                let body = row.get_item(0)?;
                let mut marks = PAGE.captures_iter(body.extract()?);
                let found = if content.contains("[стр. ") {
                    marks.next()
                } else {
                    marks.last()
                };
                if let Some(mark) = found {
                    reference.set_item("page", &mark[1])?;
                }
            }
        }
        let page = reference.call_method1("get", ("page", "—"))?;
        if !text.is_empty() {
            text.push('\n');
        }
        writeln!(
            text,
            "Документ {id} · часть {n} · {day} · стр. {}",
            page.str()?
        )
        .unwrap();
        text.push_str(&knowledge_text(vec![(name, n, content)], false));
    }
    if text.is_empty() {
        text.push_str(nothing);
    }
    Ok(
        obj!(py,"kind"=>"knowledge","query"=>query,"found"=>hits.len(),"sources"=>sources,"hits"=>view,"text"=>text),
    )
}
