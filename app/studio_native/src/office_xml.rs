//! Работа с деревьями Office, которые сервер разобрал без внешних сущностей.
use crate::editions::{book_header, epub_pages, slide_notes, slide_order, slide_paths};
use crate::reading::node_text;
use crate::text::trim;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PySet};
use regex::Regex;
use std::sync::LazyLock;

type Value<'py> = Bound<'py, PyAny>;

fn joined(nodes: &Value<'_>, sep: &str) -> PyResult<String> {
    let mut text = String::new();
    for (i, node) in nodes.try_iter()?.enumerate() {
        if i > 0 {
            text.push_str(sep);
        }
        text.push_str(&node_text(&node?)?);
    }
    Ok(text)
}

#[pyfunction]
pub fn word_xml(root: &Value<'_>, w: &str) -> PyResult<String> {
    let mut out = String::new();
    let tag = format!("{w}t");
    for (i, para) in root
        .call_method1("iter", (format!("{w}p"),))?
        .try_iter()?
        .enumerate()
    {
        if i > 0 {
            out.push('\n');
        }
        out.push_str(&joined(&para?.call_method1("iter", (&tag,))?, "")?);
    }
    Ok(out)
}

#[pyfunction]
pub fn word_notes<'py>(
    names: &Value<'py>,
    read_tree: &Value<'py>,
    w: &str,
) -> PyResult<Bound<'py, PyDict>> {
    word_annotations(names, |path| read_tree.call1((path,)), w)
}

pub(crate) fn word_annotations<'py>(
    names: &Value<'py>,
    read_tree: impl Fn(&str) -> PyResult<Value<'py>>,
    w: &str,
) -> PyResult<Bound<'py, PyDict>> {
    let notes = PyDict::new(names.py());
    let id = format!("{w}id");
    let text = format!("{w}t");
    for tag in ["footnote", "endnote", "comment"] {
        let path = format!("word/{tag}s.xml");
        if !names.contains(&path)? {
            continue;
        }
        for part in read_tree(&path)?.try_iter()? {
            let part = part?;
            let key = part.call_method1("get", (&id,))?;
            let nodes = part.call_method1("iter", (&text,))?;
            notes.set_item((tag, key), joined(&nodes, " ")?)?;
        }
    }
    Ok(notes)
}

#[pyfunction]
pub fn office_edit(
    tree: &Value<'_>,
    suffix: &str,
    path: &str,
    rich: bool,
    edit: &Value<'_>,
    w: &str,
    sub_element: &Value<'_>,
) -> PyResult<()> {
    let word = suffix == ".docx";
    let slides = suffix == ".pptx";
    let tag = if word {
        format!("{w}p")
    } else if slides {
        "{http://schemas.openxmlformats.org/drawingml/2006/main}p".to_owned()
    } else if path.ends_with("sharedStrings.xml") {
        "{*}si".to_owned()
    } else {
        "{*}is".to_owned()
    };
    let run = if word {
        format!("{w}t")
    } else {
        "{*}t".to_owned()
    };
    let deleted = format!("{w}delText");
    for p in tree.call_method1("iter", (tag,))?.try_iter()? {
        let p = p?;
        let nodes = if rich && word {
            p.call_method1("iter", (&run, &deleted))?
        } else {
            p.call_method1("iter", (&run,))?
        };
        let nodes = nodes.try_iter()?.collect::<PyResult<Vec<_>>>()?;
        if rich && (word || slides) {
            for node in nodes {
                let text = node_text(&node)?;
                if !trim(&text).is_empty() {
                    edit.call1((vec![node], text))?;
                }
            }
        } else {
            let mut text = String::new();
            for node in &nodes {
                text.push_str(&node_text(node)?);
            }
            if !trim(&text).is_empty() {
                edit.call1((nodes, text))?;
            }
        }
    }
    if rich && word {
        let layout_tag = format!("{w}tblLayout");
        for table in tree
            .call_method1("iter", (format!("{w}tbl"),))?
            .try_iter()?
        {
            let props = table?.call_method1("find", (format!("{w}tblPr"),))?;
            if !props.is_none() {
                let mut layout = props.call_method1("find", (&layout_tag,))?;
                if layout.is_none() {
                    layout = sub_element.call1((props, &layout_tag))?;
                }
                layout.call_method1("set", (format!("{w}type"), "autofit"))?;
            }
        }
    }
    Ok(())
}

#[pyfunction]
pub fn slide_sections(
    names: Vec<String>,
    read_tree: &Value<'_>,
    detailed: bool,
) -> PyResult<Vec<String>> {
    slide_parts(
        read_tree.py(),
        names,
        |path| read_tree.call1((path,)),
        detailed,
    )
}

pub(crate) fn slide_parts<'py>(
    py: Python<'py>,
    names: Vec<String>,
    read_tree: impl Fn(&str) -> PyResult<Value<'py>>,
    detailed: bool,
) -> PyResult<Vec<String>> {
    let parts = |path: &str| -> PyResult<String> {
        let nodes = read_tree(path)?.call_method1("findall", (".//{*}t",))?;
        joined(&nodes, "\n")
    };
    let mut pages = slide_paths(py, names.clone())?;
    if !detailed {
        return pages.iter().map(|path| parts(path)).collect();
    }
    let names = PySet::new(py, names)?;
    let rels = "ppt/_rels/presentation.xml.rels";
    if names.contains(rels)? {
        let mut links = Vec::new();
        for r in read_tree(rels)?.try_iter()? {
            let r = r?;
            links.push((
                r.call_method1("get", ("Id",))?.extract()?,
                r.call_method1("get", ("Target",))?.extract()?,
            ));
        }
        let mut ids = Vec::new();
        let id = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id";
        let document = read_tree("ppt/presentation.xml")?;
        for slide in document
            .call_method1("findall", (".//{*}sldId",))?
            .try_iter()?
        {
            ids.push(slide?.call_method1("get", (id,))?.extract()?);
        }
        pages = slide_order(py, pages, links, ids)?;
    }
    let mut sections = Vec::new();
    for (i, path) in pages.into_iter().enumerate() {
        sections.push(format!("Слайд {}\n{}", i + 1, parts(&path)?));
        let leaf = path.rsplit('/').next().unwrap_or_default();
        let rels = format!("ppt/slides/_rels/{leaf}.rels");
        if names.contains(&rels)? {
            let mut links = Vec::new();
            for link in read_tree(&rels)?.try_iter()? {
                let link = link?;
                links.push((
                    link.call_method1("get", ("Type", ""))?.extract()?,
                    link.call_method1("get", ("Target",))?.extract()?,
                ));
            }
            for note in slide_notes(py, names.as_any(), links)? {
                sections.push(format!("Заметки · {}", parts(&note)?));
            }
        }
    }
    Ok(sections)
}

#[pyfunction]
pub fn book_metadata(root: &Value<'_>, fb2: bool) -> PyResult<String> {
    let (title, authors) = if fb2 {
        (".//{*}book-title", ".//{*}title-info/{*}author")
    } else {
        (".//{*}metadata/{*}title", ".//{*}metadata/{*}creator")
    };
    let title = root.call_method1("findtext", (title,))?.extract()?;
    let mut people = Vec::new();
    for author in root.call_method1("findall", (authors,))?.try_iter()? {
        let author = author?;
        if fb2 {
            let mut words = Vec::new();
            for word in author.call_method0("itertext")?.try_iter()? {
                let word = word?;
                let word = trim(word.extract()?);
                if !word.is_empty() {
                    words.push(word.to_owned());
                }
            }
            people.push(Some(words.join(" ")));
        } else {
            people.push(author.getattr("text")?.extract()?);
        }
    }
    Ok(book_header(title, people))
}

#[pyfunction]
pub fn epub_sections(root: &str, book: &Value<'_>) -> PyResult<Vec<String>> {
    let items = PyDict::new(book.py());
    for item in book.call_method1("findall", (".//{*}item",))?.try_iter()? {
        let item = item?;
        items.set_item(
            item.call_method1("get", ("id",))?,
            item.call_method1("get", ("href",))?,
        )?;
    }
    let mut ids = Vec::new();
    for item in book
        .call_method1("findall", (".//{*}itemref",))?
        .try_iter()?
    {
        ids.push(item?.call_method1("get", ("idref",))?.extract()?);
    }
    epub_pages(root, items.as_any(), ids)
}

#[pyfunction]
pub fn fb2_text(book: &Value<'_>) -> PyResult<String> {
    let mut text = String::new();
    for (i, p) in book
        .call_method1("findall", (".//{*}p",))?
        .try_iter()?
        .enumerate()
    {
        if i > 0 {
            text.push('\n');
        }
        for part in p?.call_method0("itertext")?.try_iter()? {
            text.push_str(part?.extract()?);
        }
    }
    Ok(text)
}

#[pyfunction]
pub fn csv_sample(rows: &Value<'_>, limit: usize) -> PyResult<String> {
    static BREAK: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"[\r\n\t]+").unwrap());
    let mut text = String::new();
    for (i, row) in rows.try_iter()?.take(limit).enumerate() {
        if i > 0 {
            text.push('\n');
        }
        for (j, cell) in row?.try_iter()?.enumerate() {
            if j > 0 {
                text.push('\t');
            }
            text.push_str(&BREAK.replace_all(cell?.extract()?, " "));
        }
    }
    Ok(text)
}
