//! Разделение вывода утилит и ограничение уже очищенных строк журнала.
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use regex::Regex;
use std::sync::LazyLock;

#[pyfunction]
pub fn worker_lines<'py>(
    py: Python<'py>,
    data: &[u8],
) -> PyResult<(Bound<'py, PyList>, Bound<'py, PyBytes>)> {
    let (out, offset) = split_lines(py, data)?;
    Ok((out, PyBytes::new(py, &data[offset..])))
}

pub(super) fn split_lines<'py>(
    py: Python<'py>,
    data: &[u8],
) -> PyResult<(Bound<'py, PyList>, usize)> {
    let out = PyList::empty(py);
    let tail = for_each_line(data, |line| out.append(PyBytes::new(py, line)))?;
    Ok((out, tail))
}

pub(super) fn for_each_line(
    data: &[u8],
    mut process: impl FnMut(&[u8]) -> PyResult<()>,
) -> PyResult<usize> {
    let mut offset = 0;
    for end in memchr::memchr2_iter(b'\r', b'\n', data) {
        if end > offset {
            process(&data[offset..end])?;
        }
        offset = end + 1;
    }
    Ok(offset.max(data.len().saturating_sub(6000)))
}

#[pyfunction]
pub fn worker_line(line: &[u8]) -> String {
    static ANSI: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\x1b\[[0-9;?]*[A-Za-z]").unwrap());
    ANSI.replace_all(&String::from_utf8_lossy(line), "")
        .into_owned()
}

#[pyfunction]
pub fn youtube_login(line: &str) -> bool {
    static LOGIN: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(
            r"(?im)^ERROR: \[youtube(?::tab)?\][^\r\n]*Sign in to confirm you[’']re not a bot",
        )
        .unwrap()
    });
    LOGIN.is_match(line)
}

#[pyfunction]
pub fn extraction_error(line: &str) -> bool {
    line.contains("Unable to extract") || line.contains("Unsupported URL")
}

#[pyfunction]
pub fn worker_output<'py>(
    py: Python<'py>,
    line: &str,
    paths: Vec<String>,
    secrets: Vec<String>,
    event: bool,
    used: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let mut line = line.to_string();
    for path in paths {
        line = line.replace(&(path + "/"), "");
    }
    for secret in secrets {
        line = line.replace(&secret, "***");
    }
    if let Some((end, _)) = line.char_indices().nth(3000) {
        line.truncate(end);
    }
    let out = PyDict::new(py);
    if line.contains("larger than max-filesize") {
        out.set_item("reason", "quota")?;
    }
    if event {
        return Ok(out);
    }
    if youtube_login(&line) {
        out.set_item("youtube_login", true)?;
    }
    if extraction_error(&line) {
        out.set_item("download_error", "extractor")?;
    } else if line.contains("HTTP Error 403") || line.contains("HTTP Error 429") {
        out.set_item("download_error", "blocked")?;
    }
    if line.contains("No space left on device") || line.contains("Disk quota exceeded") {
        out.set_item("reason", "space")?;
    }
    if let Some((_, command)) = line.split_once("Команда: ") {
        out.set_item("command", command)?;
    } else if line.contains("[DRY-RUN]") {
        out.set_item("command", &line)?;
    }
    let room = (1024usize * 1024).saturating_sub(used);
    if room > 0 {
        line.push('\n');
        let mut end = room.min(line.len());
        while !line.is_char_boundary(end) {
            end -= 1;
        }
        out.set_item("data", PyBytes::new(py, &line.as_bytes()[..end]))?;
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    #[test]
    fn strip_controls_without_erasing_text() {
        assert_eq!(super::worker_line(b"\x1b[?25lOK\x1b[0m\xff"), "OK�");
        assert!(super::youtube_login(
            "a\nERROR: [youtube:tab] Sign in to confirm you’re not a bot"
        ));
    }
}
