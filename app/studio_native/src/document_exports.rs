//! Полный комплект Word, выгрузка страниц скана, таблиц и двуязычных документов.
use crate::export::{scan_sections, transcript_word, translation_heads};
use crate::markup::md_plain;
use crate::pdf_layers::pdf_table_parts;
use crate::sheets::grid_csv;
use crate::word::{word_pages, word_pairs, word_text};
use crate::workbook::{
    LINKS, REL, XML, page_text, table_catalog, write_csv_tables, write_workbook,
};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::fmt::Write;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Bytes<'py> = Bound<'py, PyBytes>;
type Download<'py> = (Bytes<'py>, String);

const TYPES: &str = concat!(
    r#"<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">"#,
    r#"<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>"#,
    r#"<Default Extension="xml" ContentType="application/xml"/>"#,
    r#"<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>"#,
    r#"<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>"#,
    r#"<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/></Types>"#
);

static STYLES: LazyLock<String> = LazyLock::new(|| {
    let mut xml = format!(
        r#"{XML}<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>"#
    );
    for (level, size) in [32, 28, 26, 24, 22, 22].into_iter().enumerate() {
        let n = level + 1;
        write!(xml,concat!(
            r#"<w:style w:type="paragraph" w:styleId="Heading{0}"><w:name w:val="heading {0}"/>"#,
            r#"<w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/>"#,
            r#"<w:spacing w:before="240" w:after="80"/><w:outlineLvl w:val="{1}"/></w:pPr>"#,
            r#"<w:rPr><w:b/><w:sz w:val="{2}"/></w:rPr></w:style>"#
        ),n,level,size).unwrap();
    }
    xml.push_str("</w:styles>");
    xml
});

fn package<'py>(
    py: Python<'py>,
    build: impl FnOnce(&Value<'py>) -> PyResult<()>,
) -> PyResult<Bytes<'py>> {
    pack_zip(py, |archive| build(&archive.getattr("writestr")?))
}

pub(crate) fn pack_zip<'py>(
    py: Python<'py>,
    build: impl FnOnce(&Value<'py>) -> PyResult<()>,
) -> PyResult<Bytes<'py>> {
    let output = py.import("io")?.call_method0("BytesIO")?;
    let zip = py.import("zipfile")?;
    let archive = zip.call_method1("ZipFile", (&output, "w", zip.getattr("ZIP_DEFLATED")?))?;
    let result = build(&archive);
    archive.call_method0("close")?;
    result?;
    Ok(output.call_method0("getvalue")?.cast_into::<PyBytes>()?)
}

fn docx(py: Python<'_>, (document, numbering): (String, String)) -> PyResult<Bytes<'_>> {
    package(py, |write| {
        let types = format!("{XML}{TYPES}");
        let links = format!(
            r#"{XML}{LINKS}<Relationship Id="rId1" Type="{REL}/officeDocument" Target="word/document.xml"/></Relationships>"#
        );
        let doc_links = format!(
            r#"{XML}{LINKS}<Relationship Id="rId1" Type="{REL}/styles" Target="styles.xml"/><Relationship Id="rId2" Type="{REL}/numbering" Target="numbering.xml"/></Relationships>"#
        );
        for (path, text) in [
            ("[Content_Types].xml", types.as_str()),
            ("_rels/.rels", &links),
            ("word/_rels/document.xml.rels", &doc_links),
            ("word/document.xml", &document),
            ("word/styles.xml", STYLES.as_str()),
            ("word/numbering.xml", &numbering),
        ] {
            write.call1((path, PyBytes::new(py, text.as_bytes())))?;
        }
        Ok(())
    })
}

#[pyfunction]
pub(super) fn transcript_docx<'py>(
    segments: &Value<'py>,
    title: &str,
    lang: &str,
    english: &Dict<'py>,
    server_word: &Value<'py>,
) -> PyResult<Bytes<'py>> {
    docx(
        segments.py(),
        transcript_word(segments, title, lang, english, server_word)?,
    )
}

#[pyfunction]
pub(super) fn scan_docx<'py>(
    pages: &Value<'py>,
    title: &str,
    lang: &str,
    english: &Dict<'py>,
    server_word: &Value<'py>,
) -> PyResult<Bytes<'py>> {
    let sections = scan_sections(pages, lang, english, server_word)?;
    docx(pages.py(), word_pages(pages.py(), title, sections)?)
}

#[pyfunction]
pub(super) fn text_docx<'py>(
    py: Python<'py>,
    text: &str,
    title: &str,
    markdown: bool,
    rtl: bool,
) -> PyResult<Bytes<'py>> {
    docx(py, word_text(py, title, text, markdown, rtl)?)
}

#[pyfunction]
pub(super) fn pairs_docx<'py>(
    py: Python<'py>,
    pairs: Vec<[String; 2]>,
    title: &str,
    heads: [String; 2],
    markdown: bool,
    rtl: [bool; 2],
) -> PyResult<Bytes<'py>> {
    docx(py, word_pairs(py, title, heads, pairs, markdown, rtl)?)
}

#[pyfunction]
pub(super) fn translation_render<'py>(
    format: &str,
    text: &str,
    stem: &str,
    markdown: bool,
    rtl: [bool; 2],
    pairs: &Value<'py>,
    lang: &str,
) -> PyResult<(Bytes<'py>, &'static str)> {
    let py = pairs.py();
    Ok(match format {
        "bilingual" => {
            let heads = translation_heads(py, lang)?;
            (
                pairs_docx(py, pairs.extract()?, stem, heads, markdown, rtl)?,
                "docx",
            )
        }
        "docx" => (text_docx(py, text, stem, markdown, rtl[1])?, "docx"),
        "txt" if markdown => (PyBytes::new(py, md_plain(py, text)?.as_bytes()), "txt"),
        "txt" => (PyBytes::new(py, text.as_bytes()), "txt"),
        "md" => (PyBytes::new(py, text.as_bytes()), "md"),
        _ => {
            return Err(pyo3::exceptions::PyValueError::new_err(
                "translation format",
            ));
        }
    })
}

#[pyfunction]
pub(super) fn scan_pages_text<'py>(
    pages: &Value<'py>,
    lang: &str,
    english: &Dict<'py>,
    server_word: &Value<'py>,
    markdown: bool,
) -> PyResult<String> {
    page_text(
        pages.py(),
        scan_sections(pages, lang, english, server_word)?,
        markdown,
    )
}

#[pyfunction]
pub(super) fn scan_workbook<'py>(
    grids: &List<'py>,
    title: &str,
    index: &Value<'py>,
    english: bool,
) -> PyResult<Bytes<'py>> {
    package(grids.py(), |write| {
        write_workbook(grids, title, index, english, write)
    })
}

#[pyfunction]
pub(super) fn scan_csv<'py>(
    grids: &List<'py>,
    stem: &str,
    index: &Value<'py>,
    english: bool,
) -> PyResult<Download<'py>> {
    let py = grids.py();
    if grids.len() == 1 {
        let csv = grid_csv(grids.get_item(0)?.cast()?)?;
        return Ok((PyBytes::new(py, &csv), format!("{stem}.csv")));
    }
    let bytes = package(py, |write| {
        write_csv_tables(grids, stem, index, english, write)
    })?;
    Ok((bytes, format!("{stem}.csv.zip")))
}

/// Таблицы распознанных страниц по порядку — сетками (`_grid`).
#[pyfunction]
fn scan_tables<'py>(pages: &Value<'py>) -> PyResult<List<'py>> {
    let tables = table_catalog(pages)?;
    let result = PyList::empty(pages.py());
    for table in tables.iter() {
        result.append(table.get_item(0)?)?;
    }
    Ok(result)
}

#[pyfunction]
fn scan_download<'py>(
    pages: &Value<'py>,
    stem: &str,
    format: &str,
    lang: &str,
    english: &Dict<'py>,
    server_word: &Value<'py>,
    sheet_title: &str,
) -> PyResult<Option<Download<'py>>> {
    let body = match format {
        "csv" | "xlsx" => {
            let tables = table_catalog(pages)?;
            if tables.is_empty() {
                return Ok(None);
            }
            let (grids, index) = pdf_table_parts(&tables)?;
            if format == "csv" {
                return scan_csv(&grids, stem, &index, lang == "en").map(Some);
            }
            scan_workbook(&grids, sheet_title, &index, lang == "en")?
        }
        "docx" => scan_docx(pages, stem, lang, english, server_word)?,
        _ => {
            let text = scan_pages_text(pages, lang, english, server_word, format != "txt")?;
            PyBytes::new(pages.py(), text.as_bytes())
        }
    };
    Ok(Some((body, format!("{stem}.{format}"))))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(transcript_docx, m)?)?;
    m.add_function(wrap_pyfunction!(scan_docx, m)?)?;
    m.add_function(wrap_pyfunction!(text_docx, m)?)?;
    m.add_function(wrap_pyfunction!(pairs_docx, m)?)?;
    m.add_function(wrap_pyfunction!(translation_render, m)?)?;
    m.add_function(wrap_pyfunction!(scan_pages_text, m)?)?;
    m.add_function(wrap_pyfunction!(scan_workbook, m)?)?;
    m.add_function(wrap_pyfunction!(scan_csv, m)?)?;
    m.add_function(wrap_pyfunction!(scan_tables, m)?)?;
    m.add_function(wrap_pyfunction!(scan_download, m)?)?;
    Ok(())
}
