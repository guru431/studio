//! Составные сообщения, изображения, окно модели и планирование пересказа.
use crate::chat::{message_size, summary_transcript};
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyDict, PyInt, PyList, PyString};
use std::fmt::Write;

#[pyfunction]
pub fn chat_document(
    name: &str,
    text: Option<&str>,
    excerpt: bool,
    language: Option<&str>,
) -> String {
    // Пока OCR не завершён, оценка окна использует прежнее строковое представление NULL.
    let text = text.unwrap_or("None");
    let mut out = String::from("<document name=\"");
    attribute(&mut out, name);
    out.push_str(if excerpt {
        "\" excerpts=\"true\">\n"
    } else {
        "\">\n"
    });
    document_body(&mut out, text, language.filter(|_| !excerpt));
    out.push_str("\n</document>\n\n");
    out
}

pub fn attribute(out: &mut String, name: &str) {
    for c in name.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            '\'' => out.push_str("&#x27;"),
            _ => out.push(c),
        }
    }
}

fn document_body(out: &mut String, text: &str, language: Option<&str>) {
    if let Some(lang) = language {
        let (mut width, mut run) = (3, 0);
        for b in text.bytes() {
            if b == b'`' {
                run += 1;
                width = width.max(run + 1);
            } else {
                run = 0;
            }
        }
        let fence = "`".repeat(width);
        write!(out, "{fence}{lang}\n{text}\n{fence}").unwrap();
    } else {
        out.push_str(text);
    }
}

fn text_part<'py>(py: Python<'py>, value: &str) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    d.set_item("type", "text")?;
    d.set_item("text", value)?;
    Ok(d)
}

/// Два сообщения пользователя подряд (ответ между ними — ошибка или пустой): одно — тексты через
/// пустую строку, картинки — по порядку. Шаблоны Gemma требуют чередования ролей.
#[pyfunction]
pub fn merge_content<'py>(
    py: Python<'py>,
    first: &Bound<'py, PyAny>,
    second: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyAny>> {
    let mut txt = String::new();
    let mut extra = vec![];
    let mut plain = true;
    let mut push = |s: &str| {
        if !s.is_empty() {
            if !txt.is_empty() {
                txt.push_str("\n\n");
            }
            txt.push_str(s);
        }
    };
    for content in [first, second] {
        if content.is_instance_of::<PyString>() {
            push(content.extract()?);
        } else {
            plain = false;
            for part in content.try_iter()? {
                let part = part?;
                if part.get_item("type")?.eq("text")? {
                    push(part.get_item("text")?.extract()?);
                } else {
                    extra.push(part);
                }
            }
        }
    }
    if plain {
        return txt.into_bound_py_any(py);
    }
    let result = PyList::empty(py);
    result.append(text_part(py, &txt)?)?;
    for p in extra {
        result.append(p)?;
    }
    Ok(result.into_any())
}

#[pyfunction]
pub fn edit_content<'py>(
    py: Python<'py>,
    content: &Bound<'py, PyAny>,
    text: &str,
    prepend: bool,
) -> PyResult<Bound<'py, PyAny>> {
    if !prepend && text.is_empty() {
        return Ok(content.clone());
    }
    let edit = |s: &str| {
        if prepend {
            format!("{text}{s}")
        } else {
            s.replacen(text, "", 1)
        }
    };
    if content.is_instance_of::<PyString>() {
        return edit(content.extract()?).into_bound_py_any(py);
    }
    let list = content.cast::<PyList>()?;
    for (i, p) in list.iter().enumerate() {
        if p.get_item("type")?.eq("text")? {
            let value = p.get_item("text")?;
            let s = value.extract::<&str>()?;
            if !prepend && !s.contains(text) {
                continue;
            }
            let out = list.get_slice(0, list.len());
            let item = p.cast::<PyDict>()?.copy()?;
            item.set_item("text", edit(s))?;
            out.set_item(i, item)?;
            return Ok(out.into_any());
        }
    }
    if !prepend {
        return Ok(content.clone());
    }
    let out = list.get_slice(0, list.len());
    out.insert(0, text_part(py, text)?)?;
    Ok(out.into_any())
}

#[pyfunction]
pub fn cap_images(
    py: Python<'_>,
    messages: &Bound<'_, PyList>,
    mut left: usize,
    dropped: &str,
) -> PyResult<()> {
    for msg in messages.iter().rev() {
        let value = msg.get_item("content")?;
        let Ok(parts) = value.cast::<PyList>() else {
            continue;
        };
        let out = parts.get_slice(0, parts.len());
        for (i, p) in parts.iter().enumerate().rev() {
            if p.get_item("type")?.eq("image_url")? {
                if left > 0 {
                    left -= 1;
                } else {
                    out.set_item(i, text_part(py, dropped)?)?;
                }
            }
        }
        msg.set_item("content", out)?;
    }
    Ok(())
}

#[pyfunction]
pub fn photo_parts<'py>(
    py: Python<'py>,
    messages: &Bound<'py, PyList>,
    refs: &Bound<'py, PyDict>,
    missing: Option<&str>,
) -> PyResult<Bound<'py, PyList>> {
    let out = PyList::empty(py);
    for msg in messages.iter() {
        let msg = msg.cast::<PyDict>()?;
        let Some(parts) = msg
            .get_item("content")?
            .and_then(|v| v.cast_into::<PyList>().ok())
        else {
            out.append(msg)?;
            continue;
        };
        let copy = msg.copy()?;
        let content = PyList::empty(py);
        for item in parts.iter() {
            let part = item.cast::<PyDict>()?;
            if let Some(missing) = missing {
                if let Some(id) = part.get_item("media_id")? {
                    let url = refs.as_any().get_item(id)?;
                    if url.is_truthy()? {
                        let image = PyDict::new(py);
                        image.set_item("url", url)?;
                        let p = PyDict::new(py);
                        p.set_item("type", "image_url")?;
                        p.set_item("image_url", image)?;
                        content.append(p)?;
                    } else {
                        content.append(text_part(py, missing)?)?;
                    }
                    continue;
                }
            } else if part
                .get_item("type")?
                .is_some_and(|s| s.eq("image_url").unwrap_or(false))
            {
                if let Some(image) = part.get_item("image_url")? {
                    if let Some(url) = image.cast::<PyDict>()?.get_item("url")? {
                        if let Some(id) = refs.get_item(url)? {
                            let p = PyDict::new(py);
                            p.set_item("type", "image_url")?;
                            p.set_item("media_id", id)?;
                            content.append(p)?;
                            continue;
                        }
                    }
                }
            }
            content.append(part)?;
        }
        copy.set_item("content", content)?;
        out.append(copy)?;
    }
    Ok(out)
}

/// `usage` шлюза → `{in, out, cached, reasoning}`: только целые >= 0 (не bool); чего нет — ключа нет.
#[pyfunction]
pub fn model_usage<'py>(py: Python<'py>, raw: &Bound<'py, PyDict>) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(py);
    for (key, details, src) in [
        ("in", None, "prompt_tokens"),
        ("out", None, "completion_tokens"),
        ("cached", Some("prompt_tokens_details"), "cached_tokens"),
        (
            "reasoning",
            Some("completion_tokens_details"),
            "reasoning_tokens",
        ),
    ] {
        let d = if let Some(field) = details {
            let Some(d) = raw
                .get_item(field)?
                .and_then(|v| v.cast_into::<PyDict>().ok())
            else {
                continue;
            };
            d
        } else {
            raw.clone()
        };
        if let Some(v) = d.get_item(src)? {
            if v.is_instance_of::<PyInt>() && !v.is_instance_of::<PyBool>() && v.ge(0)? {
                out.set_item(key, v)?;
            }
        }
    }
    Ok(out)
}

#[pyfunction]
pub fn estimate_tokens(py: Python<'_>, messages: &Bound<'_, PyAny>, ratio: f64) -> PyResult<usize> {
    if ratio <= 0. {
        return Err(PyValueError::new_err("ratio"));
    }
    let (chars, pics, _) = message_size(py, messages)?;
    Ok(((chars as f64 / ratio).ceil() as usize).saturating_add(1000 * pics))
}

/// Индекс запроса пользователя, который должен остаться целиком.
#[pyfunction]
pub fn history_end(messages: &Bound<'_, PyList>) -> PyResult<usize> {
    for (i, m) in messages.iter().enumerate().rev() {
        if m.get_item("role")?.eq("user")? {
            return Ok(i);
        }
    }
    Ok(0)
}

type Layout = (Option<i64>, Option<i64>, i64);
type Budget = (i64, i64, i64, i64, i64, f64);

#[pyfunction]
pub fn summary_plan(
    py: Python<'_>,
    turns: &Bound<'_, PyAny>,
    limit: i64,
    rate: f64,
    layout: Layout,
    seed: i64,
    budget: Budget,
) -> PyResult<Option<(String, i64)>> {
    let (reserve, tokens, note, ending, rounds, min_rate) = budget;
    let batch_size = |ratio: f64| {
        (((limit - reserve - tokens) as f64 - (note as f64 / ratio).ceil()) * ratio) as i64 - ending
    };
    let mut batch = batch_size(rate);
    let transcript = summary_transcript(py, turns)?;
    let len = transcript.chars().count() as i64;
    let (plain, part, count) = layout;
    if let Some(plain) = plain {
        let framing = "Summary so far:\n\n\nTranscript:\n".len() as i64 + ending;
        if len <= batch && len + seed + framing <= plain {
            return Ok(Some((transcript, batch)));
        }
        let head = seed.max((tokens as f64 * rate) as i64) + framing;
        if batch + head > plain {
            // Leave room for a dense transcript and the previous handoff within both limits.
            let parts = part
                .map(|size| size.saturating_mul(count))
                .unwrap_or(if count != 0 { batch + head } else { 0 });
            batch = batch_size(rate.min(min_rate)).min(plain.max(parts) - head);
        }
    }
    Ok((batch > 0 && len <= batch.saturating_mul(rounds)).then_some((transcript, batch)))
}
