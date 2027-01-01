//! WordprocessingML ответа, ограничения печати и учёт архивов чата.
use crate::dialog_exports::dialog_word_setup;
use crate::reply_word::reply_word;
use crate::selection::escape;
use crate::text::trim;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};
use std::fmt::Write;

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
const REL: &str = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
const WORD: &str = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";

fn text(out: &mut String, s: &str) -> PyResult<()> {
    if s.is_empty() {
        return Ok(());
    }
    if s.chars()
        .any(|c| c < ' ' || matches!(c, '\u{fffe}' | '\u{ffff}'))
    {
        return Err(PyValueError::new_err("xml"));
    }
    out.push_str(if trim(s) == s {
        "<w:t>"
    } else {
        r#"<w:t xml:space="preserve">"#
    });
    escape(out, s, false);
    out.push_str("</w:t>");
    Ok(())
}

#[derive(Default)]
struct Font {
    bold: bool,
    italic: bool,
    strike: bool,
    code: bool,
    link: bool,
}

fn run(out: &mut String, value: &str, font: Font) -> PyResult<()> {
    out.push_str("<w:r>");
    if font.bold || font.italic || font.strike || font.code || font.link {
        out.push_str("<w:rPr>");
        if font.code {
            out.push_str(r#"<w:rFonts w:ascii="Courier New" w:hAnsi="Courier New"/>"#);
        }
        if font.bold {
            out.push_str("<w:b/>");
        }
        if font.italic {
            out.push_str("<w:i/>");
        }
        if font.strike {
            out.push_str("<w:strike/>");
        }
        if font.link {
            out.push_str(r#"<w:u w:val="single"/>"#);
        }
        out.push_str("</w:rPr>");
    }
    let mut start = 0;
    for (index, c) in value.match_indices(['\r', '\n', '\t']) {
        text(out, &value[start..index])?;
        out.push_str(if c == "\t" { "<w:tab/>" } else { "<w:br/>" });
        start = index + 1;
    }
    text(out, &value[start..])?;
    out.push_str("</w:r>");
    Ok(())
}

struct Writer<'py> {
    xml: String,
    split: Value<'py>,
    relate: Value<'py>,
    width: usize,
}

impl Writer<'_> {
    fn relationship(&self, url: &Value<'_>) -> PyResult<Option<String>> {
        if !url.is_truthy()? {
            return Ok(None);
        }
        let target = match self.split.call1((url,)) {
            Ok(v) => v,
            Err(e) if e.is_instance_of::<PyValueError>(url.py()) => return Ok(None),
            Err(e) => return Err(e),
        };
        let scheme = target.getattr("scheme")?;
        if (!scheme.eq("http")? && !scheme.eq("https")?)
            || !target.getattr("netloc")?.is_truthy()?
            || !target.getattr("username")?.is_none()
        {
            return Ok(None);
        }
        let kwargs = obj!(url.py(),"is_external"=>true);
        self.relate
            .call((url, format!("{REL}/hyperlink")), Some(&kwargs))?
            .extract()
            .map(Some)
    }

    fn inline(&mut self, runs: &Value<'_>, link: bool) -> PyResult<()> {
        for item in runs.try_iter()? {
            let item = item?;
            let kind = item.get_item(0)?;
            let value = item.get_item(1)?;
            let formats = item.get_item(2)?;
            if kind.eq("link")? {
                if let Some(id) = self.relationship(&value)? {
                    self.xml.push_str(r#"<w:hyperlink r:id=""#);
                    escape(&mut self.xml, &id, false);
                    self.xml.push_str("\">");
                    self.inline(&formats, true)?;
                    self.xml.push_str("</w:hyperlink>");
                } else {
                    self.inline(&formats, false)?;
                }
            } else {
                run(
                    &mut self.xml,
                    value.extract()?,
                    Font {
                        bold: formats.contains("bold")?,
                        italic: formats.contains("italic")?,
                        strike: formats.contains("strike")?,
                        code: kind.eq("code")?,
                        link,
                    },
                )?;
            }
        }
        Ok(())
    }

    fn table(&mut self, rows: &List<'_>) -> PyResult<()> {
        let n = rows.get_item(0)?.len()?;
        // python-docx делит ширину в EMU на число столбцов, затем переводит в твипы.
        let width = self
            .width
            .checked_div(n)
            .ok_or_else(|| PyValueError::new_err("table width"))?;
        let col = (width as f64 / 635.).round_ties_even() as usize;
        self.xml.push_str(concat!(
            r#"<w:tbl><w:tblPr><w:tblStyle w:val="TableGrid"/><w:tblW w:type="auto" w:w="0"/>"#,
            r#"<w:tblLook w:firstColumn="1" w:firstRow="1" w:lastColumn="0" w:lastRow="0" w:noHBand="0" w:noVBand="1" w:val="04A0"/>"#,
            "</w:tblPr><w:tblGrid>"));
        for _ in 0..n {
            write!(self.xml, r#"<w:gridCol w:w="{col}"/>"#).unwrap();
        }
        self.xml.push_str("</w:tblGrid>");
        for (i, row) in rows.iter().enumerate() {
            self.xml.push_str("<w:tr>");
            if i == 0 {
                self.xml.push_str("<w:trPr><w:tblHeader/></w:trPr>");
            }
            let row = row.cast::<PyList>()?;
            for j in 0..n {
                write!(
                    self.xml,
                    r#"<w:tc><w:tcPr><w:tcW w:type="dxa" w:w="{col}"/></w:tcPr><w:p>"#
                )
                .unwrap();
                if j < row.len() {
                    self.inline(&row.get_item(j)?, false)?;
                }
                self.xml.push_str("</w:p></w:tc>");
            }
            self.xml.push_str("</w:tr>");
        }
        self.xml.push_str("</w:tbl>");
        Ok(())
    }

    fn block(&mut self, block: &Value<'_>) -> PyResult<()> {
        let kind = block.get_item(0)?;
        let kind = kind.extract::<&str>()?;
        let level = block.get_item(1)?.extract::<usize>()?;
        let prefix = block.get_item(2)?;
        let prefix = prefix.extract::<&str>()?;
        let content = block.get_item(3)?;
        if kind == "table" {
            return self.table(content.cast()?);
        }
        self.xml.push_str("<w:p>");
        if kind == "heading" {
            write!(
                self.xml,
                r#"<w:pPr><w:pStyle w:val="Heading{level}"/></w:pPr>"#
            )
            .unwrap();
        } else if level != 0 || kind == "quote" {
            self.xml.push_str("<w:pPr>");
            if kind == "quote" {
                self.xml.push_str(r#"<w:pStyle w:val="Quote"/>"#);
            }
            if level != 0 {
                let left = (level * 36000 + 317) / 635;
                write!(self.xml, r#"<w:ind w:left="{left}"/>"#).unwrap();
            }
            self.xml.push_str("</w:pPr>");
        }
        if kind == "code" || !prefix.is_empty() {
            run(
                &mut self.xml,
                prefix,
                Font {
                    code: kind == "code",
                    ..Font::default()
                },
            )?;
        }
        if !content.is_none() {
            self.inline(&content, false)?;
        }
        self.xml.push_str("</w:p>");
        Ok(())
    }
}

#[pyfunction]
pub(super) fn reply_document_word<'py>(
    markdown: &str,
    title: &Value<'py>,
    parser: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = title.py();
    let document = py.import("docx")?.call_method0("Document")?;
    let shared = py.import("docx.shared")?;
    dialog_word_setup(
        &document,
        title,
        &shared.getattr("Mm")?,
        &shared.getattr("Pt")?,
    )?;
    let tokens = parser.call_method1("parse", (markdown,))?;
    let tree = py
        .import("markdown_it.tree")?
        .call_method1("SyntaxTreeNode", (tokens,))?;
    reply_word_body(&document, tree.getattr("children")?.cast()?)?;
    let output = py.import("io")?.call_method0("BytesIO")?;
    document.call_method1("save", (&output,))?;
    output.call_method0("getvalue")
}

#[pyfunction]
fn reply_document_pdf<'py>(data: &Value<'py>, title: &str) -> PyResult<Value<'py>> {
    let py = data.py();
    let stream = py.import("io")?.getattr("BytesIO")?;
    let opts = obj!(py, "clone_from"=>stream.call1((data,))?);
    let writer = py
        .import("pypdf")?
        .call_method("PdfWriter", (), Some(&opts))?;
    writer.call_method1("add_metadata", (obj!(py, "/Title"=>title),))?;
    let output = stream.call0()?;
    writer.call_method1("write", (&output,))?;
    output.call_method0("getvalue")
}

#[pyfunction]
pub(super) fn reply_document_failure<'py>(
    error: &Value<'py>,
    http: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let py = error.py();
    let message = if error.is_instance(http)? {
        let detail = error.getattr("detail")?;
        if let Ok(data) = detail.cast::<PyDict>() {
            if let Some(message) = data.get_item("message")? {
                if message.is_truthy()? {
                    return Ok(obj!(py, "kind"=>"document", "error"=>message));
                }
            }
        }
        "Studio не удалось подготовить документ."
    } else if error.is_instance_of::<pyo3::exceptions::PyValueError>()
        || error.is_instance_of::<pyo3::exceptions::PyRecursionError>()
    {
        "Нужны имя, формат docx и/или pdf и непустой текст Markdown. В таблице не более 20 столбцов."
    } else {
        "Не удалось сохранить документ в хранилище Studio."
    };
    Ok(obj!(py, "kind"=>"document", "error"=>message))
}

#[pyfunction]
fn reply_word_body(document: &Value<'_>, nodes: &List<'_>) -> PyResult<()> {
    let py = nodes.py();
    let mut writer = Writer {
        xml: format!(r#"<w:body xmlns:w="{WORD}" xmlns:r="{REL}">"#),
        split: py.import("urllib.parse")?.getattr("urlsplit")?,
        relate: document.getattr("part")?.getattr("relate_to")?,
        width: document.getattr("_block_width")?.extract()?,
    };
    for block in reply_word(nodes)? {
        writer.block(&block)?;
    }
    writer.xml.push_str("</w:body>");
    let body = py
        .import("docx.oxml")?
        .call_method1("parse_xml", (PyBytes::new(py, writer.xml.as_bytes()),))?;
    let section = document
        .getattr("_element")?
        .getattr("body")?
        .getattr("sectPr")?;
    let children = py.get_type::<PyList>().call1((body,))?;
    for child in children.try_iter()? {
        section.call_method1("addprevious", (child?,))?;
    }
    Ok(())
}

#[pyfunction]
pub(super) fn reply_remaining_formats<'py>(
    missing: &Value<'py>,
    names: &Value<'py>,
) -> PyResult<Value<'py>> {
    let result = missing.call_method0("copy")?;
    for row in names.try_iter()? {
        let name = row?.get_item(0)?;
        let raw = name.extract::<&str>()?;
        let suffix = raw.rsplit_once('.').map_or(raw, |(_, ext)| ext);
        result.call_method1("discard", (suffix.to_lowercase(),))?;
    }
    Ok(result)
}

#[pyfunction]
fn chat_print_tag(
    tag: &str,
    attrs: &List<'_>,
    tags: &Value<'_>,
    allowed: &Value<'_>,
    styles: &Value<'_>,
) -> PyResult<()> {
    if tag != "style" && !tags.contains(tag)? {
        return Err(PyValueError::new_err("pdf"));
    }
    for attr in attrs {
        let key = attr.get_item(0)?;
        if !allowed.contains(&key)? || key.eq("style")? && !styles.contains(attr.get_item(1)?)? {
            return Err(PyValueError::new_err("pdf"));
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn chat_print_html(rendered: &str) -> String {
    rendered.replace(
        "<pre>",
        r#"<pre style="white-space:pre-wrap;overflow-wrap:anywhere">"#,
    )
}

#[pyfunction]
pub(super) fn chat_pdf_env<'py>(
    environ: &Value<'py>,
    root: &Value<'py>,
    timeout: &Value<'py>,
    browser: &Value<'py>,
) -> PyResult<Dict<'py>> {
    let env = PyDict::new(root.py());
    for name in [
        "PATH",
        "LANG",
        "SYSTEMROOT",
        "LOCALAPPDATA",
        "MD2PDF_BROWSER",
    ] {
        if environ.contains(name)? {
            env.set_item(name, environ.get_item(name)?)?;
        }
    }
    env.set_item("MD2PDF_TIMEOUT", timeout.str()?)?;
    let here = root.str()?;
    for key in ["TMPDIR", "TMP", "TEMP", "HOME"] {
        env.set_item(key, &here)?;
    }
    env.set_item(
        "XDG_CONFIG_HOME",
        root.call_method1("joinpath", ("config",))?.str()?,
    )?;
    env.set_item(
        "XDG_CACHE_HOME",
        root.call_method1("joinpath", ("cache",))?.str()?,
    )?;
    if !browser.is_none() {
        env.set_item("MD2PDF_BROWSER", browser.str()?)?;
    }
    Ok(env)
}

#[pyfunction]
pub(crate) fn chat_archive_size<'py>(text: &Value<'py>, local: &List<'py>) -> PyResult<Value<'py>> {
    let mut size = text.len()?.into_pyobject(text.py())?.into_any();
    for file in local {
        let value = file.get_item(2)?;
        if value.is_truthy()? {
            size = size.add(value)?;
        }
    }
    Ok(size)
}

#[pyfunction]
pub(super) fn chat_archive_crc(py: Python<'_>, data: &[u8], prior: u32) -> u32 {
    py.detach(|| {
        let mut crc = crc32fast::Hasher::new_with_initial(prior);
        crc.update(data);
        crc.finalize()
    })
}

#[pyfunction]
pub(super) fn chat_archive_create(
    archives: &Dict<'_>,
    token: &Value<'_>,
    uid: &Value<'_>,
    chat_id: &Value<'_>,
    lang: &Value<'_>,
    now: f64,
    limits: (f64, usize),
) -> PyResult<()> {
    let (ttl, keep) = limits;
    for pair in archives.items() {
        if now - pair.get_item(1)?.get_item(3)?.extract::<f64>()? > ttl {
            archives.del_item(pair.get_item(0)?)?;
        }
    }
    archives.set_item(token, (uid, chat_id, lang, now))?;
    let mut own = vec![];
    for (key, value) in archives {
        if value.get_item(0)?.eq(uid)? {
            own.push(key);
        }
    }
    if keep > 0 {
        for old in own.iter().take(own.len().saturating_sub(keep)) {
            archives.del_item(old)?;
        }
    }
    Ok(())
}

#[pyfunction]
pub(super) fn chat_archive_lookup<'py>(
    archives: &Dict<'py>,
    token: &Value<'py>,
    uid: &Value<'py>,
    now: f64,
    ttl: f64,
) -> PyResult<Option<Value<'py>>> {
    if let Some(held) = archives.get_item(token)? {
        if held.get_item(0)?.eq(uid)? && now - held.get_item(3)?.extract::<f64>()? <= ttl {
            return Ok(Some(held));
        }
    }
    Ok(None)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(reply_document_word, m)?)?;
    m.add_function(wrap_pyfunction!(reply_document_pdf, m)?)?;
    m.add_function(wrap_pyfunction!(reply_document_failure, m)?)?;
    m.add_function(wrap_pyfunction!(reply_word_body, m)?)?;
    m.add_function(wrap_pyfunction!(reply_remaining_formats, m)?)?;
    m.add_function(wrap_pyfunction!(chat_print_tag, m)?)?;
    m.add_function(wrap_pyfunction!(chat_print_html, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pdf_env, m)?)?;
    m.add_function(wrap_pyfunction!(chat_archive_size, m)?)?;
    m.add_function(wrap_pyfunction!(chat_archive_crc, m)?)?;
    m.add_function(wrap_pyfunction!(chat_archive_create, m)?)?;
    m.add_function(wrap_pyfunction!(chat_archive_lookup, m)?)?;
    Ok(())
}
