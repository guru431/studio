//! Ответы распознавания и реплики. Нумерация меток и склейка — разные операции.
use crate::text::{decimal, lines, trim};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList};
use regex::Regex;
use std::collections::HashMap;
use std::sync::LazyLock;

type Segment = (f64, f64, Option<String>, String);

fn seconds(value: Option<Bound<'_, PyAny>>) -> f64 {
    value
        .filter(|v| v.is_exact_instance_of::<PyFloat>() || v.is_exact_instance_of::<PyInt>())
        .and_then(|v| v.extract().ok())
        .filter(|v| (0.0..=86400.0).contains(v))
        .unwrap_or_default()
}

fn words(row: &Bound<'_, PyDict>) -> PyResult<Option<String>> {
    Ok(row
        .get_item("text")?
        .and_then(|v| v.extract::<&str>().ok().map(|t| trim(t).to_owned()))
        .filter(|s| !s.is_empty()))
}

#[pyfunction]
pub fn speech_segments(body: &Bound<'_, PyDict>) -> PyResult<Vec<Segment>> {
    let mut out = vec![];
    if let Some(raw) = body
        .get_item("segments")?
        .and_then(|a| a.cast_into::<PyList>().ok())
    {
        for item in raw.iter() {
            let Ok(row) = item.cast::<PyDict>() else {
                continue;
            };
            if let Some(text) = words(row)? {
                out.push((
                    seconds(row.get_item("start")?),
                    seconds(row.get_item("end")?),
                    row.get_item("speaker")?.and_then(|s| s.extract().ok()),
                    text,
                ));
            }
        }
    }
    if out.is_empty() {
        if let Some(text) = words(body)? {
            out.push((0., 0., None, text));
        }
    }
    Ok(out)
}

fn name(n: usize) -> String {
    format!("Собеседник {n}")
}

fn label(line: &str) -> (Option<String>, &str) {
    static LABELED: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)^(?:(?:Говорящий|Собеседник|Speaker)[\s\x1c-\x1f]+(\d{1,3})|\[?SPEAKER_(\d{1,3})\]?)[\s\x1c-\x1f]*:(.*)$").unwrap()
    });
    let line = trim(line);
    let Some(c) = LABELED.captures(line) else {
        return (None, line);
    };
    let speaker = if let Some(n) = c.get(1) {
        name(decimal(n.as_str()).unwrap_or_default() as usize)
    } else {
        format!("SPEAKER_{}", decimal(&c[2]).unwrap_or_default())
    };
    (Some(speaker), trim(c.get(3).unwrap().as_str()))
}

fn numbered(mut segments: Vec<Segment>) -> Vec<Segment> {
    let explicit = segments
        .iter()
        .any(|s| s.2.as_ref().is_some_and(|n| !n.starts_with("SPEAKER_")));
    let mut names = HashMap::new();
    for (_, _, speaker, _) in &mut segments {
        if let Some(id) = speaker.as_deref().and_then(|s| s.strip_prefix("SPEAKER_")) {
            let n = if explicit {
                id.parse::<usize>().unwrap_or_default() + 1
            } else {
                names.len() + 1
            };
            *speaker = Some(
                names
                    .entry(id.to_owned())
                    .or_insert_with(|| name(n))
                    .clone(),
            );
        }
    }
    segments
}

#[pyfunction]
pub fn labeled_segments(text: &str) -> Vec<Segment> {
    let mut out: Vec<Segment> = vec![];
    let mut labeled = false;
    for line in lines(text) {
        let (speaker, rest) = label(line);
        if speaker.is_some() {
            labeled = true;
            out.push((0., 0., speaker, rest.to_owned()));
        } else if !rest.is_empty() {
            if let Some((_, _, _, last)) = out.last_mut() {
                if !last.is_empty() {
                    last.push(' ');
                }
                last.push_str(rest);
            } else {
                out.push((0., 0., None, rest.to_owned()));
            }
        }
    }
    if !labeled {
        return vec![];
    }
    out.retain(|s| !s.3.is_empty());
    numbered(out)
}

#[pyfunction]
pub fn srt_segments(text: &str) -> Vec<Segment> {
    static BLOCK: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\n[\s\x1c-\x1f]*\n").unwrap());
    static TIME: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})[\s\x1c-\x1f]*-->[\s\x1c-\x1f]*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})$").unwrap()
    });
    let mut speaker = None;
    let mut out = vec![];
    for block in BLOCK.split(trim(&text.replace("\r\n", "\n"))) {
        let mut lines = block.split('\n');
        let Some(c) = lines.by_ref().take(2).find_map(|s| TIME.captures(trim(s))) else {
            continue;
        };
        let num = |i: usize| decimal(&c[i]).unwrap_or_default() as f64;
        let stamp = |i: usize| num(i) * 3600. + num(i + 1) * 60. + num(i + 2) + num(i + 3) / 1000.;
        let text = lines.map(trim).collect::<Vec<_>>().join(" ");
        let (own, rest) = label(&text);
        speaker = own.or(speaker);
        if !rest.is_empty() {
            out.push((stamp(1), stamp(5), speaker.clone(), rest.to_owned()));
        }
    }
    numbered(out)
}

type Turns<'py> = (Vec<Segment>, Vec<Bound<'py, PyDict>>);

fn append_turn(out: &mut Vec<Segment>, (start, end, speaker, text): Segment) {
    if let Some(last) = out
        .last_mut()
        .filter(|s| speaker.is_some() && s.2 == speaker)
    {
        last.1 = end;
        last.3.push(' ');
        last.3.push_str(&text);
    } else {
        out.push((start, end, speaker, text));
    }
}

#[pyfunction]
pub fn labeled_turns(py: Python<'_>, segments: Vec<Segment>) -> PyResult<Bound<'_, PyList>> {
    let mut turns = vec![];
    for segment in segments {
        append_turn(&mut turns, segment);
    }
    let out = PyList::empty(py);
    for (start, end, speaker, text) in turns {
        let row = PyDict::new(py);
        row.set_item("start", start)?;
        row.set_item("end", end)?;
        row.set_item("speaker", speaker)?;
        row.set_item("text", text)?;
        out.append(row)?;
    }
    Ok(out)
}

#[pyfunction]
pub fn speech_turns(py: Python<'_>, segments: Vec<Segment>) -> PyResult<Turns<'_>> {
    let mut names = HashMap::new();
    let mut out: Vec<Segment> = vec![];
    let mut raw = vec![];
    for (start, end, id, text) in segments {
        let n = names.len() + 1;
        let speaker = id.map(|id| names.entry(id).or_insert_with(|| name(n)).clone());
        let row = PyDict::new(py);
        row.set_item("start", start)?;
        row.set_item("end", end)?;
        row.set_item("speaker", &speaker)?;
        row.set_item("text", &text)?;
        append_turn(&mut out, (start, end, speaker, text));
        row.set_item("turn", out.len() - 1)?;
        raw.push(row);
    }
    Ok((out, raw))
}

#[pyfunction]
pub fn edited_segments<'py>(
    py: Python<'py>,
    segments: &Bound<'py, PyList>,
    edits: &Bound<'py, PyDict>,
    prefix: &str,
    suffix: &str,
) -> PyResult<Bound<'py, PyList>> {
    let speakers = edits
        .get_item("speakers")?
        .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err("speakers"))?
        .cast_into::<PyDict>()?;
    let texts = edits
        .get_item("texts")?
        .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err("texts"))?
        .cast_into::<PyDict>()?;
    let names = edits
        .get_item("names")?
        .ok_or_else(|| pyo3::exceptions::PyKeyError::new_err("names"))?
        .cast_into::<PyDict>()?;
    let result = PyList::empty(py);
    for (i, s) in segments.iter().enumerate() {
        let index = i.to_string();
        let original = s
            .cast::<PyDict>()?
            .get_item("speaker")?
            .unwrap_or_else(|| py.None().into_bound(py));
        let label = speakers
            .get_item(&index)?
            .unwrap_or_else(|| original.clone());
        let speaker = if label.is_truthy()? {
            names.get_item(&label)?.unwrap_or_else(|| label.clone())
        } else {
            py.None().into_bound(py)
        };
        let edit = texts.get_item(index)?.filter(|t| !t.is_none());
        let text = s.get_item("text")?;
        let start = s.get_item("start")?;
        let end = s.get_item("end")?;
        let row = PyDict::new(py);
        row.set_item("start", &start)?;
        row.set_item("end", &end)?;
        row.set_item("speaker", speaker)?;
        row.set_item("label", &label)?;
        row.set_item("text", edit.as_ref().unwrap_or(&text))?;
        row.set_item("edited", edit.is_some())?;
        if edit.is_some() {
            row.set_item("original", text)?;
        } else if label.is_none() && start.eq(end)? {
            let t = text.extract::<&str>()?;
            if t.starts_with(prefix) && t.ends_with(suffix) {
                row.set_item("system", true)?;
            }
        }
        if !label.eq(&original)? {
            row.set_item("original_label", original)?;
        }
        result.append(row)?;
    }
    Ok(result)
}
