//! Шаг фрагментов тот же, что при построении индекса. Вложение сверяется по тексту конкретного фрагмента.
use crate::{digests::hex, knowledge::chunks, phrases::compact, text::trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyInt, PyList};
use sha2::{Digest, Sha256};
type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;

#[pyfunction]
pub(crate) fn knowledge_rows<'a>(
    py: Python<'_>,
    doc_id: &'a str,
    text: &'a str,
    size: usize,
    overlap: usize,
) -> PyResult<Vec<(&'a str, usize, &'a str)>> {
    Ok(chunks(py, text, size, overlap)?
        .into_iter()
        .enumerate()
        .map(|(i, part)| (doc_id, i + 1, part))
        .collect())
}

#[pyfunction]
pub(crate) fn knowledge_complete(row: &Value<'_>, size: usize, overlap: usize) -> PyResult<bool> {
    if row.is_none() {
        return Ok(false);
    }
    if size <= overlap {
        return Err(PyValueError::new_err("overlap"));
    }
    let chars = row.get_item(0)?.extract::<usize>()?;
    let expected = 1 + chars.saturating_sub(size).div_ceil(size - overlap);
    Ok(row.get_item(2)?.eq(1)?
        && row.get_item(1)?.eq(expected)?
        && row.get_item(3)?.eq(expected)?)
}

#[pyfunction]
pub(crate) fn knowledge_attached<'py>(
    row: &Value<'py>,
    n: &Bound<'py, PyInt>,
    digest: &str,
    size: usize,
    overlap: usize,
) -> PyResult<Option<Dict<'py>>> {
    let Ok(index) = n.extract::<usize>() else {
        return Ok(None);
    };
    if row.is_none() || index < 1 || size <= overlap {
        return Ok(None);
    }
    let data = row.get_item("text")?;
    if !data.is_truthy()? {
        return Ok(None);
    }
    let Some(start) = (index - 1).checked_mul(size - overlap) else {
        return Ok(None);
    };
    if index > 1 && start.saturating_add(overlap) >= data.len()? {
        return Ok(None);
    }
    let text = data.get_item(pyo3::types::PySlice::new(
        row.py(),
        start as isize,
        start.saturating_add(size) as isize,
        1,
    ))?;
    let part: &str = text.extract()?;
    if hex(Sha256::digest(part.as_bytes()).into()) != digest {
        return Ok(None);
    }
    Ok(Some(
        obj!(row.py(),"doc"=>row.get_item("name")?,"n"=>n,"text"=>text),
    ))
}

#[pyfunction]
pub(crate) fn knowledge_head<'py>(
    rows: &Value<'py>,
    doc_id: &str,
    name: &Value<'py>,
    hit: &Value<'py>,
) -> PyResult<List<'py>> {
    let result = PyList::empty(rows.py());
    for r in rows.try_iter()? {
        let r = r?;
        result.append(hit.call1((name, r.get_item("n")?, r.get_item("text")?, 0., doc_id))?)?;
    }
    Ok(result)
}

#[pyfunction]
pub(super) fn knowledge_embeds<'py>(
    texts: &List<'py>,
    model: &Value<'py>,
    batch: usize,
) -> PyResult<List<'py>> {
    if batch == 0 {
        return Err(PyValueError::new_err("batch"));
    }
    let py = texts.py();
    let out = PyList::empty(py);
    for i in (0..texts.len()).step_by(batch) {
        out.append(obj!(py,"model"=>model,"input"=>texts.get_slice(i,i.saturating_add(batch).min(texts.len()))))?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn knowledge_vectors<'py>(rows: &List<'py>, vectors: &List<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(rows.py());
    for (r, v) in rows.iter().zip(vectors.iter()) {
        out.append((v, r.get_item("id")?))?;
    }
    Ok(out)
}

#[pyfunction]
pub(crate) fn knowledge_rerank<'py>(
    found: &List<'py>,
    src: &Value<'py>,
    cache: &Dict<'py>,
) -> PyResult<Option<List<'py>>> {
    if !src.is_truthy()?
        || !src
            .get_item(0)?
            .call_method1("get", ("rerank_model",))?
            .is_truthy()?
        || found.len() <= 1
        || cache
            .get_item("down")?
            .map(|v| v.is_truthy())
            .transpose()?
            .unwrap_or(false)
    {
        return Ok(None);
    }
    let result = PyList::empty(found.py());
    for row in found {
        result.append(row.get_item(0)?.get_item("text")?)?;
    }
    Ok(Some(result))
}

#[pyfunction]
pub(super) fn lookup_name(mode: &str, query: &str) -> Option<&'static str> {
    if !trim(query).is_empty() {
        return None;
    }
    match mode {
        "mentions" => Some("укажите слово или фразу"),
        "person" | "connections" => Some("укажите фамилию"),
        _ => None,
    }
}

#[pyfunction]
pub(super) fn lookup_period(body: &Value<'_>, today: &Value<'_>) -> PyResult<bool> {
    let start = body.getattr("start")?;
    let end = body.getattr("end")?;
    let days = body.getattr("days")?;
    if body.getattr("mode")?.eq("deadlines")? && !days.is_none() && start.is_none() && end.is_none()
    {
        let delta = body.py().import("datetime")?.getattr("timedelta")?;
        body.setattr("start", today.sub(delta.call1((30,))?)?)?;
        body.setattr("end", today.add(delta.call1((days,))?)?)?;
    }
    Ok(start.is_none() || end.is_none() || start.le(end)?)
}

#[pyfunction]
fn lookup_uploads<'py>(bases: &List<'py>, date_of: &Value<'py>) -> PyResult<()> {
    fill_uploads(bases, |created| date_of.call1((created,)))
}

pub(super) fn fill_uploads<'py>(
    bases: &List<'py>,
    date_of: impl Fn(Value<'py>) -> PyResult<Value<'py>>,
) -> PyResult<()> {
    for base in bases {
        for doc in base.get_item("documents")?.try_iter()? {
            let doc = doc?;
            doc.set_item("uploaded", date_of(doc.get_item("created")?)?)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(crate) fn deadline_keys(cache: &Dict<'_>, pairs: &Value<'_>, maximum: usize) -> PyResult<()> {
    for pair in pairs.try_iter()? {
        cache.set_item(pair?, cache.py().None())?;
        if cache.len() > maximum {
            let key = cache.iter().next().unwrap().0;
            cache.del_item(key)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn knowledge_title(text: &str) -> String {
    compact(text)
}

#[pyfunction]
pub(super) fn knowledge_source<'py>(
    steps: &Value<'py>,
    step: &Value<'py>,
    n: &Value<'py>,
) -> PyResult<Option<(Value<'py>, Value<'py>)>> {
    let (Ok(i), Ok(j)) = (step.extract::<usize>(), n.extract::<usize>()) else {
        return Ok(None);
    };
    let Ok(items) = steps.cast::<PyList>() else {
        return Ok(None);
    };
    if i >= items.len() {
        return Ok(None);
    }
    let item = items.get_item(i)?;
    if !crate::schema::is(&item, &["kind"], "knowledge") {
        return Ok(None);
    }
    let Some(hits) = crate::schema::at(&item, &["hits"]) else {
        return Ok(None);
    };
    let Ok(hits) = hits.cast::<PyList>() else {
        return Ok(None);
    };
    if j >= hits.len() {
        return Ok(None);
    }
    let hit = hits.get_item(j)?;
    let (Some(id), Some(number)) = (
        crate::schema::at(&hit, &["id"]),
        crate::schema::at(&hit, &["n"]),
    ) else {
        return Ok(None);
    };
    Ok(
        (id.is_instance_of::<pyo3::types::PyString>() && number.is_exact_instance_of::<PyInt>())
            .then_some((id, number)),
    )
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(knowledge_source, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_rows, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_complete, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_attached, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_head, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_embeds, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_vectors, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_rerank, m)?)?;
    m.add_function(wrap_pyfunction!(lookup_name, m)?)?;
    m.add_function(wrap_pyfunction!(lookup_period, m)?)?;
    m.add_function(wrap_pyfunction!(lookup_uploads, m)?)?;
    m.add_function(wrap_pyfunction!(deadline_keys, m)?)?;
    m.add_function(wrap_pyfunction!(knowledge_title, m)?)?;
    Ok(())
}
