//! Локальные журналы проекта и заголовки навыков.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyString;
use regex::Regex;
use std::sync::LazyLock;

fn fence(line: &str) -> Option<(u8, usize)> {
    let trimmed = line.trim_start_matches(' ');
    if line.len() - trimmed.len() > 3 {
        return None;
    }
    let marker = *trimmed.as_bytes().first()?;
    if !matches!(marker, 96 | b'~') {
        return None;
    }
    let count = trimmed.bytes().take_while(|&b| b == marker).count();
    (count >= 3).then_some((marker, count))
}

fn strip_examples(text: &str) -> String {
    let mut visible = String::new();
    let mut block = None;
    let mut comment = false;
    let mut lines = text
        .split([
            '\n', '\r', '\u{b}', '\u{c}', '\u{1c}', '\u{1d}', '\u{1e}', '\u{85}', '\u{2028}',
            '\u{2029}',
        ])
        .peekable();
    while let Some(mut line) = lines.next() {
        let marker = fence(line);
        if let Some((kind, size)) = block {
            if let Some((end, n)) = marker
                && kind == end
                && n >= size
                && line.trim_start_matches(' ')[n..].trim().is_empty()
            {
                block = None;
            }
            continue;
        }
        if marker.is_some() && !comment {
            block = marker;
            continue;
        }
        while !line.is_empty() {
            if comment {
                let Some((_, rest)) = line.split_once("-->") else {
                    break;
                };
                line = rest;
                comment = false;
            } else if let Some((before, rest)) = line.split_once("<!--") {
                visible.push_str(before);
                line = rest;
                comment = true;
            } else {
                visible.push_str(line);
                break;
            }
        }
        if lines.peek().is_some() {
            visible.push('\n');
        }
    }
    visible
}

fn entries(text: &str, status: &str) -> usize {
    static HEADING: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?m)^##\s+.+$").unwrap());
    static STATUS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?im)^\s*\*\*Status:\*\*\s*([a-z]+)\s*$").unwrap());
    let visible = strip_examples(&text.replace("\r\n", "\n"));
    HEADING
        .split(&visible)
        .skip(1)
        .filter(|entry| {
            STATUS
                .captures_iter(entry)
                .any(|s| s[1].eq_ignore_ascii_case(status))
        })
        .count()
}

#[pyfunction]
fn journal_entries(py: Python<'_>, text: &str, status: &str) -> usize {
    py.detach(|| entries(text, status))
}

#[pyfunction]
fn skill_prefix(data: &[u8], limit: usize) -> Option<&str> {
    let prefix = &data[..data.len().min(limit)];
    if prefix.contains(&0) {
        return None;
    }
    match std::str::from_utf8(prefix) {
        Ok(s) => Some(s),
        // При срезе внутри корректной последовательности сохраняем полностью прочитанные символы.
        Err(err) if err.error_len().is_none() && data.len() > limit => {
            std::str::from_utf8(&prefix[..err.valid_up_to()]).ok()
        }
        Err(_) => None,
    }
}

fn description<'py>(py: Python<'py>, lines: &[&str]) -> PyResult<Bound<'py, PyAny>> {
    let mut lines = lines.iter();
    let Some(raw) = lines
        .find_map(|line| line.strip_prefix("description:"))
        .map(str::trim)
    else {
        return Ok(PyString::new(py, "").into_any());
    };
    if matches!(raw, "" | ">" | "|" | ">-" | "|-" | ">+" | "|+") {
        let joined = lines
            .take_while(|s| s.starts_with([' ', '\t']))
            .copied()
            .collect::<Vec<_>>()
            .join(" ");
        return Ok(PyString::new(py, &joined).into_any());
    }
    if raw.len() >= 2 && raw.starts_with('"') && raw.ends_with('"') {
        return match py.import("json")?.call_method1("loads", (raw,)) {
            Ok(value) => Ok(value),
            Err(err) if err.is_instance_of::<PyValueError>(py) => {
                Ok(PyString::new(py, &raw[1..raw.len() - 1]).into_any())
            }
            Err(err) => Err(err),
        };
    }
    if raw.len() >= 2 && raw.starts_with('\'') && raw.ends_with('\'') {
        return Ok(PyString::new(py, &raw[1..raw.len() - 1].replace("''", "'")).into_any());
    }
    Ok(PyString::new(py, raw).into_any())
}

#[pyfunction]
fn skill_head<'py>(py: Python<'py>, text: &str) -> PyResult<(Bound<'py, PyAny>, String)> {
    let text = text.trim_start_matches('\u{feff}').replace('\r', "");
    let lines: Vec<_> = text.split('\n').collect();
    if lines[0].trim() == "---"
        && let Some(n) = lines[1..].iter().position(|line| line.trim() == "---")
    {
        return Ok((description(py, &lines[1..=n])?, lines[n + 2..].join("\n")));
    }
    let desc = lines
        .iter()
        .map(|line| line.trim())
        .find(|&s| !s.is_empty() && s != "---")
        .unwrap_or("");
    Ok((
        PyString::new(py, desc.trim_start_matches('#').trim()).into_any(),
        text,
    ))
}

pub(super) fn register(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(journal_entries, module)?)?;
    module.add_function(wrap_pyfunction!(skill_prefix, module)?)?;
    module.add_function(wrap_pyfunction!(skill_head, module)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn headings_inside_comments_are_not_entries() {
        let text = "## A\r\n<!-- x -->**Status:** open\n**Status:** open\n~~~\n## B\n**Status:** open\n~~~\n<!-- ## C -->\n## D\n **STATUS:** OPEN";
        assert_eq!(entries(text, "open"), 2);
        assert_eq!(entries("## A\n**Status:**\n**Status:**\nopen", "open"), 1);
    }
    #[test]
    fn prefix_can_end_mid_character() {
        assert_eq!(skill_prefix("Aя".as_bytes(), 2), Some("A"));
        assert_eq!(skill_prefix(b"A\xd1", 2), None);
        assert_eq!(skill_prefix(b"A\xfftail", 2), None);
    }
}
