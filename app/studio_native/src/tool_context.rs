//! Вызовы в тексте и сжатие результатов инструментов внутри текущего хода.
use crate::chat::message_size;
use crate::schema::at;
use crate::text::trim;
use crate::web::web_links;
use pyo3::exceptions::{PyRecursionError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
use regex::Regex;
use std::sync::LazyLock;

type Call<'py> = (Bound<'py, PyAny>, Bound<'py, PyAny>);

#[pyfunction]
pub fn text_calls<'py>(py: Python<'py>, text: &str) -> PyResult<(String, Vec<Call<'py>>)> {
    static BLOCK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?s)<tool_call>(.*?)</tool_call>").unwrap());
    static NAME: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#""name"[\s\x1c-\x1f]*:[\s\x1c-\x1f]*"([^"]{1,128})""#).unwrap()
    });
    let mut calls = vec![];
    let mut rest = String::new();
    let mut offset = 0;
    for capture in BLOCK.captures_iter(text) {
        let span = capture.get(0).unwrap();
        let body = trim(&capture[1]);
        // Для текстового протокола сохраняем точное представление json.dumps, включая пробелы
        // и одиночные суррогаты. Неизвестный блок остаётся в тексте ответа.
        let json = py.import("json")?;
        match json.call_method1("loads", (body,)) {
            Ok(data) => {
                let Some(name) = at(&data, &["name"]).filter(|s| {
                    s.is_instance_of::<PyString>()
                        && (1..=128).contains(&s.len().unwrap_or_default())
                }) else {
                    continue;
                };
                let args = match at(&data, &["arguments"]) {
                    None => PyString::new(py, "{}").into_any(),
                    Some(v) if v.is_instance_of::<PyString>() => v,
                    Some(v) => {
                        match json.call_method("dumps", (v,), Some(&obj!(py,"ensure_ascii"=>false)))
                        {
                            Ok(s) => s,
                            Err(err) if err.is_instance_of::<PyRecursionError>(py) => {
                                PyString::new(py, body).into_any()
                            }
                            Err(err) => return Err(err),
                        }
                    }
                };
                calls.push((name, args));
            }
            Err(err)
                if err.is_instance_of::<PyValueError>(py)
                    || err.is_instance_of::<PyRecursionError>(py) =>
            {
                let Some(named) = NAME.captures(body) else {
                    continue;
                };
                calls.push((
                    PyString::new(py, &named[1]).into_any(),
                    PyString::new(py, body).into_any(),
                ));
            }
            Err(err) => return Err(err),
        }
        rest.push_str(&text[offset..span.start()]);
        offset = span.end();
    }
    rest.push_str(&text[offset..]);
    Ok((trim(&rest).to_owned(), calls))
}

fn excerpt(
    py: Python<'_>,
    text: &str,
    len: usize,
    limit: usize,
    cut: &str,
) -> PyResult<Option<(String, usize)>> {
    let suffix = cut.chars().count();
    if len <= limit.saturating_add(suffix) || text.ends_with(cut) {
        return Ok(None);
    }
    let end = text
        .char_indices()
        .nth(limit)
        .map_or(text.len(), |(i, _)| i);
    let mut result = text[..end].to_owned();
    let included = web_links(py, &result, Some(limit))?;
    let mut extra = 0;
    for (key, value) in web_links(py, text, Some(limit))?.iter() {
        let n = value.len()? + 1;
        if extra + n <= limit && !included.contains(key)? {
            result.push('\n');
            result.push_str(value.extract()?);
            extra += n;
        }
    }
    result.push_str(cut);
    let new_len = limit + extra + suffix;
    Ok((new_len < len).then(|| (result, len - new_len)))
}

#[pyfunction]
pub fn tool_excerpt(py: Python<'_>, text: &str, limit: usize, cut: &str) -> PyResult<String> {
    Ok(excerpt(py, text, text.chars().count(), limit, cut)?
        .map_or_else(|| text.to_owned(), |(s, _)| s))
}

#[pyfunction]
pub fn compact_tools(
    messages: &Bound<'_, PyList>,
    request: &Bound<'_, PyList>,
    ratio: f64,
    spec: usize,
    budget: i64,
    limit: usize,
    cut: &str,
) -> PyResult<usize> {
    let py = messages.py();
    let (mut chars, pics, _) = message_size(py, request)?;
    let tokens = |n: usize| (n as f64 / ratio).ceil() as usize + 1000 * pics + spec;
    // У request может быть другое системное сообщение. Остальные строки общие,
    // поэтому по мере замены достаточно вычитать число исключённых знаков.
    for (i, msg) in messages.iter().enumerate() {
        if budget >= 0 && tokens(chars) <= budget as usize {
            break;
        }
        if !msg.get_item("role")?.eq("tool")? {
            continue;
        }
        let text = msg.get_item("content")?;
        if let Some((replacement, removed)) = excerpt(py, text.extract()?, text.len()?, limit, cut)?
        {
            let copy = msg.cast::<PyDict>()?.copy()?;
            copy.set_item("content", replacement)?;
            messages.set_item(i, copy)?;
            chars = chars.saturating_sub(removed);
        }
    }
    Ok(tokens(chars))
}
