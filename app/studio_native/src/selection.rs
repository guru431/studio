//! Разрешённое подмножество HTML после разбора HTMLParser.
use crate::text::{space, trim, word};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use regex::Regex;
use std::fmt::Write;
use std::sync::LazyLock;

pub(super) fn escape(out: &mut String, text: &str, lines: bool) {
    for c in text.chars() {
        out.push_str(match c {
            '&' => "&amp;",
            '<' => "&lt;",
            '>' => "&gt;",
            '"' => "&quot;",
            '\'' => "&#x27;",
            '\n' if lines => "&#10;",
            _ => {
                out.push(c);
                continue;
            }
        });
    }
}
fn class(name: &str) -> bool {
    matches!(
        name,
        "hljs" | "class_" | "function_" | "language_" | "chat-export-plain"
    ) || name
        .strip_prefix("hljs-")
        .is_some_and(|s| !s.is_empty() && s.chars().all(|c| word(c) || c == '-'))
        || name.strip_prefix("language-").is_some_and(|s| {
            !s.is_empty() && s.chars().all(|c| word(c) || matches!(c, '+' | '#' | '-'))
        })
}

fn attribute(tag: &str, k: &str, v: String) -> Option<String> {
    static NUM: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^-?\d{1,6}$").unwrap());
    static HREF: LazyLock<Regex> =
        LazyLock::new(|| Regex::new("(?i)^(?:https?://|mailto:)").unwrap());
    match k {
        "title" | "alt" => Some(v),
        "href" if tag == "a" && HREF.is_match(&v) => Some(v),
        "class" => Some(
            v.split(space)
                .filter(|c| class(c))
                .collect::<Vec<_>>()
                .join(" "),
        ),
        "align"
            if matches!(tag, "th" | "td" | "p" | "div")
                && matches!(v.as_str(), "left" | "center" | "right") =>
        {
            Some(v)
        }
        _ if matches!(
            (tag, k),
            ("ol", "start") | ("li", "value") | ("th" | "td", "colspan" | "rowspan")
        ) && NUM.is_match(&v) =>
        {
            Some(v)
        }
        _ => None,
    }
}

const TAGS: &[&str] = &[
    "div",
    "span",
    "p",
    "br",
    "hr",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "strong",
    "b",
    "em",
    "i",
    "del",
    "s",
    "u",
    "code",
    "pre",
    "blockquote",
    "ul",
    "ol",
    "li",
    "table",
    "thead",
    "tbody",
    "tfoot",
    "tr",
    "th",
    "td",
    "a",
    "sub",
    "sup",
];

#[pyclass]
#[derive(Default)]
pub struct Selection {
    nodes: usize,
    text: bool,
    stack: Vec<String>,
    blocked: Vec<String>,
    output: String,
}
#[pymethods]
impl Selection {
    #[staticmethod]
    fn tags() -> std::collections::HashSet<&'static str> {
        TAGS.iter().copied().collect()
    }

    #[new]
    fn new() -> Self {
        Self::default()
    }

    fn start(&mut self, tag: &str, attrs: Vec<(String, Option<String>)>) -> PyResult<()> {
        self.nodes += 1;
        if self.nodes > 20000 || self.stack.len() + self.blocked.len() > 128 {
            return Err(PyValueError::new_err("large"));
        }
        if matches!(
            tag,
            "script"
                | "style"
                | "iframe"
                | "object"
                | "svg"
                | "math"
                | "template"
                | "button"
                | "form"
        ) {
            self.blocked.push(tag.into());
        }
        if !self.blocked.is_empty() || !TAGS.contains(&tag) {
            return Ok(());
        }
        let mut safe: Vec<(String, String)> = vec![];
        for (k, v) in attrs {
            let Some(v) = v.and_then(|v| attribute(tag, &k, v)) else {
                continue;
            };
            if let Some((_, old)) = safe.iter_mut().find(|(key, _)| *key == k) {
                *old = v;
            } else {
                safe.push((k, v));
            }
        }
        let out = &mut self.output;
        let _ = write!(out, "<{tag}");
        for (k, v) in safe {
            let _ = write!(out, " {k}=\"");
            escape(out, &v, false);
            out.push('"');
        }
        out.push('>');
        if !matches!(tag, "br" | "hr") {
            self.stack.push(tag.into());
        }
        Ok(())
    }
    fn end(&mut self, tag: &str) {
        if !self.blocked.is_empty() {
            if let Some(i) = self.blocked.iter().rposition(|t| t == tag) {
                self.blocked.truncate(i);
            }
        } else if let Some(i) = self.stack.iter().rposition(|t| t == tag) {
            for current in self.stack.drain(i..).rev() {
                let _ = write!(self.output, "</{current}>");
            }
        }
    }
    fn data(&mut self, text: &str) {
        if self.blocked.is_empty() {
            self.text |= !trim(text).is_empty();
            escape(
                &mut self.output,
                &text.replace("\r\n", "\n").replace('\r', "\n"),
                true,
            );
        }
    }
    fn finish(&self) -> PyResult<String> {
        if !self.text {
            return Err(PyValueError::new_err("empty"));
        }
        let mut out = self.output.clone();
        for tag in self.stack.iter().rev() {
            let _ = write!(out, "</{tag}>");
        }
        Ok(out)
    }
}

// Сохраняем переносы внутри pre, а в остальном HTML убираем пустые строки.
// Иначе повторный проход CommonMark закончит блок до конца документа.
fn outside(out: &mut String, mut s: &str) {
    while let Some((head, rest)) = s.split_once('\n') {
        out.push_str(head);
        out.push('\n');
        let spaces = &rest[..rest.len() - rest.trim_start_matches(space).len()];
        s = match spaces.rfind('\n') {
            Some(last) => &rest[last + 1..],
            None => rest,
        };
    }
    out.push_str(s);
}

#[pyfunction]
pub fn html_block(body: &str) -> String {
    let mut normalized = String::with_capacity(body.len());
    let mut start = 0;
    for i in memchr::memchr2_iter(b'\r', 0, body.as_bytes()) {
        normalized.push_str(&body[start..i]);
        if body.as_bytes()[i] == 0 {
            normalized.push('�');
        } else if body.as_bytes().get(i + 1) != Some(&b'\n') {
            normalized.push('\n');
        }
        start = i + 1;
    }
    normalized.push_str(&body[start..]);
    let mut out = String::with_capacity(normalized.len() + 16);
    out.push_str("<div>\n");
    let mut rest = normalized.as_str();
    while let Some((i, _)) = rest
        .match_indices("<pre")
        .find(|(i, _)| !rest[i + 4..].chars().next().is_some_and(word))
    {
        let Some(end) = rest[i..].find("</pre>") else {
            break;
        };
        let end = i + end + 6;
        outside(&mut out, &rest[..i]);
        let mut lines = rest[i..end].split('\n');
        out.push_str(lines.next().unwrap_or_default());
        for line in lines {
            out.push_str("&#10;");
            out.push_str(line);
        }
        rest = &rest[end..];
    }
    outside(&mut out, rest);
    out.push_str("</div>\n");
    out
}
