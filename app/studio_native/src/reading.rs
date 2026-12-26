//! Чтение разобранного Word, фрагменты CommonMark и части перевода.
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PySlice};
use regex::Regex;
use std::fmt::Write;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;

pub(super) fn node_text(node: &Value<'_>) -> PyResult<String> {
    Ok(node
        .getattr("text")?
        .extract::<Option<String>>()?
        .unwrap_or_default())
}

#[pyfunction]
pub fn word_content(
    root: &Value<'_>,
    annotations: &Bound<'_, PyDict>,
    detailed: bool,
    w: &str,
) -> PyResult<String> {
    static REF: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)\b(?:PAGE)?REF\s+([^\s\\]+)").unwrap());
    static STYLE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)heading|заголовок").unwrap());
    static TERMS: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"(?i)\b(?:форм[а-я]*\s+передач[а-я]*|калибр[а-я]*)\b").unwrap()
    });
    let mut paragraphs = Vec::new();
    let mut section = String::new();
    let mut terms = Vec::new();
    let targets = PyDict::new(root.py());
    let id = format!("{w}id");
    let name = format!("{w}name");
    let style = format!("{w}pPr/{w}pStyle");
    let val = format!("{w}val");
    for p in root.call_method1("iter", (format!("{w}p"),))?.try_iter()? {
        let p = p?;
        let mut text = String::new();
        let mut marks = Vec::new();
        for node in p.call_method0("iter")?.try_iter()? {
            let node = node?;
            let attr = node.getattr("tag")?;
            let tag = attr.extract::<&str>()?;
            let tag = tag.strip_prefix(w).unwrap_or(tag);
            match tag {
                "t" => text.push_str(&node_text(&node)?),
                _ if !detailed => continue,
                "delText" => write!(text, "[-{}-]", node_text(&node)?).unwrap(),
                "ins" => text.push_str("[+]"),
                "footnoteReference" | "endnoteReference" | "commentReference" => {
                    let key = tag.trim_end_matches("Reference");
                    let ident = node.call_method1("get", (&id,))?;
                    let note = annotations
                        .get_item((key, &ident))?
                        .map(|v| v.extract::<String>())
                        .transpose()?
                        .unwrap_or_default();
                    write!(text, " [{key} {ident} · {note}]").unwrap();
                }
                "commentRangeStart" => {
                    write!(text, "[comment {}]", node.call_method1("get", (&id,))?).unwrap()
                }
                "bookmarkStart" => marks.push(node.call_method1("get", (&name,))?),
                "instrText" => {
                    if let Some(m) = REF.captures(&node_text(&node)?) {
                        write!(text, "[REF {}]", &m[1]).unwrap();
                    }
                }
                _ => {}
            }
        }
        if detailed {
            let tag = p.call_method1("find", (&style,))?;
            if !tag.is_none() && STYLE.is_match(tag.call_method1("get", (&val, ""))?.extract()?) {
                section = text.chars().take(120).collect();
            }
            for key in marks {
                if key.is_truthy()? {
                    targets.set_item(key, text.chars().take(200).collect::<String>())?;
                }
            }
            if terms.len() < 100 && TERMS.is_match(&text) {
                terms.push(format!(
                    "{section} · {}",
                    text.chars().take(500).collect::<String>()
                ));
            }
        }
        paragraphs.push(text);
    }
    for (key, value) in targets {
        paragraphs.push(format!("REF {key} → {value}"));
    }
    if !terms.is_empty() {
        paragraphs.push("\nТермины".into());
        paragraphs.extend(terms);
    }
    Ok(paragraphs.join("\n"))
}

#[pyfunction]
pub fn join_fragments(tokens: &Bound<'_, PyList>) -> PyResult<()> {
    let py = tokens.py();
    let result = PyList::empty(py);
    let mut level = 0i64;
    let mut first: Option<Value<'_>> = None;
    let mut parts = PyList::empty(py);
    for token in tokens {
        let nesting = token.getattr("nesting")?.extract::<i64>()?;
        if nesting < 0 {
            level -= 1;
        }
        token.setattr("level", level)?;
        if nesting > 0 {
            level += 1;
        }
        if token.getattr("type")?.eq("text")? {
            if first.is_none() {
                result.append(&token)?;
                first = Some(token.clone());
            }
            parts.append(token.getattr("content")?)?;
        } else {
            if let Some(first) = first.take() {
                first.setattr(
                    "content",
                    pyo3::types::PyString::new(py, "").call_method1("join", (&parts,))?,
                )?;
                parts = PyList::empty(py);
            }
            result.append(token)?;
        }
    }
    if let Some(first) = first {
        first.setattr(
            "content",
            pyo3::types::PyString::new(py, "").call_method1("join", (&parts,))?,
        )?;
    }
    tokens
        .as_any()
        .set_item(PySlice::new(py, 0, isize::MAX, 1), result)
}

fn append(out: &mut String, item: &Value<'_>, field: &str) -> PyResult<()> {
    if let Some(value) = item.get_item(field)?.extract::<Option<&str>>()? {
        out.push_str(value);
    }
    Ok(())
}

#[pyfunction]
pub fn photo_heads(
    parts: &Value<'_>,
    maximum: usize,
) -> PyResult<(Option<String>, Option<String>)> {
    let mut source = String::new();
    let mut text = String::new();
    let mut separator = String::new();
    let mut ready = true;
    for part in parts.try_iter()? {
        let part = part?;
        source.push_str(&separator);
        append(&mut source, &part, "source")?;
        ready = ready && part.get_item("state")?.eq("done")?;
        if ready {
            text.push_str(&separator);
            append(&mut text, &part, "text")?;
        }
        separator = part.get_item("sep")?.extract()?;
    }
    let head =
        |s: String| (!s.is_empty() && maximum > 0).then(|| s.chars().take(maximum).collect());
    Ok((head(source), head(text)))
}

#[pyfunction]
pub fn joined_translation(parts: &Value<'_>) -> PyResult<String> {
    let mut text = String::new();
    let mut end = 0;
    for part in parts.try_iter()? {
        let part = part?;
        if !part.get_item("state")?.eq("done")? {
            break;
        }
        append(&mut text, &part, "text")?;
        end = text.len();
        append(&mut text, &part, "sep")?;
    }
    text.truncate(end);
    Ok(text)
}
