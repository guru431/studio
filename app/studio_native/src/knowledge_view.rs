//! Представление видимых баз, тексты индекса и порядок результатов поиска.
//! Сеансы, проверка доступа, ключи шифрования и обращения к БД остаются на сервере.
use crate::instructions::knowledge_text;
use crate::records::mask_columns;
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet};
use regex::Regex;
use std::fmt::Write;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type Ranked<'py> = Vec<(Value<'py>, f64)>;

#[pyfunction]
pub fn knowledge_settings<'py>(
    previous: &Value<'py>,
    connection: &Value<'py>,
    embed: &str,
    rerank: Option<&str>,
) -> PyResult<(Option<Dict<'py>>, bool)> {
    if connection.is_none() {
        return Ok((None, false));
    }
    let embed = trim(embed);
    if embed.is_empty() {
        return Err(PyValueError::new_err("укажите модель эмбеддингов"));
    }
    let rerank = rerank.map(trim).filter(|v| !v.is_empty());
    let rebuild = !previous.is_truthy()?
        || !previous
            .call_method1("get", ("connection_id",))?
            .eq(connection)?
        || !previous.call_method1("get", ("embed_model",))?.eq(embed)?;
    Ok((
        Some(
            obj!(previous.py(), "connection_id"=>connection,"embed_model"=>embed,"rerank_model"=>rerank),
        ),
        rebuild,
    ))
}

#[pyfunction]
pub fn knowledge_documents<'py>(rows: &Value<'py>) -> PyResult<Vec<Dict<'py>>> {
    rows.try_iter()?.map(|row|{
        let row=row?;
        Ok(obj!(row.py(),"id"=>row.get_item("id")?,"name"=>row.get_item("name")?,
            "chars"=>row.get_item("chars")?,"state"=>row.get_item("state")?,"created"=>row.get_item("created")?))
    }).collect()
}

#[pyfunction]
pub fn knowledge_base<'py>(
    row: &Value<'py>,
    documents: &Value<'py>,
    groups: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let output = obj!(row.py(),"id"=>row.get_item("id")?,"name"=>row.get_item("name")?,
        "shared"=>row.get_item("user_id")?.is_none(),"created"=>row.get_item("created")?,"documents"=>documents);
    if !groups.is_none() {
        let ids = groups
            .try_iter()?
            .map(|r| r?.get_item(0))
            .collect::<PyResult<Vec<_>>>()?;
        output.set_item("groups", ids)?;
    }
    Ok(output)
}

#[pyfunction]
pub fn knowledge_visible<'py>(
    requested: &Value<'py>,
    rows: &Value<'py>,
) -> PyResult<Vec<Value<'py>>> {
    let found = PySet::empty(requested.py())?;
    for row in rows.try_iter()? {
        found.add(row?.get_item(0)?)?;
    }
    let mut ids = Vec::new();
    for key in requested.try_iter()? {
        let key = key?;
        if found.contains(&key)? {
            found.discard(&key)?;
            ids.push(key);
        }
    }
    Ok(ids)
}

#[pyfunction]
pub fn knowledge_pdf(pages: &Value<'_>) -> PyResult<String> {
    let mut text = String::new();
    for (i, page) in pages.try_iter()?.enumerate() {
        let page = page?;
        if !page.is_truthy()? {
            continue;
        }
        if !text.is_empty() {
            text.push_str("\n\n");
        }
        write!(text, "[стр. {}]\n{}", i + 1, page.extract::<&str>()?).unwrap();
    }
    Ok(text)
}

#[pyfunction]
pub fn knowledge_mask(
    py: Python<'_>,
    text: &str,
    workbook: bool,
) -> PyResult<(String, Vec<String>)> {
    // Граница слова Python допускает перед меткой знаки комбинирования,
    // поэтому проверяем только буквы, числа и нижнее подчёркивание.
    static PASSWORD: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?:^|[^\p{L}\p{N}_])(?i:пароль|password)[ \t]*[:=][ \t]*([^\t\n\r]+)").unwrap()
    });
    let (source, mut values) = if workbook {
        mask_columns(py, text)?
    } else {
        (text.to_owned(), Vec::new())
    };
    py.detach(move || {
        let mut out = String::new();
        let mut index = 0;
        for captures in PASSWORD.captures_iter(&source) {
            let value = captures.get(1).unwrap();
            values.push(value.as_str().to_owned());
            out.push_str(&source[index..value.start()]);
            write!(out, "⟦•••• {}⟧", values.len()).unwrap();
            index = value.end();
        }
        if index == 0 {
            return Ok((source, values));
        }
        out.push_str(&source[index..]);
        Ok((out, values))
    })
}

// Закрепляем порядок RRF независимо от порядка строк, полученных из SQLite.
#[pyfunction]
pub fn knowledge_candidates<'py>(best: &Dict<'py>, rows: &Value<'py>) -> PyResult<Ranked<'py>> {
    let index = PyDict::new(rows.py());
    for row in rows.try_iter()? {
        let row = row?;
        index.set_item(row.get_item("id")?, row)?;
    }
    let mut found = Vec::new();
    for (key, score) in best {
        if let Some(row) = index.get_item(key)? {
            found.push((row, score.extract()?));
        }
    }
    Ok(found)
}

#[pyfunction]
pub fn knowledge_hits<'py>(
    mut found: Ranked<'py>,
    scores: &Value<'py>,
    docs: &Value<'py>,
    limit: &Value<'py>,
    hit: &Value<'py>,
) -> PyResult<Vec<Value<'py>>> {
    if !scores.is_none() {
        let scores = scores.extract::<Vec<f64>>()?;
        found.truncate(scores.len());
        for ((_, score), updated) in found.iter_mut().zip(scores) {
            *score = updated;
        }
        found.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
    }
    let stop = slice_stop(limit, found.len())?;
    found
        .into_iter()
        .take(stop)
        .map(|(row, score)| {
            let id = row.get_item("doc_id")?;
            hit.call1((
                docs.get_item(&id)?,
                row.get_item("n")?,
                row.get_item("text")?,
                score,
                id,
            ))
        })
        .collect()
}

fn slice_stop(limit: &Value<'_>, len: usize) -> PyResult<usize> {
    if limit.is_none() {
        return Ok(len);
    }
    let n = limit.extract::<isize>()?;
    Ok(if n < 0 {
        len.saturating_sub(n.unsigned_abs())
    } else {
        (n as usize).min(len)
    })
}

#[pyfunction]
pub fn knowledge_subset<'py>(
    hits: &Value<'py>,
    dates: &Value<'py>,
    limit: Option<usize>,
    current: &Value<'py>,
) -> PyResult<Vec<Value<'py>>> {
    let mut ranked = Vec::new();
    for hit in hits.try_iter()? {
        let hit = hit?;
        let key = hit.getattr("doc_id")?;
        let day = if limit.is_some() {
            dates.get_item(&key)?.extract::<String>()?
        } else {
            String::new()
        };
        ranked.push((day, key, hit));
    }
    if let Some(n) = limit {
        ranked.sort_by(|a, b| b.0.cmp(&a.0));
        ranked.truncate(n);
    }
    let mut selected = Vec::new();
    for (_, key, hit) in ranked {
        if current.contains(key)? {
            selected.push(hit);
        }
    }
    Ok(selected)
}

#[pyfunction]
pub fn knowledge_snippets(hits: &Value<'_>, excerpts: bool, block: bool) -> PyResult<String> {
    let mut rows = Vec::new();
    for hit in hits.try_iter()? {
        let hit = hit?;
        rows.push((
            hit.getattr("doc_name")?.extract()?,
            hit.getattr("n")?.extract()?,
            hit.getattr("text")?.extract()?,
        ));
    }
    let text = knowledge_text(rows, excerpts);
    Ok(if block && !text.is_empty() {
        format!("<knowledge>\n{text}</knowledge>\n\n")
    } else {
        text
    })
}
