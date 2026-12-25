//! Последовательность частей PPTX и EPUB, заголовок книги и границы выдачи.
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyInt;
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

#[pyfunction]
pub fn slide_paths(py: Python<'_>, paths: Vec<String>) -> PyResult<Vec<String>> {
    static PAGE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^ppt/slides/slide(\d+)\.xml$").unwrap());
    let mut pages = Vec::new();
    for path in paths {
        if let Some(cap) = PAGE.captures(&path) {
            // Цифры в ZIP могут быть не ASCII, а номера длиннее u64.
            let number = py
                .get_type::<PyInt>()
                .call1((&cap[1],))?
                .str()?
                .to_str()?
                .to_owned();
            pages.push((number, path));
        }
    }
    pages.sort_by(|a, b| a.0.len().cmp(&b.0.len()).then_with(|| a.0.cmp(&b.0)));
    Ok(pages.into_iter().map(|(_, path)| path).collect())
}

#[pyfunction]
pub fn slide_order(
    py: Python<'_>,
    pages: Vec<String>,
    links: Vec<(Option<String>, String)>,
    ids: Vec<Option<String>>,
) -> PyResult<Vec<String>> {
    let norm = py.import("posixpath")?.getattr("normpath")?;
    let mut lookup = HashMap::new();
    for (id, target) in links {
        lookup.insert(
            id,
            norm.call1((format!("ppt/{target}"),))?
                .extract::<String>()?,
        );
    }
    let order: Option<Vec<_>> = ids.into_iter().map(|id| lookup.get(&id).cloned()).collect();
    if let Some(order) = order {
        if !order.is_empty()
            && order.iter().collect::<HashSet<_>>() == pages.iter().collect::<HashSet<_>>()
        {
            return Ok(order);
        }
    }
    Ok(pages)
}

#[pyfunction]
pub fn slide_notes(
    py: Python<'_>,
    names: &Bound<'_, PyAny>,
    links: Vec<(String, Option<String>)>,
) -> PyResult<Vec<String>> {
    let norm = py.import("posixpath")?.getattr("normpath")?;
    let mut out = vec![];
    for (kind, target) in links {
        if !kind.ends_with("/notesSlide") {
            continue;
        }
        let path = target.ok_or_else(|| PyValueError::new_err("notes"))?;
        let path = norm
            .call1((format!("ppt/slides/{path}"),))?
            .extract::<String>()?;
        if path.starts_with("ppt/notesSlides/") && names.contains(&path)? {
            out.push(path);
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn epub_pages(
    root: &str,
    items: &Bound<'_, PyAny>,
    ids: Vec<Option<String>>,
) -> PyResult<Vec<String>> {
    let py = items.py();
    let path = py.import("posixpath")?;
    let folder = path.call_method1("dirname", (root,))?;
    let unquote = py.import("urllib.parse")?.getattr("unquote")?;
    let mut seen = HashSet::new();
    let mut pages = vec![];
    for id in ids {
        let missing = || PyValueError::new_err("В оглавлении EPUB отсутствует ссылка на раздел");
        let id = id.filter(|s| !s.is_empty()).ok_or_else(missing)?;
        let href = items.call_method1("get", (id,))?;
        if !href.is_truthy()? {
            return Err(missing());
        }
        let full = path.call_method1("join", (&folder, unquote.call1((href,))?))?;
        let name = path
            .call_method1("normpath", (full,))?
            .extract::<String>()?;
        if seen.insert(name.clone()) {
            pages.push(name);
        }
    }
    Ok(pages)
}

#[pyfunction]
pub fn book_header(title: Option<String>, authors: Vec<Option<String>>) -> String {
    title
        .into_iter()
        .chain(authors.into_iter().flatten())
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" · ")
}

#[pyfunction]
pub fn reading_text(
    body: &str,
    header: &str,
    djvu: bool,
    limit: i64,
    maximum: i64,
) -> PyResult<String> {
    if !(1..=maximum).contains(&limit) {
        return Err(PyValueError::new_err("проверьте предел символов"));
    }
    let mut text = if header.is_empty() {
        body.into()
    } else {
        format!("{header}\n\n{body}")
    };
    if djvu {
        let pages = text.matches('\x0c').count()
            + usize::from(!trim(text.rsplit('\x0c').next().unwrap_or_default()).is_empty());
        text = format!(
            "DjVu · {} стр.\n{}",
            pages.max(1),
            if trim(&text).is_empty() {
                "Скан без текстового слоя"
            } else {
                &text
            }
        );
    }
    if let Some((index, _)) = text.char_indices().nth(limit as usize) {
        text.truncate(index);
    }
    Ok(text)
}
