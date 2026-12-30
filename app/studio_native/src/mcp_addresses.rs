//! Адреса в произвольных ключах и значениях аргументов защищённого чата.
use crate::text::{space, word};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;
use std::borrow::Cow;
use std::net::Ipv6Addr;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;

// regex использует Unicode 16. Для младших версий CPython новые буквы и
// цифры ещё не входят в \w и \d. Они остаются разделителями у границы адреса.
fn compatible(text: &str, minor: u8) -> Cow<'_, str> {
    static V14: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\pL\pN&&\P{Age:14.0}]").unwrap());
    static V15: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\pL\pN&&\P{Age:15.0}]").unwrap());
    static V15_1: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"[\pL\pN&&\P{Age:15.1}]").unwrap());
    let newer = match minor {
        11 => &*V14,
        12 => &*V15,
        13 => &*V15_1,
        _ => return Cow::Borrowed(text),
    };
    newer.replace_all(text, "\u{fffd}")
}

// [a-z] при игнорировании регистра в Python охватывает также İ, ı, ſ и K.
// Границы слов определяются по буквам, числам и подчёркиванию.
static DIRECT: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(concat!(
        r"(?:^|[^\pL\pN_])(?i:[a-zİı][a-zİı0-9+.-]{0,15}://|www\.)",
        r"|(?:^|[^\pL\pN_:/])//(?i:[a-zİı0-9-]+\.[a-zİı0-9-]+)",
        r"|(?:^|[^\pL\pN_-])(?i:xn--[a-zİı0-9-])"
    ))
    .unwrap()
});
static IPV4: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?:^|[^\pL\pN_.])(?:\d{1,3}\.){3}\d{1,3}").unwrap());
static IPV6: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"(?:^|[^\pL\pN_:.])([a-fA-F0-9:.]*:[a-fA-F0-9:.]+)").unwrap());
static HOST: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(concat!(
        r"(?:^|[^\pL\pN_./\\-])",
        r"(?i)((?:[a-zİı0-9](?:[a-zİı0-9-]{0,61}[a-zİı0-9])?\.)+[a-zİı]{2,63})"
    ))
    .unwrap()
});
static IDN: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(?:^|[^\pL\pN_./\\-])(?:[\pL\pN][\pL\pN_-]*\.)+([\pL\p{Nl}\p{No}]{2,63})").unwrap()
});
static DIGIT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\d").unwrap());
static PORT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^:\d{1,5}").unwrap());

const ZONES: &str = "com net org biz ru su ua by kz uz uk de fr eu cn jp nl io co tv pw tk gq icu onion online website";
const FILES: &str = "md markdown txt rst csv tsv json jsonl yaml yml toml ini cfg conf env log xml html htm css scss js mjs cjs jsx \
    ts tsx vue py pyi ipynb sh bash zsh ps1 psm1 bat cmd exe dll so bin dat bak tmp lock sql db sqlite rs go rb \
    php java kt c h cc cpp hpp cs swift pdf doc docx xls xlsx ppt pptx odt ods rtf zip gz tgz tar bz2 xz rar png \
    jpg jpeg gif webp svg ico bmp tif tiff heic mp3 wav ogg flac m4a mp4 mkv mov webm avi srt vtt parquet";

fn host_end(tail: &str) -> bool {
    !tail
        .strip_prefix('.')
        .unwrap_or(tail)
        .starts_with(|c| word(c) || c == '-')
}

fn suffix_len(tail: &str) -> usize {
    if let Some(after) = tail.strip_prefix('/') {
        return usize::from(!after.starts_with(|c| space(c) || c == '/') && !DIGIT.is_match(after));
    }
    PORT.find(tail)
        .filter(|port| !DIGIT.is_match(&tail[port.end()..]))
        .map_or(0, |port| port.end())
}

fn address(text: &str) -> bool {
    if !text.contains(['.', ':', '-']) {
        return false;
    }
    if DIRECT.is_match(text) {
        return true;
    }
    if text.contains(':')
        && IPV6.captures_iter(text).any(|captures| {
            let token = captures.get(1).unwrap();
            let mut candidate = token.as_str();
            // Точка может отделять адрес от следующего слова.
            if text[token.end()..].starts_with(word) {
                let Some((before, _)) = candidate.rsplit_once('.') else {
                    return false;
                };
                candidate = before;
            }
            candidate.trim_end_matches('.').parse::<Ipv6Addr>().is_ok()
        })
    {
        return true;
    }
    if !text.contains('.') {
        return false;
    }
    if IPV4.find_iter(text).any(|token| {
        let tail = &text[token.end()..];
        !DIGIT.is_match(tail.strip_prefix('.').unwrap_or(tail))
    }) {
        return true;
    }
    // Пути, версии и выражения вроде app.py:42 и a.value/2 пропускаем.
    let mut consumed = 0;
    for captures in HOST.captures_iter(text) {
        let host = captures.get(1).unwrap();
        let tail = &text[host.end()..];
        if host.start() < consumed || !host_end(tail) {
            continue;
        }
        // Учитываем и номер строки файла: в app.py:42x.zz/ цифры 42
        // уже прочитаны как часть предыдущего совпадения.
        let suffix = suffix_len(tail);
        consumed = host.end() + suffix;
        let name = captures[1].to_lowercase();
        let mut labels = name.rsplit('.');
        let zone = labels.next().unwrap_or_default();
        let parent = labels.next().unwrap_or_default();
        if ZONES.split_ascii_whitespace().any(|z| z == zone)
            || (suffix != 0 && !FILES.split_ascii_whitespace().any(|ext| ext == zone))
            || (labels.next().is_some()
                && matches!(parent, "co" | "com" | "net" | "org" | "gov" | "edu" | "ac"))
        {
            return true;
        }
    }
    !text.is_ascii()
        && IDN.captures_iter(text).any(|captures| {
            !captures[1].is_ascii() && host_end(&text[captures.get(1).unwrap().end()..])
        })
}

#[pyfunction]
pub fn argument_url(value: &Value<'_>) -> PyResult<bool> {
    let minor = value.py().version_info().minor;
    let mut pending = vec![value.clone()];
    while let Some(node) = pending.pop() {
        if let Ok(text) = node.cast::<PyString>() {
            let raw = text.to_string_lossy();
            if address(&compatible(&raw, minor)) {
                return Ok(true);
            }
        } else if let Ok(map) = node.cast::<PyDict>() {
            for (key, value) in map {
                pending.push(key);
                pending.push(value);
            }
        } else if let Ok(list) = node.cast::<PyList>() {
            pending.extend(list.iter());
        }
    }
    Ok(false)
}

#[test]
fn newly_assigned_letters_at_a_host_boundary() {
    for (first_minor, point) in [(12, '\u{11f04}'), (13, '\u{2ebf0}'), (14, '\u{1c89}')] {
        let text = format!("{point}x.com");
        for minor in 11..=14 {
            assert_eq!(address(&compatible(&text, minor)), minor < first_minor);
        }
    }
}
