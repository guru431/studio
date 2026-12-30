//! Встроенная справка и заголовки руководств MCP.
use crate::text::{lines, space, trim};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use regex::{Captures, Regex};
use std::sync::LazyLock;

fn links(text: &str) -> String {
    static LOCAL: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"!?\[([^\[\]\n]*)\]\(([^()\s\x1c-\x1f]*)\)").unwrap());
    LOCAL
        .replace_all(text, |m: &Captures| {
            let url = &m[2];
            if url.starts_with("http://")
                || url.starts_with("https://")
                || url.starts_with("mailto:")
            {
                m[0].to_owned()
            } else {
                m[1].to_owned()
            }
        })
        .into_owned()
}

#[pyfunction]
pub fn guide_text(py: Python<'_>, text: &str, skip_intro: bool) -> String {
    py.detach(|| {
        let text = if skip_intro && !text.starts_with("## ") {
            text.find("\n## ").map_or("", |i| &text[i + 1..])
        } else {
            text
        };
        links(text)
    })
}

/// Заголовки `## ` по порядку, кроме строк внутри блоков кода.
#[pyfunction]
pub fn guide_headings(py: Python<'_>, text: &str) -> Vec<String> {
    py.detach(|| {
        let mut fenced = false;
        let mut found = vec![];
        for line in lines(text) {
            let start = line.trim_start_matches(space);
            if start.starts_with("\x60\x60\x60") || start.starts_with("~~~") {
                fenced = !fenced;
            } else if !fenced {
                if let Some(title) = line.strip_prefix("## ") {
                    found.push(trim(title).to_owned());
                }
            }
        }
        found
    })
}

#[pyfunction]
pub fn guide_topics<'py>(py: Python<'py>, text: &str) -> PyResult<Bound<'py, PyList>> {
    static TOPIC: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^## ([a-z][a-z-]*) (.+)$").unwrap());
    let topics = PyList::empty(py);
    let mut group = "";
    let mut body = vec![];
    for line in lines(text).chain(["# "]) {
        let header = line.strip_prefix("# ");
        let topic = TOPIC.captures(line);
        if header.is_some() || topic.is_some() {
            if !body.is_empty() && !topics.is_empty() {
                topics
                    .get_item(topics.len() - 1)?
                    .set_item("markdown", links(trim(&body.join("\n"))))?;
            }
            body.clear();
        }
        if let Some(title) = header {
            group = title;
        } else if let Some(cap) = topic {
            topics.append(obj!(py,"id"=>&cap[1],"title"=>&cap[2],"group"=>group,"markdown"=>""))?;
        } else {
            body.push(line);
        }
    }
    Ok(topics)
}
