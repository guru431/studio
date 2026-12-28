//! План слайдов и таблиц до передачи в python-pptx и openpyxl, имена записей ZIP.
use crate::text::{lines, space, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

type Slide = (bool, String, String, Vec<(usize, String)>, Option<String>);

#[derive(Default)]
struct Deck {
    cover: bool,
    slides: Vec<Slide>,
    title: String,
    notes: Vec<String>,
    body: Vec<(usize, String)>,
    picture: Option<String>,
}

impl Deck {
    fn flush(&mut self) -> PyResult<()> {
        if self.slides.len() >= 120 {
            return Err(PyValueError::new_err(
                "больше 120 слайдов — сократите текст",
            ));
        }
        let cover = self.cover && self.slides.is_empty() && self.picture.is_none();
        let title = if self.title.is_empty() {
            (self.slides.len() + 1).to_string()
        } else {
            self.title.clone()
        };
        self.slides.push((
            cover,
            title,
            self.notes.join("\n"),
            std::mem::take(&mut self.body),
            self.picture.take(),
        ));
        self.notes.clear();
        Ok(())
    }
}

#[pyfunction]
pub fn slide_plan(
    text: &str,
    heading: &str,
    available: &Bound<'_, PyAny>,
    wrap: &Bound<'_, PyAny>,
) -> PyResult<Vec<Slide>> {
    static IMAGE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^!\[[^\]]*\]\(([^)]+)\)$").unwrap());
    let mut deck = Deck {
        cover: !heading.is_empty()
            || text.split_inclusive('\n').any(|s| {
                s.strip_prefix("##")
                    .and_then(|v| v.chars().next())
                    .is_some_and(space)
            }),
        title: heading.chars().take(90).collect(),
        ..Deck::default()
    };
    for mut line in lines(text) {
        let s = trim(line);
        if s.is_empty() {
            continue;
        }
        if let Some(note) = ["> ", "Notes:", "Заметки:"]
            .iter()
            .find_map(|p| line.strip_prefix(p))
        {
            deck.notes.push(trim(note).to_owned());
            continue;
        }
        if let Some(m) = IMAGE.captures(s) {
            let name = &m[1];
            if !available.contains(name)? {
                return Err(PyValueError::new_err(
                    "добавьте иллюстрацию с указанным именем",
                ));
            }
            if deck.picture.is_some() {
                deck.flush()?;
            }
            deck.picture = Some(name.to_owned());
            if deck.title.is_empty() {
                deck.title = name.chars().take(90).collect();
            }
            continue;
        }
        if s == "---" {
            if !deck.title.is_empty() {
                deck.flush()?;
                deck.title.clear();
            }
            continue;
        }
        if deck.title.is_empty() || line.starts_with('#') {
            if !deck.title.is_empty() {
                deck.flush()?;
            }
            let heading = line.trim_matches(['#', ' ']);
            deck.title = heading.chars().take(90).collect();
            line = &heading[deck.title.len()..];
        }
        let level = (line.chars().take_while(|&c| space(c)).count() / 2).min(4);
        let s = trim(line);
        let body = s
            .strip_prefix(['-', '*'])
            .filter(|tail| tail.starts_with(space))
            .map_or(s, trim);
        if body.is_empty() {
            continue;
        }
        for part in wrap.call1((body, 54))?.try_iter()? {
            if deck.body.len() == 9 {
                deck.flush()?;
            }
            deck.body.push((level, part?.extract()?));
        }
    }
    if deck.title.is_empty() {
        return Err(PyValueError::new_err("нет текста для презентации"));
    }
    deck.flush()?;
    Ok(deck.slides)
}

#[pyfunction]
pub fn slide_picture(
    sizes: &Bound<'_, PyDict>,
    picture: &str,
    length: usize,
    maximum: usize,
    size: (f64, f64),
) -> PyResult<(f64, f64, f64, f64)> {
    sizes.set_item(picture, length)?;
    let mut left = maximum;
    for (_, value) in sizes {
        left = left
            .checked_sub(value.extract()?)
            .ok_or_else(|| PyValueError::new_err("слишком большой объём распакованных данных"))?;
    }
    let (w, h) = size;
    let scale = (4.4 / w).min(4.8 / h);
    let (w, h) = (w * scale, h * scale);
    Ok((10.2 - w / 2., 4.15 - h / 2., w, h))
}

#[pyfunction]
pub fn sheet_plan<'py>(
    rows: &Bound<'py, PyAny>,
    title: &str,
    maximum: usize,
) -> PyResult<(Bound<'py, PyList>, Vec<usize>)> {
    if title.chars().count() > 31 || title.contains(['\\', '/', '?', '*', ':', '[', ']']) {
        return Err(PyValueError::new_err("проверьте имя листа Excel"));
    }
    let out = PyList::empty(rows.py());
    let mut widths = Vec::new();
    let mut count = 0usize;
    for (i, row) in rows.try_iter()?.enumerate() {
        let row = row?;
        let n = row.len()?;
        count = count.saturating_add(n);
        if count > maximum || n > 16384 {
            return Err(PyValueError::new_err("слишком большая таблица"));
        }
        for (j, cell) in row.try_iter()?.enumerate() {
            let v = cell?;
            if v.is_instance_of::<PyString>() && v.len()? > 32767 {
                return Err(PyValueError::new_err("слишком длинный текст ячейки"));
            }
            if i < 100 {
                if widths.len() <= j {
                    widths.push(13);
                }
                widths[j] = widths[j].max(v.str()?.len()? + 3).min(60);
            }
        }
        out.append(row)?;
    }
    Ok((out, widths))
}

#[pyclass]
pub struct PackageNames {
    seen: HashSet<String>,
    limit: usize,
    remaining: usize,
}

#[pymethods]
impl PackageNames {
    #[new]
    pub(crate) fn new(limit: usize, expanded: usize) -> Self {
        Self {
            seen: HashSet::new(),
            limit,
            remaining: expanded,
        }
    }

    #[getter]
    pub(crate) fn count(&self) -> usize {
        self.seen.len()
    }

    pub(crate) fn add(&mut self, py: Python<'_>, name: &str, length: usize) -> PyResult<String> {
        let name = name.replace('\\', "/");
        if name.contains([':', '\0']) || name.split('/').any(|s| matches!(s, "" | "." | "..")) {
            return Err(PyValueError::new_err("недопустимый путь в архиве"));
        }
        let key = if name.is_ascii() {
            name.to_ascii_lowercase()
        } else {
            PyString::new(py, &name)
                .call_method0("casefold")?
                .extract()?
        };
        if length > self.remaining || self.count() >= self.limit || !self.seen.insert(key) {
            return Err(PyValueError::new_err(
                "слишком много данных или повтор имени",
            ));
        }
        self.remaining -= length;
        Ok(name)
    }
}
