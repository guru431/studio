//! Стабильные фрагменты перевода Office, PDF и субтитров.
use crate::phrases::compact;
use crate::subtitles::{millis, subtitle_cues};
use crate::text::{space, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use regex::Regex;
use std::fmt::Write;
use std::sync::LazyLock;

#[pyfunction]
pub fn translation_batches<'py>(
    waiting: &Bound<'py, PyAny>,
    maximum: usize,
) -> PyResult<Bound<'py, PyList>> {
    let py = waiting.py();
    let out = PyList::empty(py);
    let mut batch = PyList::empty(py);
    let mut next = None;
    let mut total = 0usize;
    for part in waiting.try_iter()? {
        let part = part?;
        let n = part.get_item("n")?.extract::<i64>()?;
        let size = part.get_item("source")?.len()?;
        if next != Some(n) || total.saturating_add(size) > maximum {
            batch = PyList::empty(py);
            out.append(&batch)?;
            total = 0;
        }
        total += size;
        batch.append(part)?;
        next = n.checked_add(1);
    }
    Ok(out)
}

#[pyfunction]
pub fn office_part(suffix: &str, path: &str, rich: bool) -> bool {
    static WORD: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^word/(?:document|header\d+|footer\d+|footnotes|endnotes|comments)\.xml$")
            .unwrap()
    });
    static SLIDE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^ppt/(?:slides/slide|notesSlides/notesSlide)\d+\.xml$").unwrap()
    });
    static SHEET: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^xl/(?:sharedStrings|worksheets/sheet\d+)\.xml$").unwrap());
    match suffix {
        ".docx" => WORD.is_match(path) && (rich || !path.ends_with("/comments.xml")),
        ".pptx" => SLIDE.is_match(path),
        _ => SHEET.is_match(path),
    }
}

// Координаты полей в исходной строке. Записываем подстановку в первый узел,
// остальные узлы сохраняют собственное оформление и текст вне поля.
#[pyfunction]
pub fn run_edits(
    texts: Vec<String>,
    edits: Vec<(usize, usize, String)>,
) -> PyResult<Vec<(usize, String)>> {
    let mut last = 0;
    for &(a, b, _) in &edits {
        if a < last || b < a {
            return Err(PyValueError::new_err("overlapping edits"));
        }
        last = b;
    }
    let mut out = Vec::new();
    let (mut offset, mut first) = (0, 0);
    for (i, text) in texts.into_iter().enumerate() {
        let end = offset + text.chars().count();
        while first < edits.len() && edits[first].1 <= offset {
            first += 1;
        }
        if first == edits.len() {
            break;
        }
        if edits[first].0 < end {
            let mut s = String::new();
            let mut rest = text.chars();
            let mut pos = offset;
            for (a, b, value) in &edits[first..] {
                if *a >= end {
                    break;
                }
                s.extend(rest.by_ref().take(a.saturating_sub(pos)));
                if *a >= offset {
                    s.push_str(value);
                }
                let skip = (*b).min(end) - (*a).max(offset);
                if skip != 0 {
                    rest.nth(skip - 1);
                }
                pos = *b;
            }
            s.extend(rest);
            out.push((i, s));
        }
        offset = end;
    }
    Ok(out)
}

#[pyfunction]
pub fn layout_unit(
    text: &str,
    suffix: &str,
    blocks: &Bound<'_, PyList>,
    pending: &Bound<'_, PyAny>,
) -> PyResult<String> {
    let source = compact(text);
    if pending.is_none() {
        if blocks.len() >= 12000 || source.chars().count() > 3000 {
            return Err(PyValueError::new_err(
                "слишком много фрагментов или длинный абзац для сохранения макета",
            ));
        }
        let py = blocks.py();
        blocks.append(obj!(py, "source" => source, "box" => obj!(py, "layout" => suffix)))?;
        return Ok(text.to_owned());
    }
    let pair = pending.call_method0("__next__")?;
    if pair.len()? != 2 || !pair.get_item(0)?.eq(&source)? || !pair.get_item(1)?.is_truthy()? {
        return Err(PyValueError::new_err(()));
    }
    let value = pair.get_item(1)?.extract::<String>()?;
    if matches!(suffix, ".srt" | ".docx" | ".pptx") {
        let left = &text[..text.len() - text.trim_start_matches(space).len()];
        let right = &text[text.trim_end_matches(space).len()..];
        return Ok(format!("{left}{}{right}", trim(&value)));
    }
    Ok(value)
}

#[pyfunction]
pub fn layout_srt(
    text: &str,
    blocks: &Bound<'_, PyList>,
    pending: &Bound<'_, PyAny>,
    bilingual: bool,
    unescape: &Bound<'_, PyAny>,
) -> PyResult<Vec<u8>> {
    static SEPARATOR: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"<[^>]*>|\n").unwrap());
    let mut result = String::new();
    for (n, (a, b, extra, text)) in (1..).zip(subtitle_cues(text, false, unescape)?) {
        let start = blocks.len();
        if n > 1 {
            result.push('\n');
        }
        writeln!(result, "{n}\n{a} --> {b}{extra}").unwrap();
        if bilingual {
            writeln!(result, "{text}").unwrap();
        }
        let mut pos = 0;
        for (lo, hi) in SEPARATOR
            .find_iter(&text)
            .map(|m| (m.start(), m.end()))
            .chain([(text.len(), text.len())])
        {
            let part = &text[pos..lo];
            if trim(part).is_empty() || part.starts_with('<') {
                result.push_str(part);
            } else {
                result.push_str(&layout_unit(part, ".srt", blocks, pending)?);
            }
            result.push_str(&text[lo..hi]);
            pos = hi;
        }
        result.push('\n');
        if pending.is_none() {
            let seconds = (millis(&b)? as f64 - millis(&a)? as f64) / 1000.;
            let mut sizes = Vec::new();
            for i in start..blocks.len() {
                sizes.push(blocks.get_item(i)?.get_item("source")?.len()?);
            }
            let total = sizes.iter().sum::<usize>();
            for (i, size) in (start..).zip(sizes) {
                let budget = (17. * seconds * size as f64 / total.max(1) as f64)
                    .round_ties_even()
                    .max(1.) as usize;
                let layout = blocks.get_item(i)?.get_item("box")?;
                layout.set_item("cue", n)?;
                layout.set_item("budget", budget)?;
            }
        }
    }
    Ok(result.into_bytes())
}
