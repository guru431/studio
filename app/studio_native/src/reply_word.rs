//! План оформления сообщения Markdown в Word по дереву markdown-it.
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyList, PyTuple};
type Node<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;

fn children<'py>(node: &Node<'py>) -> PyResult<List<'py>> {
    Ok(node.getattr("children")?.cast_into::<PyList>()?)
}

fn runs<'py>(
    nodes: &List<'py>,
    formats: &mut Vec<&'static str>,
    out: &List<'py>,
    depth: usize,
) -> PyResult<()> {
    if depth > 64 {
        return Err(PyValueError::new_err("nesting"));
    }
    for node in nodes {
        let kind = node.getattr("type")?;
        let kind = kind.extract::<&str>()?;
        match kind {
            "strong" | "em" | "s" => {
                formats.push(match kind {
                    "strong" => "bold",
                    "em" => "italic",
                    _ => "strike",
                });
                runs(&children(&node)?, formats, out, depth + 1)?;
                formats.pop();
            }
            "link" => {
                let sub = PyList::empty(node.py());
                runs(&children(&node)?, formats, &sub, depth + 1)?;
                out.append(("link", node.call_method1("attrGet", ("href",))?, sub))?;
            }
            _ => {
                let text = match kind {
                    "hardbreak" => "\n".into(),
                    "softbreak" => " ".into(),
                    _ => node.getattr("content")?.extract::<String>()?,
                };
                out.append((
                    if kind == "code_inline" {
                        "code"
                    } else {
                        "text"
                    },
                    text,
                    PyTuple::new(node.py(), formats.iter().copied())?,
                ))?;
            }
        }
    }
    Ok(())
}

fn inline<'py>(node: &Node<'py>, bold: bool) -> PyResult<List<'py>> {
    let out = PyList::empty(node.py());
    let mut formats = if bold { vec!["bold"] } else { vec![] };
    runs(
        &children(&children(node)?.get_item(0)?)?,
        &mut formats,
        &out,
        0,
    )?;
    Ok(out)
}

fn table<'py>(node: &Node<'py>) -> PyResult<List<'py>> {
    let py = node.py();
    let rows = PyList::empty(py);
    let mut width = None;
    for group in children(node)? {
        for row in children(&group)? {
            let cells = children(&row)?;
            let columns = *width.get_or_insert(cells.len());
            if columns > 20 {
                return Err(PyValueError::new_err("table width"));
            }
            let out = PyList::empty(py);
            for cell in cells.iter().take(columns) {
                out.append(inline(&cell, rows.is_empty())?)?;
            }
            rows.append(out)?;
        }
    }
    Ok(rows)
}

fn blocks<'py>(
    nodes: &List<'py>,
    start: usize,
    indent: usize,
    quote: bool,
    out: &List<'py>,
) -> PyResult<()> {
    if indent > 256 {
        return Err(PyValueError::new_err("nesting"));
    }
    let py = nodes.py();
    for node in nodes.iter().skip(start) {
        let kind = node.getattr("type")?;
        let kind = kind.extract::<&str>()?;
        match kind {
            "heading" => {
                let tag = node.getattr("tag")?;
                let level = tag
                    .extract::<&str>()?
                    .strip_prefix('h')
                    .and_then(|n| n.parse::<u8>().ok())
                    .ok_or_else(|| PyValueError::new_err("heading"))?;
                out.append(("heading", level, "", inline(&node, false)?))?;
            }
            "paragraph" => out.append((
                if quote { "quote" } else { "paragraph" },
                indent,
                "",
                inline(&node, false)?,
            ))?,
            "ordered_list" | "bullet_list" => {
                let first = node.call_method1("attrGet", ("start",))?;
                let first = if first.is_truthy()? {
                    first.extract::<i64>()?
                } else {
                    1
                };
                for (offset, item) in children(&node)?.iter().enumerate() {
                    let nested = children(&item)?;
                    if nested.is_empty() {
                        continue;
                    }
                    let head = nested.get_item(0)?;
                    let label = head.getattr("type")?.eq("paragraph")?;
                    if label {
                        let prefix = if kind == "ordered_list" {
                            format!("{}. ", first + offset as i64)
                        } else {
                            "• ".to_string()
                        };
                        out.append(("paragraph", indent + 4, prefix, inline(&head, false)?))?;
                    }
                    blocks(&nested, usize::from(label), indent + 8, quote, out)?;
                }
            }
            "blockquote" => blocks(&children(&node)?, 0, indent + 4, true, out)?,
            "table" => out.append(("table", 0, "", table(&node)?))?,
            "code_block" | "fence" => {
                let content = node.getattr("content")?;
                out.append((
                    "code",
                    0,
                    content.extract::<&str>()?.trim_end_matches('\n'),
                    py.None(),
                ))?;
            }
            "hr" => out.append(("hr", 0, "", py.None()))?,
            _ => (),
        }
    }
    Ok(())
}

#[pyfunction]
pub fn reply_word<'py>(nodes: &List<'py>) -> PyResult<List<'py>> {
    let out = PyList::empty(nodes.py());
    blocks(nodes, 0, 0, false, &out)?;
    Ok(out)
}
