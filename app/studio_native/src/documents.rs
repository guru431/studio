//! Чтение обычного текста и заголовки документов. Нормализация NFC остаётся общей с поиском.
use crate::text::{space, trim};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyString};
use regex::Regex;
use std::sync::LazyLock;

// В Windows-1251 код 0x98 не определён. Как и в прежнем декодере, заменяем его U+FFFD.
const CP1251: [char; 64] = [
    'Ђ', 'Ѓ', '‚', 'ѓ', '„', '…', '†', '‡', '€', '‰', 'Љ', '‹', 'Њ', 'Ќ', 'Ћ', 'Џ', 'ђ', '‘', '’',
    '“', '”', '•', '–', '—', '�', '™', 'љ', '›', 'њ', 'ќ', 'ћ', 'џ', '\u{a0}', 'Ў', 'ў', 'Ј', '¤',
    'Ґ', '¦', '§', 'Ё', '©', 'Є', '«', '¬', '\u{ad}', '®', 'Ї', '°', '±', 'І', 'і', 'ґ', 'µ', '¶',
    '·', 'ё', '№', 'є', '»', 'ј', 'Ѕ', 'ѕ', 'ї',
];

fn utf16(data: &[u8], threshold: f64) -> Option<&'static str> {
    if matches!(data, [255, 254, ..] | [254, 255, ..]) {
        return Some("utf-16");
    }
    let mut even = 0usize;
    let mut odd = 0usize;
    let mut pairs = data.chunks_exact(2);
    for pair in &mut pairs {
        even += usize::from(matches!(pair[0], 0 | 4));
        odd += usize::from(matches!(pair[1], 0 | 4));
    }
    even += usize::from(matches!(pairs.remainder(), [0 | 4]));
    if even.max(odd) as f64 / ((data.len() / 2).max(1) as f64) < threshold {
        return None;
    }
    Some(if odd >= even {
        "utf-16-le"
    } else {
        "utf-16-be"
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bom_precedes_byte_frequency_and_ties_favour_le() {
        assert_eq!(utf16(b"\xfe\xffA\0B\0", 0.3), Some("utf-16"));
        assert_eq!(utf16(b"\x04\x10\x04\x11", 0.3), Some("utf-16-be"));
        assert_eq!(utf16(b"\x04\x00", 0.3), Some("utf-16-le"));
        assert_eq!(utf16(b"ASCII", 0.3), None);
    }
}

#[pyfunction]
pub fn plain_text<'py>(
    data: &Bound<'py, PyBytes>,
    threshold: f64,
) -> PyResult<Bound<'py, PyString>> {
    let py = data.py();
    let raw = data.as_bytes();
    if let Some(codec) = py.detach(|| utf16(raw, threshold)) {
        // Получаем строку CPython напрямую из UTF-16, без промежуточного буфера UTF-8.
        let text = data
            .call_method1("decode", (codec,))?
            .cast_into::<PyString>()?;
        if text.contains("\0")? {
            return Err(PyValueError::new_err("utf16"));
        }
        return Ok(text);
    }
    if let Ok(s) = std::str::from_utf8(raw.strip_prefix(b"\xef\xbb\xbf").unwrap_or(raw)) {
        return Ok(PyString::new(py, s));
    }
    let decoded: String = py.detach(|| {
        raw.iter()
            .map(|&b| match b {
                0..=127 => b as char,
                128..=191 => CP1251[b as usize - 128],
                _ => char::from_u32('А' as u32 + (b - 192) as u32).unwrap(),
            })
            .collect()
    });
    Ok(PyString::new(py, &decoded))
}

#[pyfunction]
pub fn document_name(filename: &str, limit: usize) -> String {
    let name = filename
        .rsplit(['/', '\\'])
        .find(|s| !matches!(*s, "" | "."))
        .unwrap_or_default();
    let filtered: String = name.chars().filter(|c| !c.is_ascii_control()).collect();
    let result: String = trim(&filtered).chars().take(limit).collect();
    if result.is_empty() {
        "file".to_owned()
    } else {
        result
    }
}

#[pyfunction]
pub fn rename_document(raw: &str, old: &str, limit: usize) -> PyResult<String> {
    static EXT: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^\.[a-zA-Z0-9İıſK]{1,8}$").unwrap());
    let mut name = raw
        .split(|c: char| space(c) || c.is_control())
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ");
    let ext = old
        .rfind('.')
        .map(|i| &old[i..])
        .filter(|s| EXT.is_match(s) && s.chars().any(|c| c.is_alphabetic()))
        .unwrap_or_default();
    let n = ext.chars().count();
    if n > 0 && name.to_lowercase().ends_with(&ext.to_lowercase()) {
        if let Some((i, _)) = name.char_indices().rev().nth(n - 1) {
            name.truncate(i);
        } else {
            name.clear();
        }
        name.truncate(name.trim_end_matches(space).len());
    }
    if name.is_empty() || name.chars().count() + n > limit {
        return Err(PyValueError::new_err(format!(
            "имя — от 1 до {} знаков",
            limit as i64 - n as i64
        )));
    }
    name.push_str(ext);
    Ok(name)
}
