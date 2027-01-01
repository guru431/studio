//! Печать только разрешённой разметки. Обработчик изображений выдаёт
//! подпись как текст и не обращается по адресу из сообщения модели.
use super::{Dict, exports::labels};
use crate::conversation_services::printing::{chat_clean_exports, chat_pdf_finished};
use crate::dialog_event_rules::dialog_selection_document;
use crate::dialog_export_io::dialog_pdf_cleanup;
use crate::dialog_output::{export_stem, print_file, print_plain};
use crate::dialog_pdf::dialog_render_pdf;
use crate::export::{export_parts, render_markdown};
use crate::reply_export::chat_print_html;
use crate::request_state::scope;
use crate::selection::html_block;
use crate::sqlite::Obj;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict};

#[pyfunction]
fn markdown_join(state: &Obj<'_>) -> PyResult<()> {
    crate::reading::join_fragments(state.getattr("tokens")?.cast()?)
}

#[pyfunction]
#[pyo3(signature=(**options))]
fn markdown_parser<'py>(py: Python<'py>, options: Option<Dict<'py>>) -> PyResult<Obj<'py>> {
    let app = py.import("markdown_parser")?;
    let options = options.unwrap_or_else(|| PyDict::new(py));
    let instance = app.call_method1("MarkdownIt", ("commonmark", options))?;
    let ruler = instance.getattr("inline")?.getattr("ruler2")?;
    ruler.call_method1("at", ("fragments_join", app.getattr("_join_fragments")?))?;
    Ok(instance)
}

#[pyfunction]
fn chat_export_parts(snapshot: &Dict<'_>, lang: &str) -> PyResult<Vec<(&'static str, String)>> {
    let (english, word) = labels(snapshot.py())?;
    export_parts(snapshot, lang, &english, &word)
}

#[pyfunction]
#[pyo3(signature=(snapshot,lang="ru"))]
fn chat_export_markdown(snapshot: &Dict<'_>, lang: &str) -> PyResult<String> {
    let parts = chat_export_parts(snapshot, lang)?;
    Ok(snapshot.py().detach(|| render_markdown(parts)))
}

#[pyfunction]
fn internal_image<'py>(
    tokens: &Obj<'py>,
    idx: usize,
    _options: &Obj<'py>,
    _env: &Obj<'py>,
) -> PyResult<Obj<'py>> {
    let text = tokens.get_item(idx)?.getattr("content")?;
    tokens.py().import("html")?.call_method1("escape", (text,))
}

#[pyfunction]
fn chat_render_html(py: Python<'_>, markdown_text: &str) -> PyResult<String> {
    let parser = markdown_parser(py, Some(obj!(py,"html"=>false)))?
        .call_method1("enable", ("table",))?
        .call_method1("enable", ("strikethrough",))?;
    let rules = parser.getattr("renderer")?.getattr("rules")?;
    rules.set_item("image", wrap_pyfunction!(internal_image, py)?)?;
    let rendered = parser.call_method1("render", (markdown_text,))?;
    Ok(chat_print_html(rendered.extract()?))
}

#[pyfunction]
fn chat_safe_html(py: Python<'_>, markdown_text: &str) -> PyResult<String> {
    Ok(html_block(&chat_render_html(py, markdown_text)?))
}

#[pyfunction]
#[pyo3(signature=(text,*,markdown))]
fn chat_print_buffer(py: Python<'_>, text: &str, markdown: bool) -> PyResult<String> {
    let app = py.import("chat_exports")?;
    print_file(
        text,
        app.getattr("CSS")?.extract()?,
        markdown,
        &app.getattr("_render")?,
    )
}

#[pyfunction]
#[pyo3(signature=(snapshot,lang="ru"))]
fn chat_pdf_document(snapshot: &Dict<'_>, lang: &str) -> PyResult<String> {
    let py = snapshot.py();
    let mut out = format!(
        "<style>{}</style>",
        py.import("chat_exports")?.getattr("CSS")?
    );
    for (kind, text) in chat_export_parts(snapshot, lang)? {
        if kind == "md" {
            out.push_str(&chat_render_html(py, &text)?);
        } else {
            print_plain(&mut out, &text);
        }
    }
    Ok(html_block(&out))
}

#[pyfunction]
fn chat_pdf_tool(py: Python<'_>) -> PyResult<Obj<'_>> {
    let app = py.import("chat_exports")?;
    let path = app.getattr("Path")?;
    let configured = app
        .getattr("os")?
        .getattr("environ")?
        .call_method1("get", ("STUDIO_MD2PDF",))?;
    if configured.is_truthy()? {
        return path.call1((configured,));
    }
    let file = path
        .call1((app.getattr("__file__")?,))?
        .call_method0("resolve")?;
    let deployed = file
        .getattr("parent")?
        .getattr("parent")?
        .call_method1("joinpath", ("deploy", "md2pdf.py"))?;
    if deployed.call_method0("is_file")?.is_truthy()? {
        return Ok(deployed);
    }
    path.call_method0("home")?
        .call_method1("joinpath", (".claude", "bin", "md2pdf.py"))
}

#[pyfunction]
fn chat_clean_print_dirs(py: Python<'_>) -> PyResult<()> {
    let app = py.import("chat_exports")?;
    chat_clean_exports(
        &app.getattr("state")?.getattr("CFG")?.getattr("tmp_dir")?,
        &app.getattr("shutil")?.getattr("rmtree")?,
    )
}

#[pyfunction]
fn chat_remove_print_dir(root: &Obj<'_>) -> PyResult<()> {
    let app = root.py().import("chat_exports")?;
    dialog_pdf_cleanup(
        root,
        &app.getattr("CLEANUP_PAUSES")?,
        &app.getattr("shutil")?.getattr("rmtree")?,
        &app.getattr("PAUSE")?,
    )
}

#[pyfunction]
#[pyo3(signature=(argv,*,timeout,**options))]
fn chat_convert_document<'py>(
    argv: &Obj<'py>,
    timeout: &Obj<'py>,
    options: Option<Dict<'py>>,
) -> PyResult<Obj<'py>> {
    let py = argv.py();
    let app = py.import("chat_exports")?;
    let cancel = app.getattr("_CANCEL_PDF")?.call_method0("get")?;
    let args = options.unwrap_or_else(|| PyDict::new(py));
    args.set_item(
        "start_new_session",
        app.getattr("os")?.getattr("name")?.eq("posix")?,
    )?;
    let manager = app
        .getattr("subprocess")?
        .call_method("Popen", (argv,), Some(&args))?;
    scope(&manager, |process| {
        chat_pdf_finished(&process, argv, timeout, &cancel)
    })
}

#[pyfunction]
#[pyo3(signature=(text,*,selection=false))]
fn chat_pdf_render<'py>(text: &Obj<'py>, selection: bool) -> PyResult<Bound<'py, PyBytes>> {
    let py = text.py();
    let app = py.import("chat_exports")?;
    let browser = if app
        .getattr("sys")?
        .getattr("platform")?
        .extract::<&str>()?
        .starts_with("linux")
    {
        app.getattr("OFFLINE_BROWSER")?
    } else {
        py.None().into_bound(py)
    };
    let tool = app.call_method0("converter")?;
    let tmp = app.getattr("state")?.getattr("CFG")?.getattr("tmp_dir")?;
    let limits = (
        app.getattr("PDF_SECONDS")?.extract()?,
        app.getattr("PDF_MAX_BYTES")?.extract()?,
    );
    dialog_render_pdf(text, selection, &tool, &tmp, &browser, limits)
}

#[pyfunction]
fn chat_export_stem(py: Python<'_>, title: &str, lang: &str) -> PyResult<String> {
    let stem = export_stem(title);
    if stem.is_empty() {
        py.import("chat_exports")?
            .call_method1("word", ("Чат", lang))?
            .extract()
    } else {
        Ok(stem)
    }
}

#[pyfunction]
fn chat_print_selection(fragment: &Obj<'_>) -> PyResult<String> {
    let app = fragment.py().import("chat_export_selection")?;
    dialog_selection_document(
        &app.call_method0("SelectionHTML")?,
        fragment,
        app.getattr("CSS")?.extract()?,
        Some(&app.getattr("HTTPException")?),
    )
}
pub(super) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(markdown_join, m)?)?;
    m.add_function(wrap_pyfunction!(markdown_parser, m)?)?;
    m.add_function(wrap_pyfunction!(chat_export_parts, m)?)?;
    m.add_function(wrap_pyfunction!(chat_export_markdown, m)?)?;
    m.add_function(wrap_pyfunction!(chat_render_html, m)?)?;
    m.add_function(wrap_pyfunction!(chat_safe_html, m)?)?;
    m.add_function(wrap_pyfunction!(chat_print_buffer, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pdf_document, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pdf_tool, m)?)?;
    m.add_function(wrap_pyfunction!(chat_clean_print_dirs, m)?)?;
    m.add_function(wrap_pyfunction!(chat_remove_print_dir, m)?)?;
    m.add_function(wrap_pyfunction!(chat_convert_document, m)?)?;
    m.add_function(wrap_pyfunction!(chat_pdf_render, m)?)?;
    m.add_function(wrap_pyfunction!(chat_export_stem, m)?)?;
    m.add_function(wrap_pyfunction!(chat_print_selection, m)?)?;
    Ok(())
}
