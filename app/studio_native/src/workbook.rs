//! Текст OCR, найденные таблицы и служебные части книги Open XML.
use crate::markup::{Block, md_plain, parse};
use crate::sheets::{Rows, table_grid};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyString};
use std::fmt::Write;

const XML: &str = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>"#;
const REL: &str = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
const LINKS: &str =
    r#"<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">"#;
const TYPES: &str = concat!(
    r#"<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">"#,
    r#"<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>"#,
    r#"<Default Extension="xml" ContentType="application/xml"/>"#,
    r#"<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>"#
);

#[pyfunction]
pub fn workbook_parts(names: Vec<String>) -> (String, String, String, String) {
    let rels = format!(
        r#"{XML}{LINKS}<Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>"#
    );
    let mut types = format!("{XML}{TYPES}");
    let mut book = format!(
        r#"{XML}<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="{REL}"><sheets>"#
    );
    let mut links = format!("{XML}{LINKS}");
    for (n, name) in (1..).zip(names) {
        let name = name
            .replace('&', "&amp;")
            .replace('<', "&lt;")
            .replace('>', "&gt;")
            .replace('"', "&quot;");
        write!(types,r#"<Override PartName="/xl/worksheets/sheet{n}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>"#).unwrap();
        write!(
            book,
            r#"<sheet name="{name}" sheetId="{n}" r:id="rId{n}"/>"#
        )
        .unwrap();
        write!(
            links,
            r#"<Relationship Id="rId{n}" Type="{REL}/worksheet" Target="worksheets/sheet{n}.xml"/>"#
        )
        .unwrap();
    }
    types.push_str("</Types>");
    book.push_str("</sheets></workbook>");
    links.push_str("</Relationships>");
    (types, rels, book, links)
}

fn grid(py: Python<'_>, rows: Rows<String>) -> PyResult<Bound<'_, PyList>> {
    table_grid(
        py,
        rows.into_iter()
            .map(|row| {
                row.into_iter()
                    .map(|(s, c, r, h)| (PyString::new(py, &s), c, r, h))
                    .collect()
            })
            .collect(),
    )
}

#[pyfunction]
pub fn table_index<'py>(
    py: Python<'py>,
    names: Vec<String>,
    index: Vec<(Bound<'py, PyAny>, String)>,
    english: bool,
) -> PyResult<Bound<'py, PyList>> {
    if names.len() != index.len() {
        let err = if names.len() < index.len() {
            "longer"
        } else {
            "shorter"
        };
        return Err(PyValueError::new_err(format!(
            "zip() argument 2 is {err} than argument 1"
        )));
    }
    let header = if english {
        ["Table", "Page", "Caption"]
    } else {
        ["Таблица", "Страница", "Подпись"]
    };
    let mut rows = vec![header.map(|s| (s.to_string(), 1, 1, true)).to_vec()];
    for (name, (page, caption)) in names.into_iter().zip(index) {
        rows.push(vec![
            (name, 1, 1, false),
            (page.str()?.to_string(), 1, 1, false),
            (caption, 1, 1, false),
        ]);
    }
    grid(py, rows)
}

#[pyfunction]
pub fn table_catalog<'py>(pages: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyList>> {
    let py = pages.py();
    let result = PyList::empty(py);
    for (i, page) in pages.try_iter()?.enumerate() {
        let page = page?;
        if !matches!(
            page.get_item("state")?.extract::<&str>(),
            Ok("done" | "layer")
        ) {
            continue;
        }
        let text = page.get_item("text")?;
        if !text.is_truthy()? {
            continue;
        }
        for block in parse(py, text.extract()?)? {
            if let Block::Table(rows, caption) = block {
                let n = page.call_method1("get", ("n", i + 1))?;
                result.append((grid(py, rows)?, n, caption.unwrap_or_default()))?;
            }
        }
    }
    Ok(result)
}

#[pyfunction]
pub fn page_text(
    py: Python<'_>,
    sections: Vec<(String, String, bool)>,
    markdown: bool,
) -> PyResult<String> {
    let mut out = String::new();
    for (i, (name, text, ready)) in sections.into_iter().enumerate() {
        if i != 0 {
            out.push_str("\n\n");
        }
        if markdown {
            out.push_str("## ");
        }
        out.push_str(&name);
        out.push_str("\n\n");
        if ready && !markdown {
            out.push_str(&md_plain(py, &text)?);
        } else {
            out.push_str(&text);
        }
    }
    out.push('\n');
    Ok(out)
}
