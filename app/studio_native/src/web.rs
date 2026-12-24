//! Извлечение ссылок и текста дорожек. Разрешение перехода и запросы остаются на сервере.
use crate::phrases::compact;
use crate::text::{lines, trim};
use pyo3::prelude::*;
use pyo3::types::PyDict;
use regex::Regex;
use std::fmt::Write;
use std::sync::LazyLock;

fn bare(s: &str) -> &str {
    trim(s).split('#').next().unwrap_or_default()
}

fn decode(s: String) -> String {
    if !s.contains('%') {
        return s;
    }
    let mut bytes = s.into_bytes();
    let mut read = 0;
    let mut write = 0;
    while read < bytes.len() {
        if bytes[read] == b'%' && read + 2 < bytes.len() {
            let hex = |i: usize| (bytes[i] as char).to_digit(16);
            if let (Some(a), Some(b)) = (hex(read + 1), hex(read + 2)) {
                bytes[write] = (16 * a + b) as u8;
                read += 3;
                write += 1;
                continue;
            }
        }
        bytes[write] = bytes[read];
        read += 1;
        write += 1;
    }
    bytes.truncate(write);
    String::from_utf8_lossy(&bytes).into_owned()
}

#[pyfunction]
pub fn link_key(url: &str) -> String {
    static TRACKING: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)^(?:utm_[^=&]*|fbcl[iİı]d|gcl[iİı]d|ycl[iİı]d)(?:=[^&]*)?$").unwrap()
    });
    let url = bare(url);
    let mut result = if let Some((head, rest)) = url.split_once("://") {
        let split = rest.find(['/', '?']).unwrap_or(rest.len());
        format!(
            "{}://{}{}",
            head.to_lowercase(),
            rest[..split].to_lowercase(),
            &rest[split..]
        )
    } else {
        url.to_owned()
    };
    if let Some((base, query)) = result.split_once('?') {
        let kept = query
            .split('&')
            .filter(|p| !p.is_empty() && !TRACKING.is_match(p))
            .collect::<Vec<_>>()
            .join("&");
        result.truncate(base.len());
        if !kept.is_empty() {
            result.push('?');
            result.push_str(&kept);
        }
    }
    let mut url = decode(result);
    if url.ends_with('/') {
        url.pop();
    }
    url
}

#[pyfunction]
pub fn web_links<'py>(
    py: Python<'py>,
    text: &str,
    max_length: Option<usize>,
) -> PyResult<Bound<'py, PyDict>> {
    static LINK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r#"(?i)https?://[^\s\x1c-\x1f<>"'«»`]+"#).unwrap());
    let out = PyDict::new(py);
    for m in LINK.find_iter(text) {
        if max_length.is_some_and(|n| m.as_str().chars().count() > n) {
            continue;
        }
        let mut url = bare(m.as_str());
        loop {
            let key = link_key(url);
            if !out.contains(&key)? {
                out.set_item(key, url)?;
            }
            if !url.ends_with(['.', ',', ';', ':', '!', '?', ')', ']', '}']) {
                break;
            }
            url = &url[..url.len() - 1];
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn result_links<'py>(
    py: Python<'py>,
    rows: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(py);
    for row in rows.try_iter()? {
        let row = row?;
        let Ok(d) = row.cast::<PyDict>() else {
            continue;
        };
        if let Some(url) = d.get_item("url")? {
            if let Ok(s) = url.extract::<&str>() {
                out.set_item(link_key(s), bare(s))?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn subtitle_track(
    info: &Bound<'_, PyDict>,
    requested: &str,
) -> PyResult<Option<(String, bool)>> {
    let lang = info
        .get_item("language")?
        .and_then(|v| v.extract::<String>().ok())
        .filter(|s| !s.is_empty());
    let tracks = |k: &str| -> PyResult<Vec<String>> {
        let Some(d) = info.get_item(k)?.filter(|s| !s.is_none()) else {
            return Ok(vec![]);
        };
        d.cast::<PyDict>()?.keys().extract()
    };
    let mut own = tracks("subtitles")?;
    own.retain(|s| s != "live_chat");
    let auto = tracks("automatic_captions")?;
    if !requested.is_empty() {
        for (tracks, generated) in [(&own, false), (&auto, true)] {
            for key in [format!("{requested}-orig"), requested.to_owned()] {
                if tracks.contains(&key) {
                    return Ok(Some((key, generated)));
                }
            }
        }
        return Ok(None);
    }
    if let Some(lang) = lang {
        if own.contains(&lang) {
            return Ok(Some((lang, false)));
        }
        for key in [format!("{lang}-orig"), lang] {
            if auto.contains(&key) {
                return Ok(Some((key, true)));
            }
        }
    }
    Ok(auto
        .into_iter()
        .find(|s| s.ends_with("-orig"))
        .map(|s| (s, true))
        .or_else(|| own.into_iter().next().map(|s| (s, false))))
}

fn seconds(stamp: &str) -> Option<f64> {
    let mut multiplier = 1.;
    let mut value = 0.;
    for s in stamp.rsplit(':') {
        value += trim(s).parse::<f64>().ok()? * multiplier;
        multiplier *= 60.;
    }
    value.is_finite().then_some(value)
}

#[pyfunction]
pub fn video_clock(sec: f64) -> String {
    let sec = sec as i64;
    let h = sec.div_euclid(3600);
    let m = sec.rem_euclid(3600) / 60;
    let s = sec.rem_euclid(60);
    if h != 0 {
        format!("{h}:{m:02}:{s:02}")
    } else {
        format!("{m}:{s:02}")
    }
}

#[pyfunction]
pub fn video_transcript(py: Python<'_>, vtt: &str, paragraph: f64) -> PyResult<String> {
    static TAG: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"<[^>]*>").unwrap());
    let mut out = String::new();
    let mut last = String::new();
    let mut start = None;
    let mut current = None;
    for line in lines(vtt) {
        if let Some((at, _)) = line.split_once("-->") {
            current = seconds(at);
        } else if line.is_empty() {
            current = None;
        } else if let Some(time) = current {
            let text = TAG.replace_all(line, "");
            let words = if text.contains('&') {
                compact(
                    py.import("html")?
                        .call_method1("unescape", (text.as_ref(),))?
                        .extract()?,
                )
            } else {
                compact(&text)
            };
            if words.is_empty() || words == last {
                continue;
            }
            if start.is_none_or(|s| time >= s + paragraph) {
                if !out.is_empty() {
                    out.push_str("\n\n");
                }
                start = Some(time);
                write!(out, "[{}]", video_clock(time)).unwrap();
            }
            out.push(' ');
            out.push_str(&words);
            last = words;
        }
    }
    Ok(out)
}
