//! Проверки OCR на неизменяемом тексте. Свидетелем считается страница, не число повторений.
use super::text::{lines, lines_with_ends, space, trim, word};
use pyo3::prelude::*;
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::sync::LazyLock;

#[pyfunction]
pub fn garbled_chars(py: Python<'_>, text: &str) -> usize {
    py.detach(||text.matches("(cid:").count()+text.chars().filter(|c|
        matches!(c,'\u{fffd}'|'\u{e000}'..='\u{f8ff}'|'\u{f0000}'..='\u{ffffd}'|'\u{100000}'..='\u{10fffd}')).count())
}

#[pyfunction]
pub fn alnum_count(text: &str) -> usize {
    text.chars().filter(|&ch| ch != '_' && word(ch)).count()
}

#[pyfunction]
pub fn repeated(text: &str) -> bool {
    let (mut prev, mut count) = ("", 0);
    for line in lines(text).map(trim) {
        count = if line == prev { count + 1 } else { 1 };
        if count == 8 && line.chars().count() >= 12 && alnum_count(line) >= 6 {
            return true;
        }
        prev = line;
    }
    false
}

#[pyfunction]
pub fn preserves_lines(original: &str, candidate: &str) -> bool {
    let mut rest = lines(candidate);
    lines(original)
        .filter(|s| !trim(s).is_empty())
        .all(|expected| rest.any(|s| s == expected))
}

static FENCE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^ {0,3}(\x60{3,}|~{3,})").unwrap());
static PROTECTED: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"[<>{}\[\]\x60|$@\\/_*=:#~]|^[\s\x1c-\x1f]*(?:[-+>#]|\d+\.)[\s\x1c-\x1f]").unwrap()
});
static MIXED: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[а-яёa-z]{4,}").unwrap());

fn editable<'a>(line: &'a str, fence: &mut Option<&'a str>) -> bool {
    let marker = FENCE.find(line).map(|m| m.as_str().trim_start());
    if let Some(open) = *fence {
        if marker.is_some_and(|s| s.starts_with(open) && trim(line).len() == s.len()) {
            *fence = None;
        }
    } else if marker.is_some() {
        *fence = marker;
    } else {
        return !line.starts_with("    ") && !line.starts_with('\t') && !PROTECTED.is_match(line);
    }
    false
}

fn candidate(line: &str) -> Option<String> {
    let mut result = String::new();
    let mut written = 0;
    for m in MIXED.find_iter(line) {
        let w = m.as_str();
        let mut latin = w.match_indices(|c: char| c.is_ascii_lowercase());
        let Some((pos, ch)) = latin.next() else {
            continue;
        };
        if latin.next().is_some() {
            continue;
        }
        let Some(index) = "aceopxy".find(ch) else {
            continue;
        };
        if line[..m.start()]
            .chars()
            .next_back()
            .is_some_and(|c| !(space(c) || matches!(c, '(' | '«')))
        {
            continue;
        }
        let mut after = line[m.end()..].chars();
        if let Some(c) = after.next() {
            if !(space(c) || ",!?;:)»".contains(c) || (c == '.' && after.next().is_none_or(space)))
            {
                continue;
            }
        }
        let at = m.start() + pos;
        result.push_str(&line[written..at]);
        result.push("асеорху".chars().nth(index).unwrap());
        written = at + 1;
    }
    if written == 0 {
        return None;
    }
    result.push_str(&line[written..]);
    Some(result)
}

#[pyfunction]
pub fn suspect_words(py: Python<'_>, text: &str) -> bool {
    py.detach(|| {
        let mut fence = None;
        lines_with_ends(text).any(|s| editable(s, &mut fence) && candidate(s).is_some())
    })
}

#[pyfunction]
pub fn reconcile(
    py: Python<'_>,
    pages: HashMap<i64, String>,
    targets: Vec<i64>,
) -> HashMap<i64, String> {
    py.detach(|| {
        let mut witnesses = HashMap::new();
        let mut own = HashMap::new();
        for (n, text) in &pages {
            let mut fence = None;
            let unique: HashSet<_> = lines_with_ends(text)
                .filter(|s| editable(s, &mut fence))
                .map(trim)
                .collect();
            for &line in &unique {
                *witnesses.entry(line).or_insert(0usize) += 1;
            }
            own.insert(n, unique);
        }
        let mut result = HashMap::new();
        for n in targets {
            let Some(text) = pages.get(&n) else { continue };
            let mut fence = None;
            let mut out = String::with_capacity(text.len());
            for line in lines_with_ends(text) {
                if let Some(s) = editable(line, &mut fence)
                    .then(|| candidate(line))
                    .flatten()
                {
                    let key = trim(&s);
                    if witnesses.get(key).copied().unwrap_or(0)
                        >= 2 + usize::from(own[&n].contains(key))
                    {
                        out.push_str(&s);
                        continue;
                    }
                }
                out.push_str(line);
            }
            if &out != text {
                result.insert(n, out);
            }
        }
        result
    })
}

fn cyrillic(text: &str) -> Vec<regex::Match<'_>> {
    static RE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[А-Яа-яЁё]{4,}").unwrap());
    RE.find_iter(text)
        .filter(|m| {
            !text[..m.start()].chars().next_back().is_some_and(word)
                && !text[m.end()..].chars().next().is_some_and(word)
        })
        .collect()
}

#[pyfunction]
pub fn correct_heading(title: &str, crop: &str) -> Option<String> {
    let original = cyrillic(title);
    if original.len() != 4 {
        return None;
    }
    let words = cyrillic(crop);
    let mut change = None;
    for span in words.windows(4) {
        if span
            .windows(2)
            .any(|pair| !crop[pair[0].end()..pair[1].start()].chars().all(space))
        {
            continue;
        }
        let mut diffs = original.iter().zip(span).filter_map(|(a, b)| {
            let upper = b.as_str().to_uppercase();
            (a.as_str() != upper).then_some((a, upper))
        });
        let (a, b) = diffs.next()?;
        if diffs.next().is_none()
            && a.len() == b.len()
            && a.as_str()
                .chars()
                .zip(b.chars())
                .filter(|(x, y)| x != y)
                .count()
                == 1
        {
            let mut corrected = title.to_string();
            corrected.replace_range(a.range(), &b);
            if change.as_ref().is_some_and(|known| known != &corrected) {
                return None;
            }
            change = Some(corrected);
        }
    }
    change
}

static TAG: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"<[/!?a-zA-Z][^>\n]{0,2000}>").unwrap());
static IMAGE: LazyLock<Regex> =
    LazyLock::new(|| Regex::new(r"!\[[^\]\n]{0,500}\]\([^\)\n]{0,2000}\)").unwrap());

#[pyfunction]
pub fn unwrap_ocr(text: &str, layout: bool) -> &str {
    static OPEN: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)^(\x60{3,}|~{3,})[ \t]*(markdown|md|json)?$").unwrap());
    let text = trim(text);
    let Some((line, rest)) = text.split_once('\n') else {
        return text;
    };
    let Some(c) = OPEN.captures(line.trim_end_matches(space)) else {
        return text;
    };
    if layout
        || c.get(2)
            .is_some_and(|tag| matches!(tag.as_str().to_lowercase().as_str(), "md" | "markdown"))
    {
        let (body, closing) = rest.rsplit_once('\n').unwrap_or(("", rest));
        if trim(closing) == &c[1] {
            return trim(body);
        }
    }
    text
}

#[pyfunction]
pub fn visible_chars(py: Python<'_>, markdown: &str) -> PyResult<usize> {
    let cleaned = py.detach(|| {
        let text = IMAGE.replace_all(markdown, " ");
        TAG.replace_all(&text, " ").into_owned()
    });
    if cleaned.contains('&') {
        Ok(alnum_count(
            py.import("html")?
                .call_method1("unescape", (cleaned,))?
                .extract()?,
        ))
    } else {
        Ok(alnum_count(&cleaned))
    }
}

#[pyfunction]
pub fn extends_ocr(py: Python<'_>, original: &str, candidate: &str) -> PyResult<bool> {
    let base = visible_chars(py, original)?;
    Ok(visible_chars(py, candidate)? >= base + 20.max(base / 4)
        && preserves_lines(original, candidate))
}

#[pyfunction]
pub fn ocr_heading(text: &str) -> Option<(usize, &str)> {
    static HEADING: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^(?:#{1,6}[ \t]+|\*\*|<h[1-6]>)?([А-ЯЁ]{4,}(?:(?:[ \t]+|[ \t]*\n[ \t]*)[А-ЯЁ]{4,}){3})").unwrap()
    });
    let m = HEADING.captures(text)?.get(1)?;
    if text[m.end()..].starts_with(word) {
        return None;
    }
    Some((m.start(), m.as_str()))
}

#[pyfunction]
pub fn repair_heading(text: &str, start: (usize, &str), crop: &str) -> String {
    static PREFIX: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?m)^#{1,6}[ \t]+").unwrap());
    let crop = crop
        .char_indices()
        .nth(8000)
        .map_or(crop, |(i, _)| &crop[..i]);
    let (at, title) = start;
    if let Some(after) = text.get(at..).and_then(|s| s.strip_prefix(title)) {
        if let Some(corrected) = correct_heading(title, &PREFIX.replace_all(crop, "")) {
            return format!("{}{corrected}{after}", &text[..at]);
        }
    }
    text.to_owned()
}

#[pyfunction]
pub fn ocr_warning(py: Python<'_>, text: &str) -> bool {
    garbled_chars(py, text) > 0 || (!TAG.is_match(text) && suspect_words(py, text))
}

#[pyfunction]
pub fn reconcile_ocr(
    py: Python<'_>,
    mut pages: HashMap<i64, String>,
    targets: Vec<i64>,
) -> HashMap<i64, String> {
    py.detach(|| pages.retain(|_, s| !TAG.is_match(s)));
    if pages.len() < 3 {
        return HashMap::new();
    }
    reconcile(py, pages, targets)
}
