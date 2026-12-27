//! Проверка команд медиаконтейнера, длинные записи и интервалы озвучки.
use crate::media::validate_dub;
use crate::phrases::compact;
use crate::speech::speech_turns;
use crate::text::{trim, word};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyFloat, PyInt, PyList, PyString};
use regex::Regex;
use std::collections::HashSet;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;
type Segment = (f64, f64, Option<String>, String);
type Turns<'py> = (Vec<Segment>, Vec<Bound<'py, PyDict>>);
pub(super) type Recording<'py> = (Bound<'py, PyList>, usize, String, Option<String>);

fn number(value: &Value<'_>) -> PyResult<Option<f64>> {
    if !value.is_exact_instance_of::<PyFloat>() && !value.is_exact_instance_of::<PyInt>() {
        return Ok(None);
    }
    let n: f64 = value.extract()?;
    Ok(n.is_finite().then_some(n))
}

#[pyfunction]
pub fn check_audio_job(
    name: &Value<'_>,
    operation: &Value<'_>,
    count: &Value<'_>,
    options: &Value<'_>,
    types: &Bound<'_, PyDict>,
    maximum: usize,
) -> PyResult<()> {
    let bad = |msg: &'static str| PyValueError::new_err(msg);
    let suffix = name
        .extract::<&str>()
        .ok()
        .and_then(|s| s.strip_prefix("job-"));
    if !suffix.is_some_and(|s| {
        s.bytes().any(|b| b.is_ascii_alphanumeric())
            && s.bytes().all(|b| b == b'_' || b.is_ascii_alphanumeric())
    }) {
        return Err(bad("audio job"));
    }
    if !types.contains(operation)? || !count.is_exact_instance_of::<PyInt>() {
        return Err(bad("audio operation"));
    }
    let operation = operation.extract::<&str>()?;
    let count = count
        .extract::<usize>()
        .ok()
        .filter(|n| (1..=maximum).contains(n))
        .ok_or_else(|| bad("audio operation"))?;
    if operation == "concat_video" && count != 2 {
        return Err(bad("video inputs"));
    }
    if !matches!(operation, "join" | "concat" | "concat_video" | "dub") && count != 1 {
        return Err(bad("audio inputs"));
    }
    let invalid = || bad("audio options");
    let opts = options.cast::<PyDict>().map_err(|_| invalid())?;
    let field = |key| opts.get_item(key)?.ok_or_else(invalid);
    match operation {
        "dub" => validate_dub(opts, count)?,
        "cut" | "wav" if opts.len() == 2 => {
            let start = field("start")?;
            let start = if operation == "wav" && start.is_none() {
                Some(0.)
            } else {
                number(&start)?
            };
            if !start.is_some_and(|v| v >= 0.)
                || !number(&field("length")?)?.is_some_and(|v| v > 0.)
            {
                return Err(bad("audio timing"));
            }
        }
        op if op.starts_with("speech-") && opts.len() == 1 => {
            let speed = field("speed")?;
            if !number(&speed)
                .ok()
                .flatten()
                .is_some_and(|v| (0.5..=2.).contains(&v))
            {
                return Err(bad("audio speed"));
            }
        }
        op if matches!(op, "cut" | "wav") || op.starts_with("speech-") || !opts.is_empty() => {
            return Err(invalid());
        }
        _ => (),
    }
    Ok(())
}

#[pyfunction]
pub fn recording_parts(
    duration: f64,
    step: f64,
    marker: &Bound<'_, PyString>,
) -> PyResult<Vec<(f64, f64, String, String)>> {
    let total = (duration / step).ceil();
    if !(1.0..=f64::from(u16::MAX)).contains(&total) {
        return Err(PyValueError::new_err("recording duration"));
    }
    let length = duration / total;
    let total = total as usize;
    let mut parts = Vec::with_capacity(total);
    for n in 0..total {
        let start = n as f64 * length;
        let size = if n + 1 == total {
            duration - start
        } else {
            length
        };
        let s = start as u64;
        let stamp = format!("{:02}:{:02}:{:02}", s / 3600, s / 60 % 60, s % 60);
        let text = marker.call_method1("format", (n + 1, stamp))?.extract()?;
        parts.push((start, size, format!("часть {} из {total}", n + 1), text));
    }
    Ok(parts)
}

#[pyfunction]
pub fn recording_turns<'py>(
    segments: &Value<'py>,
    start: f64,
    marker: &str,
    previous: usize,
) -> PyResult<Turns<'py>> {
    let mut shifted = Vec::new();
    for row in segments.try_iter()? {
        let row = row?;
        shifted.push((
            row.getattr("start")?.extract::<f64>()? + start,
            row.getattr("end")?.extract::<f64>()? + start,
            row.getattr("speaker")?.extract()?,
            row.getattr("text")?.extract()?,
        ));
    }
    let (mut turns, raw) = speech_turns(segments.py(), shifted)?;
    if previous != 0 && !turns.is_empty() {
        turns.insert(0, (start, start, None, marker.to_owned()));
        for item in &raw {
            item.set_item(
                "turn",
                item.as_any().get_item("turn")?.add(previous)?.add(1)?,
            )?;
        }
    }
    Ok((turns, raw))
}

pub(super) struct RecordingText {
    speakers: HashSet<String>,
    text: String,
    draft: Option<String>,
}

impl RecordingText {
    pub(super) fn new(minutes: bool) -> Self {
        Self {
            speakers: HashSet::new(),
            text: String::new(),
            draft: minutes.then(String::new),
        }
    }

    pub(super) fn push(&mut self, i: usize, speaker: &str, body: &str) {
        if !speaker.is_empty() {
            self.speakers.insert(speaker.to_owned());
        }
        if i != 0 {
            self.text.push(' ');
        }
        self.text.push_str(body);
        if let Some(lines) = &mut self.draft {
            if i != 0 {
                lines.push('\n');
            }
            lines.push_str(trim(&format!("{speaker} {body}")));
        }
    }

    pub(super) fn finish(self, rows: Bound<'_, PyList>) -> Recording<'_> {
        (rows, self.speakers.len(), self.text, self.draft)
    }
}

#[pyfunction]
pub fn recording_result<'py>(replicas: &Value<'py>, minutes: bool) -> PyResult<Recording<'py>> {
    let py = replicas.py();
    let rows = PyList::empty(py);
    let mut text = RecordingText::new(minutes);
    for (i, segment) in replicas.try_iter()?.enumerate() {
        let segment = segment?;
        let who = segment.getattr("speaker")?;
        let message = segment.getattr("text")?;
        let speaker = who.extract::<Option<&str>>()?.unwrap_or_default();
        text.push(i, speaker, message.extract()?);
        rows.append(
            obj!(py, "start" => segment.getattr("start")?, "end" => segment.getattr("end")?,
                             "speaker" => who, "text" => message),
        )?;
    }
    Ok(text.finish(rows))
}

#[pyfunction]
pub fn dub_line(text: &str, duration: u64, limit: usize) -> (String, Option<usize>) {
    static SHORT: LazyLock<Regex> =
        LazyLock::new(|| Regex::new("(?i)(в настоящее время)|для того чтобы").unwrap());
    let text = compact(text).replace("-->", "→");
    let count = text.chars().count();
    if count == 0 || count > limit {
        return (String::new(), None);
    }
    let budget = 17. * duration as f64 / 1000.;
    if count as f64 <= budget {
        return (text, None);
    }
    let mut out = String::new();
    let mut pos = 0;
    for captures in SHORT.captures_iter(&text) {
        let hit = captures.get(0).unwrap();
        if text[..hit.start()].chars().next_back().is_some_and(word)
            || text[hit.end()..].chars().next().is_some_and(word)
        {
            continue;
        }
        out.push_str(&text[pos..hit.start()]);
        out.push_str(if captures.get(1).is_some() {
            "сейчас"
        } else {
            "чтобы"
        });
        pos = hit.end();
    }
    out.push_str(&text[pos..]);
    (out, Some((budget.round_ties_even() as usize).max(1)))
}

#[pyfunction]
pub fn dub_timing(
    py: Python<'_>,
    start: u64,
    end: u64,
    next_start: Option<u64>,
    length: f64,
) -> PyResult<Option<Bound<'_, PyList>>> {
    if !length.is_finite() || length > 120. || end <= start {
        return Ok(None);
    }
    let end = match next_start {
        Some(next) => end.min(next.max(start.saturating_add(100))),
        None => end.max(start.saturating_add((length * 500.).ceil() as u64)),
    };
    let speed = (length * 1000. / (end - start) as f64).clamp(1., 8.);
    let out = PyList::new(py, [start, end])?;
    out.append(PyFloat::new(py, speed).call_method1("__round__", (4,))?)?;
    Ok(Some(out))
}
