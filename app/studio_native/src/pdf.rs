//! Один и тот же план страниц для предпросмотра, PDF и ZIP.
use crate::pages::page_indices;
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use std::collections::HashSet;
type Value<'py> = Bound<'py, PyAny>;
type Page = (usize, usize);
type Part = (String, Vec<Page>);

#[pyfunction]
pub fn pdf_plan<'py>(
    operation: &str,
    counts: Vec<usize>,
    spec: &str,
    stem: &str,
    limit: usize,
    wide: &Value<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    plan_pages(wide.py(), operation, counts, spec, stem, limit, |index| {
        wide.call1((index,))?.extract()
    })
}

pub(crate) fn plan_pages<'py>(
    py: Python<'py>,
    operation: &str,
    counts: Vec<usize>,
    spec: &str,
    stem: &str,
    limit: usize,
    wide: impl Fn(usize) -> PyResult<(f64, f64, i64)>,
) -> PyResult<Bound<'py, PyDict>> {
    let count = *counts
        .first()
        .ok_or_else(|| PyValueError::new_err("pages"))?;
    let too_many = || PyValueError::new_err("many");
    if count == 0
        || counts
            .iter()
            .try_fold(0usize, |sum, n| sum.checked_add(*n))
            .is_none_or(|sum| sum > limit)
    {
        return Err(too_many());
    }
    let mut selected: Vec<_> = (0..count).collect();
    let mut rotated = vec![];
    let mut kept = vec![];
    let mut excluded = vec![];
    let explicit = !trim(spec).is_empty();
    let parts: Vec<Part> = match operation {
        "merge" => vec![(
            "merged.pdf".into(),
            counts
                .iter()
                .enumerate()
                .flat_map(|(i, &n)| (0..n).map(move |j| (i, j)))
                .collect(),
        )],
        "split" => {
            let groups: Vec<Vec<_>> = if explicit {
                spec.split(';')
                    .map(|s| page_indices(s, count))
                    .collect::<PyResult<_>>()?
            } else {
                selected.iter().map(|&i| vec![i]).collect()
            };
            if groups.iter().map(Vec::len).sum::<usize>() > limit {
                return Err(too_many());
            }
            let single = groups.len() == 1;
            groups
                .into_iter()
                .enumerate()
                .map(|(i, g)| {
                    let name = if single {
                        format!("{stem}-pages.pdf")
                    } else {
                        format!("{stem}-{:02}.pdf", i + 1)
                    };
                    (name, g.into_iter().map(|n| (0, n)).collect())
                })
                .collect()
        }
        _ => {
            if matches!(operation, "png" | "text" | "tables" | "spread") && explicit {
                selected = page_indices(spec, count)?;
            }
            let suffix = match operation {
                "spread" => {
                    let mut cuts = Vec::new();
                    for i in selected {
                        let (mut w, mut h, rotation) = wide(i)?;
                        if rotation % 180 != 0 {
                            std::mem::swap(&mut w, &mut h);
                        }
                        if w > 1.15 * h {
                            cuts.push(i);
                        }
                    }
                    if cuts.is_empty() {
                        return Err(PyValueError::new_err(
                            "Среди выбранных страниц нет широких разворотов",
                        ));
                    }
                    cuts.sort_unstable();
                    kept = (0..count)
                        .filter(|n| cuts.binary_search(n).is_err())
                        .map(|n| n + 1)
                        .collect();
                    selected = cuts;
                    "single-pages.pdf"
                }
                "delete" => {
                    excluded = page_indices(spec, count)?;
                    let removed: HashSet<_> = excluded.iter().copied().collect();
                    selected.retain(|n| !removed.contains(n));
                    if selected.is_empty() {
                        return Err(PyValueError::new_err("Оставьте хотя бы одну страницу PDF"));
                    }
                    for n in &mut excluded {
                        *n += 1;
                    }
                    "edited.pdf"
                }
                "rotate" => {
                    rotated = if explicit {
                        page_indices(spec, count)?
                    } else {
                        selected.clone()
                    };
                    "rotated.pdf"
                }
                "compress" => "compressed.pdf",
                "png" => "png.zip",
                "text" => "text.txt",
                "tables" => "tables.xlsx",
                _ => "info",
            };
            vec![(
                format!("{stem}-{suffix}"),
                selected.iter().map(|&i| (0, i)).collect(),
            )]
        }
    };
    Ok(
        obj!(py, "parts" => parts, "picks" => selected, "rotated" => rotated, "kept" => kept,
            "excluded" => excluded),
    )
}

#[pyfunction]
pub fn pdf_preview<'py>(
    operation: &str,
    plan: &Value<'py>,
    right_first: bool,
    angle: i64,
    thumbnail: &Value<'py>,
) -> PyResult<Bound<'py, PyDict>> {
    preview_with(
        operation,
        plan,
        right_first,
        angle,
        |page, side| match side {
            Some(right) => thumbnail.call1((page, right)),
            None => thumbnail.call1((page,)),
        },
    )
}

pub(super) fn preview_with<'py>(
    operation: &str,
    plan: &Value<'py>,
    right_first: bool,
    angle: i64,
    mut thumbnail: impl FnMut(Page, Option<bool>) -> PyResult<Value<'py>>,
) -> PyResult<Bound<'py, PyDict>> {
    let py = plan.py();
    let parts = PyList::empty(py);
    for (name, refs) in plan.get_item("parts")?.extract::<Vec<Part>>()? {
        let first = *refs.first().ok_or_else(|| PyValueError::new_err("pages"))?;
        let labels: Vec<_> = refs
            .iter()
            .map(|&(i, n)| {
                if operation == "merge" {
                    format!("{} · {}", i + 1, n + 1)
                } else {
                    (n + 1).to_string()
                }
            })
            .collect();
        let images = PyList::empty(py);
        if operation == "spread" {
            for side in [right_first, !right_first] {
                images.append(thumbnail(first, Some(side))?)?;
            }
        } else {
            images.append(thumbnail(first, None)?)?;
            if let Some(&last) = refs.last().filter(|p| **p != first) {
                images.append(thumbnail(last, None)?)?;
            }
        }
        parts.append(obj!(py, "name" => name, "pages" => labels, "images" => images))?;
    }
    let out = obj!(py, "excluded" => plan.get_item("excluded")?, "right_first" => right_first,
        "kept" => plan.get_item("kept")?, "parts" => parts);
    if operation == "rotate" {
        let rotated = plan.get_item("rotated")?.extract::<Vec<usize>>()?;
        out.set_item(
            "rotated",
            rotated.into_iter().map(|n| n + 1).collect::<Vec<_>>(),
        )?;
        out.set_item("angle", angle)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn pdf_info<'py>(
    py: Python<'py>,
    pages: Vec<(Bound<'py, PyString>, bool)>,
    size: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let (mut scan, mut text) = (0, 0);
    for (layer, wanted) in &pages {
        if *wanted {
            scan += 1;
        } else if layer.len()? > 0 {
            text += 1;
        }
    }
    Ok(
        obj!(py, "pages" => pages.len(), "size" => size, "scan_pages" => scan, "text_pages" => text,
            "other_pages" => pages.len()-scan-text),
    )
}

#[pyfunction]
pub fn layer_text<'py>(
    layer: &Value<'py>,
    picks: Vec<usize>,
    limit: usize,
) -> PyResult<Bound<'py, pyo3::types::PyBytes>> {
    let mut text = String::new();
    for (pos, i) in picks.into_iter().enumerate() {
        if pos > 0 {
            text.push_str("\n\n");
        }
        text.push_str(layer.get_item(i)?.get_item(0)?.extract::<&str>()?);
    }
    if trim(&text).is_empty() {
        return Err(PyValueError::new_err(
            "Нет текстового слоя. Распознайте страницы в «Сканах».",
        ));
    }
    if limit > 0 {
        if let Some((i, _)) = text.char_indices().nth(limit) {
            text.truncate(i);
        }
    }
    Ok(pyo3::types::PyBytes::new(layer.py(), text.as_bytes()))
}
