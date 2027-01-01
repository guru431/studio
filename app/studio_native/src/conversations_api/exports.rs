//! Общие настройки и подписи выгрузок, сборка документов без промежуточного Python-кода.
use super::{Dict, List, or_none};
use crate::document_exports::{
    pairs_docx, scan_csv, scan_docx, scan_pages_text, scan_workbook, text_docx, transcript_docx,
};
use crate::export::{table_heading, transcript_captions, transcript_txt};
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyTuple};

type Bytes<'py> = Bound<'py, PyBytes>;

#[pyfunction]
#[pyo3(signature=(text,lang,*values))]
fn export_word<'py>(
    text: &Obj<'py>,
    lang: &str,
    values: &Bound<'py, PyTuple>,
) -> PyResult<Obj<'py>> {
    let template = if lang == "en" {
        text.py()
            .import("exports")?
            .getattr("ENGLISH")?
            .get_item(text)?
    } else {
        text.clone()
    };
    template.call_method1("format", values)
}

#[pyfunction]
fn export_server_word<'py>(text: &Obj<'py>, lang: &str) -> PyResult<Obj<'py>> {
    if lang == "en" {
        text.py()
            .import("i18n_words")?
            .call_method1("message", (text,))
    } else {
        Ok(text.clone())
    }
}

pub(super) fn labels(py: Python<'_>) -> PyResult<(Dict<'_>, Obj<'_>)> {
    let app = py.import("exports")?;
    Ok((
        app.getattr("ENGLISH")?.cast_into()?,
        app.getattr("server_word")?,
    ))
}

#[pyfunction]
#[pyo3(signature=(segments,lang="ru"))]
fn export_transcript_text(segments: &Obj<'_>, lang: &str) -> PyResult<String> {
    let (english, word) = labels(segments.py())?;
    transcript_txt(segments, lang, &english, &word)
}

#[pyfunction]
#[pyo3(signature=(segments,raw=None,lang="ru"))]
fn export_transcript_srt<'py>(
    segments: &Obj<'py>,
    raw: Option<Obj<'py>>,
    lang: &str,
) -> PyResult<String> {
    let py = segments.py();
    let app = py.import("exports")?;
    let (english, word) = labels(py)?;
    let raw = match raw {
        Some(data) if data.is_truthy()? => data,
        _ => PyTuple::empty(py).into_any(),
    };
    let limits = (
        app.getattr("SRT_MAX_SEC")?.extract()?,
        app.getattr("SRT_MAX_CHARS")?.extract()?,
    );
    transcript_captions(segments, &raw, limits, lang, &english, &word)
}

#[pyfunction]
#[pyo3(signature=(segments,title,lang="ru"))]
fn export_transcript_docx<'py>(
    segments: &Obj<'py>,
    title: &str,
    lang: &str,
) -> PyResult<Bytes<'py>> {
    let (english, word) = labels(segments.py())?;
    transcript_docx(segments, title, lang, &english, &word)
}

#[pyfunction]
#[pyo3(signature=(md,*,with_captions=false))]
fn export_blocks<'py>(py: Python<'py>, md: &str, with_captions: bool) -> PyResult<List<'py>> {
    crate::markup::document_blocks(py, md, with_captions)
}

#[pyfunction]
#[pyo3(signature=(pages,lang="ru"))]
fn export_scan_txt(pages: &Obj<'_>, lang: &str) -> PyResult<String> {
    let (english, word) = labels(pages.py())?;
    scan_pages_text(pages, lang, &english, &word, false)
}

#[pyfunction]
#[pyo3(signature=(pages,lang="ru"))]
fn export_scan_md(pages: &Obj<'_>, lang: &str) -> PyResult<String> {
    let (english, word) = labels(pages.py())?;
    scan_pages_text(pages, lang, &english, &word, true)
}

#[pyfunction]
#[pyo3(signature=(pages,title,lang="ru"))]
fn export_scan_docx<'py>(pages: &Obj<'py>, title: &str, lang: &str) -> PyResult<Bytes<'py>> {
    let (english, word) = labels(pages.py())?;
    scan_docx(pages, title, lang, &english, &word)
}

#[pyfunction]
#[pyo3(signature=(text,title,markdown=true,rtl=false))]
fn export_text_docx<'py>(
    py: Python<'py>,
    text: &str,
    title: &str,
    markdown: bool,
    rtl: bool,
) -> PyResult<Bytes<'py>> {
    text_docx(py, text, title, markdown, rtl)
}

#[pyfunction]
#[pyo3(signature=(pairs,title,heads,markdown=true,rtl=(false,false)))]
fn export_pairs_docx<'py>(
    py: Python<'py>,
    pairs: Vec<[String; 2]>,
    title: &str,
    heads: [String; 2],
    markdown: bool,
    rtl: (bool, bool),
) -> PyResult<Bytes<'py>> {
    pairs_docx(py, pairs, title, heads, markdown, [rtl.0, rtl.1])
}

#[pyfunction]
#[pyo3(signature=(grids,lang="ru",*,index=None))]
fn export_xlsx<'py>(
    grids: &List<'py>,
    lang: &str,
    index: Option<Obj<'py>>,
) -> PyResult<Bytes<'py>> {
    let py = grids.py();
    scan_workbook(
        grids,
        &table_heading(py, lang)?,
        &or_none(py, index),
        lang == "en",
    )
}

#[pyfunction]
#[pyo3(signature=(grids,stem,*,index=None,lang="ru"))]
fn export_tables_csv<'py>(
    grids: &List<'py>,
    stem: &str,
    index: Option<Obj<'py>>,
    lang: &str,
) -> PyResult<(Bytes<'py>, String)> {
    scan_csv(grids, stem, &or_none(grids.py(), index), lang == "en")
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(export_word, m)?)?;
    m.add_function(wrap_pyfunction!(export_server_word, m)?)?;
    m.add_function(wrap_pyfunction!(export_transcript_text, m)?)?;
    m.add_function(wrap_pyfunction!(export_transcript_srt, m)?)?;
    m.add_function(wrap_pyfunction!(export_transcript_docx, m)?)?;
    m.add_function(wrap_pyfunction!(export_blocks, m)?)?;
    m.add_function(wrap_pyfunction!(export_scan_txt, m)?)?;
    m.add_function(wrap_pyfunction!(export_scan_md, m)?)?;
    m.add_function(wrap_pyfunction!(export_scan_docx, m)?)?;
    m.add_function(wrap_pyfunction!(export_text_docx, m)?)?;
    m.add_function(wrap_pyfunction!(export_pairs_docx, m)?)?;
    m.add_function(wrap_pyfunction!(export_xlsx, m)?)?;
    m.add_function(wrap_pyfunction!(export_tables_csv, m)?)?;
    Ok(())
}
