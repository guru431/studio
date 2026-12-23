//! Векторы имеют тот же формат, что array('f') CPython. Размерность задаёт модель.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyFloat, PyInt, PyList};
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

#[pyfunction]
pub fn pack<'py>(
    py: Python<'py>,
    values: &Bound<'py, PyList>,
    norm: f64,
) -> PyResult<Bound<'py, PyBytes>> {
    if !norm.is_finite() || norm <= 0.0 || values.is_empty() {
        return Err(PyValueError::new_err("shape"));
    }
    PyBytes::new_with(py, values.len() * 4, |buf| {
        for (v, dest) in values.iter().zip(buf.chunks_exact_mut(4)) {
            if !(v.is_exact_instance_of::<PyFloat>() || v.is_exact_instance_of::<PyInt>()) {
                return Err(PyValueError::new_err("shape"));
            }
            let unit = (v.extract::<f64>()? / norm) as f32;
            if !unit.is_finite() {
                return Err(PyValueError::new_err("shape"));
            }
            dest.copy_from_slice(&unit.to_ne_bytes());
        }
        Ok(())
    })
}

fn floats(raw: &[u8]) -> impl Iterator<Item = f64> + '_ {
    raw.chunks_exact(4)
        .map(|s| f32::from_ne_bytes(s.try_into().unwrap()) as f64)
}

// Как sum() для float в CPython 3.13/3.14. Простое сложение меняет порядок почти равных оценок.
fn score(query: &[f64], raw: &[u8]) -> f64 {
    let (mut sum, mut correction) = (0.0_f64, 0.0_f64);
    for (a, b) in query.iter().zip(floats(raw)) {
        let v = a * b;
        let next = sum + v;
        correction += if sum.abs() >= v.abs() {
            (sum - next) + v
        } else {
            (v - next) + sum
        };
        sum = next;
    }
    sum + correction
}

fn descending(a: &(f64, i64), b: &(f64, i64)) -> std::cmp::Ordering {
    b.0.total_cmp(&a.0).then_with(|| b.1.cmp(&a.1))
}

#[pyfunction]
pub fn nearest(
    py: Python<'_>,
    query: &[u8],
    rows: &Bound<'_, PyAny>,
    limit: usize,
) -> PyResult<Vec<i64>> {
    if query.len() & 3 != 0 {
        return Err(PyValueError::new_err("vector size"));
    }
    let q = floats(query).collect::<Vec<_>>();
    let mut scores = Vec::new();
    let mut rows = rows.try_iter()?;
    // Курсор SQLite остаётся в своём потоке. Ссылки на неизменяемые bytes живут до конца пачки.
    let mut batch = Vec::with_capacity(256);
    loop {
        batch.clear();
        for row in rows.by_ref().take(256) {
            let row = row?;
            let raw = row.get_item(1)?.cast_into::<PyBytes>()?;
            if raw.as_bytes().len() & 3 != 0 {
                return Err(PyValueError::new_err("vector size"));
            }
            batch.push((row.get_item(0)?.extract::<i64>()?, raw));
        }
        let refs: Vec<_> = batch
            .iter()
            .map(|(id, buf)| (*id, buf.as_bytes()))
            .filter(|(_, raw)| raw.len() == query.len())
            .collect();
        py.detach(|| {
            scores.extend(refs.iter().map(|(id, v)| (score(&q, v), *id)));
            if scores.len() > limit {
                scores.select_nth_unstable_by(limit, descending);
                scores.truncate(limit);
            }
        });
        if batch.len() < 256 {
            break;
        }
    }
    scores.sort_unstable_by(descending);
    Ok(scores.into_iter().map(|(_, id)| id).collect())
}

#[pyfunction]
pub fn fuse(rankings: Vec<Vec<i64>>, k: u32, limit: usize) -> Vec<(i64, f64)> {
    let mut order = Vec::new();
    let mut scores = HashMap::new();
    for ranking in rankings {
        for (rank, id) in ranking.into_iter().enumerate() {
            let score = scores.entry(id).or_insert_with(|| {
                order.push(id);
                0.0
            });
            *score += 1.0 / (k as f64 + (rank + 1) as f64);
        }
    }
    // Стабильность при равных баллах: первым идёт встретившийся раньше в BM25.
    order.sort_by(|a, b| scores[b].total_cmp(&scores[a]));
    order
        .into_iter()
        .take(limit)
        .map(|id| (id, scores[&id]))
        .collect()
}

#[pyfunction]
pub fn chunks<'a>(
    py: Python<'_>,
    text: &'a str,
    size: usize,
    overlap: usize,
) -> PyResult<Vec<&'a str>> {
    if size <= overlap {
        return Err(PyValueError::new_err("overlap"));
    }
    Ok(py.detach(|| {
        let mut parts = Vec::new();
        let mut tail = text;
        while !tail.is_empty() {
            let mut chars = tail.char_indices();
            let Some((end, _)) = chars.nth(size) else {
                parts.push(tail);
                break;
            };
            let part = &tail[..end];
            parts.push(part);
            let start = part
                .char_indices()
                .rev()
                .take(overlap)
                .last()
                .map_or(end, |(i, _)| i);
            tail = &tail[start..];
        }
        parts
    }))
}

static WORDS: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{L}\p{N}]+").unwrap());

fn words(text: &str) -> impl Iterator<Item = &str> {
    WORDS.find_iter(text).map(|m| m.as_str())
}

#[pyfunction]
pub fn fts_query(text: &str, limit: usize, knowledge: bool) -> String {
    let clean = text.replace('ё', "е").replace('Ё', "Е");
    if knowledge {
        let mut seen = HashSet::new();
        return words(&clean)
            .filter(|w| w.chars().nth(1).is_some() && seen.insert(*w))
            .take(limit)
            .map(|w| format!("\"{w}\"*"))
            .collect::<Vec<_>>()
            .join(" OR ");
    }
    let mut clauses = Vec::new();
    let mut parts = clean.split('"');
    while let Some(plain) = parts.next() {
        clauses.extend(words(plain).map(|w| format!("\"{w}\"*")));
        if let Some(phrase) = parts.next() {
            if parts.clone().next().is_none() {
                clauses.extend(words(phrase).map(|w| format!("\"{w}\"*")));
            } else {
                let phrase = words(phrase).collect::<Vec<_>>().join(" ");
                if !phrase.is_empty() {
                    clauses.push(format!("\"{phrase}\""));
                }
            }
        }
    }
    clauses.truncate(limit);
    clauses.join(" AND ")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cancellation_and_equal_scores() {
        let bytes = [1e30_f32, 1.0, -1e30].map(f32::to_ne_bytes).concat();
        assert_eq!(score(&[1.; 3], &bytes), 1.);
        let mut tied = [(0., 1), (0., 3), (0., 2)];
        tied.sort_unstable_by(descending);
        assert_eq!(tied.map(|(_, id)| id), [3, 2, 1]);
        let ranks = fuse(vec![vec![2, 3], vec![3, 2]], 60, 2);
        assert_eq!(ranks[0].0, 2);
    }

    #[test]
    fn fts_separates_quoting_from_search_syntax() {
        assert_eq!(
            fts_query("Ёж \"два слова\" (a*)", 2, false),
            "\"Еж\"* AND \"два слова\""
        );
        assert_eq!(
            fts_query("Ёж OR \"ёж\" Ёж _ а", 5, true),
            "\"Еж\"* OR \"OR\"* OR \"еж\"*"
        );
    }
}
