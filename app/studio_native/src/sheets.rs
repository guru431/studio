//! Общая сетка HTML/Markdown, листы Excel и CSV.
use pyo3::prelude::*;
use pyo3::types::{PyList, PyString};
use regex::Regex;
use std::fmt::Write;
use std::sync::LazyLock;

pub type Cell<T> = (T, usize, usize, bool);
pub type Rows<T> = Vec<Vec<Cell<T>>>;
pub enum Slot<T> {
    Origin(Cell<T>),
    Up(Cell<T>),
    Covered,
    Empty,
}
use Slot::*;
pub type Grid<T> = Vec<Vec<Slot<T>>>;

// Для rowspan клонируется только ссылка на текст. При превышении лимита
// возвращаем одну ячейку на строку, как при выгрузке повреждённой разметки.
pub fn layout<T: Clone>(rows: Rows<T>, flat: impl Fn(&[Cell<T>]) -> T) -> Grid<T> {
    let limit = 16_384.min(200_000 / rows.len().max(1));
    let mut grid = Vec::with_capacity(rows.len());
    let mut below: Vec<Option<(usize, Cell<T>, bool)>> = vec![];
    let mut width = 0;
    for (r, row) in rows.iter().enumerate() {
        let mut slots = vec![];
        let occupied = |col: usize| {
            below
                .get(col)
                .and_then(|v| v.as_ref())
                .is_some_and(|(end, _, _)| r < *end)
        };
        let mut col = 0;
        for cell in row {
            while occupied(col) {
                col += 1;
            }
            if cell.1 > limit.saturating_sub(col) || col >= limit {
                return rows
                    .iter()
                    .map(|row| vec![Origin((flat(row), 1, 1, false))])
                    .collect();
            }
            let mut cell = cell.clone();
            cell.1 = (1..cell.1)
                .find(|n| occupied(col + n))
                .unwrap_or(cell.1.max(1));
            let span = cell.1;
            slots.push((col, cell));
            col += span;
        }
        let mut result = Vec::with_capacity(col.max(below.len()));
        for place in &below {
            result.push(match place {
                Some((end, c, true)) if *end > r => Up(c.clone()),
                Some((end, _, false)) if *end > r => Covered,
                _ => Empty,
            });
        }
        while matches!(result.last(), Some(Empty)) {
            result.pop();
        }
        for (start, cell) in slots {
            let end = start + cell.1;
            if end > result.len() {
                result.resize_with(end, || Empty);
            }
            if cell.2 > 1 {
                if end > below.len() {
                    below.resize_with(end, || None);
                }
                for (i, v) in below[start..end].iter_mut().enumerate() {
                    *v = Some((r.saturating_add(cell.2), cell.clone(), i == 0));
                }
            }
            for v in &mut result[start + 1..end] {
                *v = Covered;
            }
            result[start] = Origin(cell);
        }
        width = width.max(result.len());
        grid.push(result);
    }
    for row in &mut grid {
        row.resize_with(width, || Empty);
    }
    grid
}

pub fn string_grid(rows: Rows<String>) -> Grid<std::rc::Rc<str>> {
    let rows = rows
        .into_iter()
        .map(|row| {
            row.into_iter()
                .map(|(s, c, r, h)| (std::rc::Rc::<str>::from(s), c, r, h))
                .collect()
        })
        .collect();
    layout(rows, |row| {
        row.iter()
            .map(|c| c.0.as_ref())
            .collect::<Vec<_>>()
            .join("\t")
            .into()
    })
}

/// Общая прямоугольная сетка с учётом colspan, rowspan и предела числа ячеек.
#[pyfunction]
pub fn table_grid<'py>(
    py: Python<'py>,
    rows: Rows<Bound<'py, PyString>>,
) -> PyResult<Bound<'py, PyList>> {
    let grid = layout(rows, |row| {
        PyString::new(
            py,
            &row.iter()
                .map(|c| c.0.to_string_lossy())
                .collect::<Vec<_>>()
                .join("\t"),
        )
    });
    let out = PyList::empty(py);
    let covered = ("covered",).into_pyobject(py)?;
    for row in grid {
        let entries = PyList::empty(py);
        for slot in row {
            match slot {
                Origin(cell) => entries.append(("cell", cell))?,
                Up(cell) => entries.append(("up", cell))?,
                Covered => entries.append(&covered)?,
                Empty => entries.append(py.None())?,
            }
        }
        out.append(entries)?;
    }
    Ok(out)
}

fn origin(slot: &Bound<'_, PyAny>) -> PyResult<Option<(String, usize, usize)>> {
    if slot.is_none() || !slot.get_item(0)?.eq("cell")? {
        return Ok(None);
    }
    let cell = slot.get_item(1)?;
    Ok(Some((
        cell.get_item(0)?.extract()?,
        cell.get_item(1)?.extract()?,
        cell.get_item(2)?.extract()?,
    )))
}

#[pyfunction]
pub fn grid_texts(grid: &Bound<'_, PyList>) -> PyResult<Vec<Vec<String>>> {
    grid.iter()
        .map(|r| {
            r.cast::<PyList>()?
                .iter()
                .map(|s| Ok(origin(&s)?.map(|c| c.0).unwrap_or_default()))
                .collect()
        })
        .collect()
}

pub fn escaped(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            c if c.is_control() => out.push(' '),
            _ => out.push(c),
        }
    }
    out
}

pub(crate) fn column(mut n: usize) -> String {
    let mut chars = vec![];
    loop {
        chars.push((b'A' + (n % 26) as u8) as char);
        if n < 26 {
            break;
        }
        n = n / 26 - 1;
    }
    chars.into_iter().rev().collect()
}

fn numeric(text: &str) -> bool {
    static NUMBER: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^-?(?:0|[1-9]\d{0,14})(?:\.\d+)?$").unwrap());
    NUMBER.is_match(text)
        && text
            .trim_start_matches('-')
            .replace('.', "")
            .trim_matches('0')
            .chars()
            .count()
            <= 15
}

#[pyfunction]
pub fn worksheet(grid: &Bound<'_, PyList>) -> PyResult<String> {
    let mut xml = String::from(
        r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>"#,
    );
    let mut merges = String::new();
    let mut total = 0;
    for (row, r) in grid.iter().zip(1usize..) {
        write!(xml, r#"<row r="{r}">"#).unwrap();
        for (c, slot) in row.cast::<PyList>()?.iter().enumerate() {
            let Some((text, cols, rows)) = origin(&slot)? else {
                continue;
            };
            let rows = rows.min(grid.len() - r + 1);
            let col = column(c);
            if cols > 1 || rows > 1 {
                let last = column(c.saturating_add(cols.saturating_sub(1)));
                let bottom = r.saturating_add(rows.saturating_sub(1));
                write!(merges, r#"<mergeCell ref="{col}{r}:{last}{bottom}"/>"#).unwrap();
                total += 1;
            }
            if numeric(&text) {
                write!(xml, r#"<c r="{col}{r}"><v>{text}</v></c>"#).unwrap();
            } else if !text.is_empty() {
                write!(
                    xml,
                    r#"<c r="{col}{r}" t="inlineStr"><is><t xml:space="preserve">{}</t></is></c>"#,
                    escaped(&text)
                )
                .unwrap();
            }
        }
        xml.push_str("</row>");
    }
    xml.push_str("</sheetData>");
    if total != 0 {
        write!(xml, r#"<mergeCells count="{total}">{merges}</mergeCells>"#).unwrap();
    }
    xml.push_str("</worksheet>");
    Ok(xml)
}

#[pyfunction]
pub fn grid_csv(grid: &Bound<'_, PyList>) -> PyResult<Vec<u8>> {
    let mut out = String::from("\u{feff}");
    for row in grid.iter() {
        let row = row.cast::<PyList>()?;
        for (i, slot) in row.iter().enumerate() {
            if i > 0 {
                out.push(',');
            }
            let text = origin(&slot)?.map(|c| c.0).unwrap_or_default();
            let quote = text.contains([',', '"']) || row.len() == 1 && text.is_empty();
            if quote {
                out.push('"');
            }
            for c in text.chars() {
                if c == '"' {
                    out.push('"');
                }
                out.push(if c.is_control() { ' ' } else { c });
            }
            if quote {
                out.push('"');
            }
        }
        out.push_str("\r\n");
    }
    Ok(out.into_bytes())
}
