//! Границы считаются в символах Unicode, а не в байтах UTF-8.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use regex::Regex;
use std::collections::BTreeMap;
use std::sync::LazyLock;

pub fn space(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\u{1c}'..='\u{1f}')
}

pub fn trim(s: &str) -> &str {
    s.trim_matches(space)
}

pub fn lines_with_ends(text: &str) -> impl Iterator<Item = &str> {
    static BREAK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"\r\n|[\n\r\x0b\x0c\x1c-\x1e\u0085\u2028\u2029]").unwrap());
    let mut start = 0;
    BREAK
        .find_iter(text)
        .map(|m| m.end())
        .chain([text.len()])
        .filter_map(move |end| {
            let line = &text[start..end];
            start = end;
            (!line.is_empty()).then_some(line)
        })
}

pub fn lines(text: &str) -> impl Iterator<Item = &str> {
    lines_with_ends(text).map(|s| {
        s.trim_end_matches([
            '\r', '\n', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
        ])
    })
}

pub fn word(c: char) -> bool {
    static WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\p{L}\p{N}]").unwrap());
    c == '_'
        || if c.is_ascii() {
            c.is_ascii_alphanumeric()
        } else {
            WORD.is_match(c.encode_utf8(&mut [0; 4]))
        }
}

// Убывающий приоритет: пустая строка, строка HTML-таблицы, перевод строки,
// предложение, пробельный пробег. Нулевая длина допустима после </tr> и 。！？
fn cuts(chars: &[char], level: u8) -> impl Iterator<Item = (usize, usize)> + '_ {
    let mut pos = 0;
    std::iter::from_fn(move || {
        while let Some(&c) = chars.get(pos) {
            let at = pos;
            pos += 1;
            if level == 1 || level == 3 {
                let split = if level == 1 {
                    c == '>'
                        && pos >= 5
                        && chars[pos - 5..].starts_with(&['<', '/'])
                        && chars[pos - 3].eq_ignore_ascii_case(&'t')
                        && chars[pos - 2].eq_ignore_ascii_case(&'r')
                } else {
                    matches!(c, '。' | '！' | '？')
                        || (matches!(c, '.' | '!' | '?' | '…')
                            && chars.get(pos).is_some_and(|&ch| space(ch)))
                };
                if split {
                    let end = pos;
                    while chars.get(pos).is_some_and(|&ch| space(ch)) {
                        pos += 1;
                    }
                    return Some((end, pos));
                }
            } else if space(c) {
                let mut newlines = usize::from(c == '\n');
                while let Some(&ch) = chars.get(pos).filter(|&&ch| space(ch)) {
                    newlines += usize::from(ch == '\n');
                    pos += 1;
                }
                if level == 4 || newlines >= (if level == 0 { 2 } else { 1 }) {
                    return Some((at, pos));
                }
            }
        }
        None
    })
}

// По ходу обхода упаковываем соседние части. Разделитель последней части хранится отдельно.
#[derive(Default)]
struct Chunk {
    body: String,
    len: usize,
    sep: String,
    sep_len: usize,
}

fn atoms(text: &[char], limit: usize, level: u8, out: &mut Vec<Chunk>) {
    if text.len() <= limit || level == 5 {
        for part in text.chunks(limit) {
            match out.last_mut() {
                Some(last) if last.len + last.sep_len + part.len() <= limit => {
                    last.body.push_str(&last.sep);
                    last.body.extend(part);
                    last.len += last.sep_len + part.len();
                    last.sep.clear();
                    last.sep_len = 0;
                }
                _ => out.push(Chunk {
                    body: part.iter().collect(),
                    len: part.len(),
                    ..Default::default()
                }),
            }
        }
        return;
    }
    let mut pos = 0;
    for (start, end) in cuts(text, level) {
        atoms(&text[pos..start], limit, level + 1, out);
        if out.is_empty() {
            out.push(Chunk::default());
        }
        let last = out.last_mut().unwrap();
        last.sep.extend(&text[start..end]);
        last.sep_len += end - start;
        pos = end;
    }
    atoms(&text[pos..], limit, level + 1, out);
}

#[pyfunction]
pub fn split_translation(
    py: Python<'_>,
    text: &str,
    limit: usize,
) -> PyResult<Vec<(String, String)>> {
    if limit == 0 {
        return Err(PyValueError::new_err("limit"));
    }
    Ok(py.detach(|| {
        let mut out = Vec::new();
        atoms(&text.chars().collect::<Vec<_>>(), limit, 0, &mut out);
        out.into_iter().map(|p| (p.body, p.sep)).collect()
    }))
}

fn starts(text: &[char]) -> impl Iterator<Item = usize> + '_ {
    std::iter::once(0).chain(
        cuts(text, 3)
            .map(|(_, end)| end)
            .filter(|&end| end < text.len()),
    )
}

#[pyfunction]
pub fn translation_tail(text: &str, limit: usize, count: usize) -> String {
    let text = trim(text).chars().collect::<Vec<_>>();
    let at = starts(&text).collect::<Vec<_>>();
    for &pos in &at[at.len().saturating_sub(count)..] {
        if text.len() - pos <= limit {
            return text[pos..].iter().collect();
        }
    }
    let end = &text[text.len().saturating_sub(limit)..];
    if let Some(pos) = end.iter().position(|&c| space(c)) {
        return trim(&end[pos..].iter().collect::<String>()).to_string();
    }
    end.iter().collect()
}

#[pyfunction]
pub fn repeats(previous: &str, text: &str) -> bool {
    let a = trim(previous).chars().collect::<Vec<_>>();
    let b = trim(text).chars().collect::<Vec<_>>();
    if a.is_empty() || b.is_empty() {
        return false;
    }
    let last = &a[starts(&a).last().unwrap()..];
    let end = cuts(&b, 3).next().map_or(b.len(), |(i, _)| i);
    last == &b[..end]
}

#[pyfunction]
pub fn glossary_indices(py: Python<'_>, text: &str, keys: Vec<String>, stem: usize) -> Vec<usize> {
    py.detach(|| {
        keys.iter()
            .enumerate()
            .filter_map(|(i, key)| {
                let first = key.chars().next()?;
                let whole = key.chars().count() < stem;
                let mut pos = 0;
                while let Some(at) = text[pos..].find(key) {
                    let start = pos + at;
                    if !text[..start].chars().next_back().is_some_and(word)
                        && (!whole || !text[start + key.len()..].chars().next().is_some_and(word))
                    {
                        return Some(i);
                    }
                    pos = start + first.len_utf8();
                }
                None
            })
            .collect()
    })
}

#[pyfunction]
pub fn numbered(fragments: Vec<String>) -> String {
    fragments
        .iter()
        .enumerate()
        .map(|(i, fragment)| {
            let chars = trim(fragment).chars().collect::<Vec<_>>();
            let mut out = format!("[{}] ", i + 1);
            let mut pos = 0;
            for (start, end) in cuts(&chars, 2) {
                out.extend(&chars[pos..start]);
                out.push(' ');
                pos = end;
            }
            out.extend(&chars[pos..]);
            out
        })
        .collect::<Vec<_>>()
        .join("\n")
}

// \d у Python допускает десятичные цифры разных письменностей, но не ², ① или Ⅶ.
fn decimal_digits(s: &str) -> bool {
    static DIGITS: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^\d+$").unwrap());
    if s.is_ascii() {
        !s.is_empty() && s.bytes().all(|c| c.is_ascii_digit())
    } else {
        DIGITS.is_match(s)
    }
}

pub fn decimal(s: &str) -> Option<u64> {
    if !decimal_digits(s) {
        return None;
    }
    if s.is_ascii() {
        return s.parse().ok();
    }
    Python::attach(|py| {
        py.get_type::<pyo3::types::PyInt>()
            .call1((s,))
            .ok()?
            .extract()
            .ok()
    })
}

#[pyfunction]
pub fn parse_numbered(answer: &str, count: usize) -> Option<Vec<String>> {
    let mut found = BTreeMap::new();
    let mut current = None;
    let mut tail = false;
    for line in lines(answer).map(trim) {
        if let Some((id, body)) = line
            .strip_prefix('[')
            .and_then(|s| s.split_once(']'))
            .filter(|(id, _)| decimal_digits(id))
        {
            let number = usize::try_from(decimal(id)?).ok()?;
            if number == 0
                || number > count
                || found.insert(number, trim(body).to_string()).is_some()
            {
                return None;
            }
            current = Some(number);
            tail = false;
        } else if let Some(n) = current.filter(|_| !line.is_empty()) {
            let body = found.get_mut(&n)?;
            if !body.is_empty() {
                body.push(' ');
            }
            body.push_str(line);
            tail = true;
        }
    }
    (!tail && found.len() == count && found.values().all(|s| !s.is_empty()))
        .then(|| found.into_values().collect())
}

#[pyfunction]
pub fn translation_untagged(text: &str, glossary: bool) -> String {
    static CONTEXT: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)</?prev[iİı]ous_translat[iİı]on>").unwrap());
    static BOTH: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)</?(?:glossary|prev[iİı]ous_translat[iİı]on)>").unwrap());
    let tag = if glossary { &BOTH } else { &CONTEXT };
    let mut result = text.to_owned();
    while let std::borrow::Cow::Owned(next) = tag.replace_all(&result, "") {
        result = next;
    }
    result
}

#[pyfunction]
pub fn without_echo<'a>(answer: &'a str, context: &str) -> &'a str {
    let context = trim(context);
    if !context.is_empty() {
        if let Some(rest) = answer
            .strip_prefix(context)
            .map(trim)
            .filter(|s| !s.is_empty())
        {
            return rest;
        }
    }
    answer
}

#[pyfunction]
pub fn unwrap_translation<'a>(answer: &'a str, source: &str) -> &'a str {
    const FENCE: &str = "```";
    if source.trim_start_matches(space).starts_with(FENCE) {
        return answer;
    }
    let Some((info, rest)) = trim(answer)
        .strip_prefix(FENCE)
        .and_then(|s| s.split_once('\n'))
    else {
        return answer;
    };
    let Some(body) = rest.strip_suffix(FENCE) else {
        return answer;
    };
    if info.contains('`') || body.contains(FENCE) {
        return answer;
    }
    body.strip_suffix('\n').unwrap_or(body)
}

#[pyfunction]
pub fn language_code(content: &str, langs: &Bound<'_, PyAny>) -> PyResult<Option<String>> {
    for s in content.rsplit(|c| !word(c)) {
        if s.len() == 2 && s.bytes().all(|c| c.is_ascii_lowercase()) && langs.contains(s)? {
            return Ok(Some(s.to_owned()));
        }
    }
    Ok(None)
}
