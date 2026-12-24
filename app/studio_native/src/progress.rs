//! Потоковые метки загрузчика и FFmpeg без доступа к именованным файлам.
use crate::text::{decimal, space, trim, word};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use regex::Regex;
use std::sync::LazyLock;

pub const START: &str = "studio:begin ";
pub const STEP: &str = "studio:step ";
pub const DONE: &str = "studio:done ";

fn invalid() -> PyErr {
    PyValueError::new_err("progress")
}

fn number(s: &str) -> PyResult<f64> {
    s.parse().or_else(|_| {
        Python::attach(|py| py.get_type::<pyo3::types::PyFloat>().call1((s,))?.extract())
    })
}

fn clock(s: &str) -> PyResult<f64> {
    let mut parts = s.split('-');
    let mut next = || {
        parts
            .next()
            .and_then(decimal)
            .map(|v| v as f64)
            .ok_or_else(invalid)
    };
    let secs = next()? * 3600. + next()? * 60. + next()?;
    if parts.next().is_some() {
        return Err(invalid());
    }
    Ok(secs)
}

#[pyfunction]
pub fn track_duration(
    line: &str,
    start: Option<&str>,
    length: Option<&str>,
) -> PyResult<Option<f64>> {
    static DURATION: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)").unwrap());
    let Some(c) = DURATION.captures(line) else {
        return Ok(None);
    };
    let mut duration = number(&c[1])? * 3600. + number(&c[2])? * 60. + number(&c[3])?;
    if let Some(start) = start.filter(|s| !s.is_empty()) {
        duration -= clock(start)?;
    }
    if let Some(length) = length.filter(|s| !s.is_empty()) {
        duration = duration.min(clock(length)?);
    }
    Ok(Some(duration))
}

fn percent(us: u64, duration: f64) -> f64 {
    let value = (us as f64 / (duration * 10000.)).min(99.9);
    format!("{value:.1}").parse().unwrap_or(0.)
}

#[pyfunction]
pub fn track_percent(line: &str, duration: f64) -> Option<f64> {
    if duration <= 0. {
        return None;
    }
    Some(percent(
        decimal(line.strip_prefix("out_time_us=")?)?,
        duration,
    ))
}

#[pyfunction]
pub fn merge_percent(data: &[u8], duration: f64) -> Option<f64> {
    if duration == 0. {
        return None;
    }
    // bytes.splitlines() counts CRLF as a single line and drops the final separator.
    let mut tail = data;
    let strip = |s: &[u8]| {
        if s.ends_with(b"\r\n") {
            2
        } else {
            usize::from(s.ends_with(b"\n") || s.ends_with(b"\r"))
        }
    };
    tail = &tail[..tail.len() - strip(tail)];
    for _ in 0..40 {
        let at = tail
            .iter()
            .rposition(|b| matches!(*b, b'\r' | b'\n'))
            .map_or(0, |i| i + 1);
        let line = &tail[at..];
        if let Some(time) = line.strip_prefix(b"out_time_us=") {
            let digits = time.iter().take_while(|c| c.is_ascii_digit()).count();
            if digits > 0
                && time[digits..]
                    .iter()
                    .all(|c| c.is_ascii_whitespace() || *c == 11)
            {
                if let Some(us) = std::str::from_utf8(&time[..digits]).ok().and_then(decimal) {
                    return Some(percent(us, duration));
                }
            }
        }
        if at == 0 {
            break;
        }
        tail = &tail[..at - strip(&tail[..at])];
    }
    None
}

fn archive_id(extractor: &str, id: &str) -> Option<String> {
    ((1..=100).contains(&extractor.chars().count())
        && extractor.chars().all(|c| word(c) || matches!(c, '.' | '-'))
        && (1..=1000).contains(&id.chars().count())
        && id == trim(id)
        && !id.chars().any(|c| c < ' '))
    .then(|| format!("{} {id}", extractor.to_lowercase()))
}

#[pyfunction]
pub fn download_event<'py>(py: Python<'py>, line: &str) -> PyResult<Option<Bound<'py, PyAny>>> {
    static STEP_VALUE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(\d+(?:\.\d+)?)%").unwrap());
    static RETRY: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)Retrying\s*\((\d+)/(\d+)\)").unwrap());
    static PERCENT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^\s*\[(download|[#. -]+)\]\s*(\d{1,3}(?:\.\d+)?)\s*%\s*(.*)").unwrap()
    });
    let event = if let Some(row) = line.strip_prefix(START) {
        let mut parts = row.splitn(3, ' ');
        let duration = number(parts.next().ok_or_else(invalid)?)?;
        let split = parts.next().ok_or_else(invalid)? != "-";
        let title = py
            .import("json")?
            .call_method1("loads", (parts.next().ok_or_else(invalid)?,))?;
        ("begin", title.str()?, split, duration).into_bound_py_any(py)?
    } else if let Some(row) = line.strip_prefix(STEP) {
        let mut rest = row.trim_start_matches(space);
        let mut take = || {
            let (field, next) = rest.split_once(space).ok_or_else(invalid)?;
            rest = next.trim_start_matches(space);
            Ok::<_, PyErr>(field)
        };
        let video = take()?;
        take()?;
        let state = take()?;
        if rest.is_empty() {
            return Err(invalid());
        }
        let percent = if state == "finished" {
            Some(100.)
        } else {
            STEP_VALUE
                .captures(rest)
                .map(|c| number(&c[1]).map(|n| n.min(99.9)))
                .transpose()?
        };
        (
            "step",
            if video == "none" { "audio" } else { "video" },
            percent,
        )
            .into_bound_py_any(py)?
    } else if let Some(row) = line.strip_prefix(DONE) {
        let loads = py.import("json")?.getattr("loads")?;
        let fields = row
            .split('\t')
            .map(|s| loads.call1((s,)))
            .collect::<PyResult<Vec<_>>>()?;
        let archive = match fields.as_slice() {
            [_, extractor, id] => extractor
                .extract::<&str>()
                .ok()
                .zip(id.extract::<&str>().ok())
                .and_then(|(e, i)| archive_id(e, i)),
            _ => None,
        };
        ("done", &fields[0], archive).into_bound_py_any(py)?
    } else if let Some(c) = RETRY.captures(line) {
        (
            "retry",
            decimal(&c[1]).ok_or_else(invalid)?,
            decimal(&c[2]).ok_or_else(invalid)?,
        )
            .into_bound_py_any(py)?
    } else if let Some(c) = PERCENT.captures(line) {
        let name = if &c[1] == "download" {
            ""
        } else {
            c[3].split("  · ").next().unwrap_or_default()
        };
        ("file", name, number(&c[2])?).into_bound_py_any(py)?
    } else {
        return Ok(None);
    };
    Ok(Some(event))
}
