//! SRT расшифровок, субтитры документов и интервалы для озвучки.
use crate::phrases::{captions, compact, sentences};
use crate::text::{decimal, lines, space, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use regex::Regex;
use std::collections::HashMap;
use std::fmt::Write;
use std::sync::LazyLock;

type Cue = (u64, u64, String);
type SourceCue = (String, String, String, String);
type Turn = (f64, f64, String, String, bool, bool);
type Span = (f64, f64, String);

fn ms(seconds: f64) -> u64 {
    (seconds * 1000.).round_ties_even() as u64
}

fn time(ms: u64) -> String {
    format!(
        "{:02}:{:02}:{:02},{:03}",
        ms / 3_600_000,
        ms / 60_000 % 60,
        ms / 1000 % 60,
        ms % 1000
    )
}

#[pyfunction]
pub fn render_srt(items: Vec<Cue>) -> String {
    let mut result = String::new();
    for (i, (a, b, body)) in items.into_iter().enumerate() {
        if i != 0 {
            result.push('\n');
        }
        writeln!(result, "{}\n{} --> {}\n{body}", i + 1, time(a), time(b)).unwrap();
    }
    result
}

fn line(s: &str) -> String {
    s.split(|c: char| space(c) || c.is_control())
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

#[pyfunction]
pub fn transcript_srt(
    turns: Vec<Turn>,
    raw: &Bound<'_, PyAny>,
    seconds: f64,
    width: usize,
) -> PyResult<String> {
    if width == 0 || seconds <= 0. {
        return Err(PyValueError::new_err("limit"));
    }
    let mut by_turn: HashMap<usize, Vec<Span>> = HashMap::new();
    for row in raw.try_iter()? {
        let row = row?.cast_into::<PyDict>()?;
        let Some(n) = row
            .get_item("turn")?
            .and_then(|v| v.extract::<usize>().ok())
        else {
            continue;
        };
        if turns.get(n).is_some_and(|t| !t.4) {
            let span = row.as_any();
            by_turn.entry(n).or_default().push((
                span.get_item("start")?.extract()?,
                span.get_item("end")?.extract()?,
                span.get_item("text")?.extract()?,
            ));
        }
    }
    let mut cues = vec![];
    for (n, (a, b, speaker, text, _, marker)) in turns.into_iter().enumerate() {
        let spans = by_turn.remove(&n).unwrap_or_else(|| vec![(a, b, text)]);
        for (i, (start, end, body)) in spans.into_iter().enumerate() {
            let body = if i == 0 && !speaker.is_empty() {
                format!("{}: {}", line(&speaker), line(&body))
            } else {
                line(&body)
            };
            let duration = (end - start).max(0.);
            let limit = if duration > seconds {
                width.min(
                    body.chars()
                        .count()
                        .div_ceil((duration / seconds).ceil() as usize),
                )
            } else {
                width
            };
            let pieces = captions(&body, limit, width);
            let total = pieces
                .iter()
                .map(|p| p.chars().count())
                .sum::<usize>()
                .max(1);
            let point = |i: usize| start + duration * i as f64 / total as f64;
            let mut done = 0;
            for piece in pieces {
                let lo = point(done);
                done += piece.chars().count();
                cues.push((lo, point(done), piece, marker));
            }
        }
    }
    let mut items = vec![];
    let mut edge = 0.;
    let mut iter = cues.into_iter().peekable();
    while let Some((a, b, text, marker)) = iter.next() {
        let start = a.max(edge);
        let next = iter.peek().map(|t| t.0).filter(|v| *v > start);
        if marker && next.is_none() {
            continue;
        }
        edge = (if b > start { b } else { start + 1. })
            .min(start + seconds)
            .min(next.unwrap_or(f64::INFINITY));
        items.push((ms(start), ms(edge), text));
    }
    Ok(render_srt(items))
}

#[pyfunction]
pub fn dub_cues(segments: &Bound<'_, PyAny>, duration: f64, limit: usize) -> PyResult<Vec<Cue>> {
    let mut cues = vec![];
    for row in segments.try_iter()? {
        let row = row?;
        let start = ms(row.get_item("start")?.extract()?);
        let end = ms(row.get_item("end")?.extract()?).min(ms(duration));
        let text = compact(row.get_item("text")?.extract()?).replace("-->", "→");
        if end > start && !text.is_empty() {
            if cues.len() >= limit || text.chars().count() > 1000 {
                return Ok(vec![]);
            }
            cues.push((start, end, text));
        }
    }
    cues.sort_unstable();
    Ok(cues)
}

#[pyfunction]
pub fn voiced_pcm(raw: &[u8]) -> PyResult<bool> {
    if raw.len() % 2 != 0 {
        return Err(PyValueError::new_err("PCM"));
    }
    Ok(raw
        .chunks(32)
        .any(|s| i16::from_le_bytes([s[0], s[1]]).unsigned_abs() > 450))
}

#[pyfunction]
pub fn millis(value: &str) -> PyResult<u64> {
    let mut parts = value.rsplit([':', ',', '.']);
    let mut num = || {
        parts
            .next()
            .and_then(decimal)
            .ok_or_else(|| PyValueError::new_err("timestamp"))
    };
    let (ms, s, m) = (num()?, num()?, num()?);
    let h = parts
        .next()
        .map_or(Some(0), decimal)
        .ok_or_else(|| PyValueError::new_err("timestamp"))?;
    if h > 999 || m > 99 || s > 99 || ms > 999 {
        return Err(PyValueError::new_err("timestamp"));
    }
    Ok(((h * 60 + m) * 60 + s) * 1000 + ms)
}

#[pyfunction]
pub fn subtitle_cues(
    text: &str,
    vtt: bool,
    unescape: &Bound<'_, PyAny>,
) -> PyResult<Vec<SourceCue>> {
    static CUE: LazyLock<Regex> = LazyLock::new(|| {
        let stamp = r"((?:\d{1,3}:)?\d\d:\d\d[.,]\d{3})";
        Regex::new(&format!(r"^{stamp}\s+-->\s+{stamp}(.*)$")).unwrap()
    });
    static SRT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\n[ \t]*\n").unwrap());
    static VTT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\n\n+").unwrap());
    static TAG: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"<[^>]*>").unwrap());
    let separator = if vtt { &VTT } else { &SRT };
    let mut result = vec![];
    let mut last = String::new();
    for block in separator.split(trim(&text.replace('\r', ""))) {
        let mut rows = lines(block);
        let Some(c) = rows.by_ref().take(2).find_map(|s| CUE.captures(trim(s))) else {
            if vtt {
                continue;
            }
            return Err(PyValueError::new_err("ожидаются субтитры SRT"));
        };
        let mut body = rows.collect::<Vec<_>>().join("\n");
        body = trim(&body).to_owned();
        if vtt {
            let mut visible = vec![];
            for row in lines(&body) {
                let plain = TAG.replace_all(row, "");
                let words = if plain.contains('&') {
                    compact(unescape.call1((plain.as_ref(),))?.extract()?)
                } else {
                    compact(&plain)
                };
                if !words.is_empty() && words != last {
                    last.clone_from(&words);
                    visible.push(words);
                }
            }
            if visible.is_empty() {
                continue;
            }
            body = visible.join("\n");
        }
        if millis(&c[1])? >= millis(&c[2])? || body.is_empty() {
            return Err(PyValueError::new_err("проверьте время и текст субтитров"));
        }
        result.push((
            c[1].to_owned(),
            c[2].to_owned(),
            if vtt { String::new() } else { c[3].to_owned() },
            body,
        ));
    }
    Ok(result)
}

#[pyfunction]
pub fn readability(
    text: &str,
    unescape: &Bound<'_, PyAny>,
) -> PyResult<HashMap<&'static str, usize>> {
    static TAG: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"<[^>]+>").unwrap());
    let mut counts = [0usize; 7];
    let mut end = 0;
    for (start, stop, _, body) in subtitle_cues(text, false, unescape)? {
        let (a, b) = (millis(&start)?, millis(&stop)?);
        let clean = TAG.replace_all(&body, "");
        counts[0] += 1;
        counts[1] += usize::from(clean.chars().count() as u64 * 1000 > (b - a) * 17);
        counts[2] += usize::from(lines(&clean).any(|r| r.chars().count() > 42));
        counts[3] += usize::from(lines(&clean).nth(2).is_some());
        counts[4] += usize::from(a < end);
        counts[5] += usize::from(b - a < 800);
        counts[6] += usize::from(b - a > 6000);
        end = end.max(b);
    }
    Ok(
        ["cues", "fast", "wide", "lines", "overlap", "short", "long"]
            .into_iter()
            .zip(counts)
            .collect(),
    )
}

// textwrap имеет особые правила для дефисов и длинных слов.
fn wrap(phrase: &str, width: usize, textwrap: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
    if phrase.contains('-') || phrase.split(' ').any(|w| w.chars().count() > width) {
        return textwrap.call1((phrase, width))?.extract();
    }
    let mut out = vec![];
    let mut row = String::new();
    let mut len = 0;
    for word in phrase.split(' ') {
        let size = word.chars().count();
        if len > 0 && len + size + 1 > width {
            out.push(std::mem::take(&mut row));
            len = 0;
        }
        if len > 0 {
            row.push(' ');
            len += 1;
        }
        row.push_str(word);
        len += size;
    }
    if !row.is_empty() {
        out.push(row);
    }
    Ok(out)
}

#[pyfunction]
pub fn reflow_subtitles(
    text: &str,
    width: i64,
    vtt: bool,
    reflow: bool,
    unescape: &Bound<'_, PyAny>,
    textwrap: &Bound<'_, PyAny>,
) -> PyResult<String> {
    let width = width.clamp(20, if reflow { 42 } else { 80 }) as usize;
    let mut items: Vec<Cue> = vec![];
    for (start, stop, _, body) in subtitle_cues(text, vtt, unescape)? {
        let (a, b) = (millis(&start)?, millis(&stop)?);
        let words = compact(&body);
        if let Some((left, right, prev)) = items.last_mut().filter(|_| reflow) {
            if a >= *right
                && a - *right <= 300
                && b - *left <= 6000
                && (*right - *left < 1000 || b - a < 1000)
            {
                let joint = format!("{prev} {words}");
                if wrap(&joint, width, textwrap)?.len() <= 2 {
                    *right = b;
                    *prev = joint;
                    continue;
                }
            }
        }
        items.push((a, b, words));
    }
    let mut out = vec![];
    for (a, b, words) in items {
        let mut rows = vec![];
        if reflow {
            for phrase in sentences(&words, false) {
                rows.extend(wrap(phrase, width, textwrap)?);
            }
        } else {
            rows = wrap(&words, width, textwrap)?;
        }
        let n = rows.len().div_ceil(2) as u64;
        if b - a < n || out.len() as u64 + n > 50000 {
            return Err(PyValueError::new_err("проверьте длину и число реплик"));
        }
        for (i, chunk) in rows.chunks(2).enumerate() {
            let point = |i: usize| a + (b - a) * i as u64 / n;
            let (lo, hi) = (point(i), point(i + 1));
            out.push((
                lo,
                if reflow { hi.min(lo + 6000) } else { hi },
                chunk.join("\n"),
            ));
        }
    }
    if out.is_empty() {
        return Err(PyValueError::new_err("нет реплик"));
    }
    Ok(render_srt(out))
}
