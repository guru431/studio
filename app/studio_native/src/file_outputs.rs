//! Операции диалога файлов. Сохраняем документ в памяти и отдаём готовые байты за один вызов.
use crate::agent_json::json_bytes;
use crate::document_input::vtt_to_srt;
use crate::file_api::python_inputs;
use crate::layout_editor::{fill_nodes, filled_document};
use crate::office::{sheet_plan, slide_plan};
use crate::office_packages::{checked, office_sheet, office_slides};
use crate::revisions::revision_xml;
use crate::subtitles::{readability, reflow_subtitles, subtitle_cues};
use crate::templates::merge_name;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PySet, PySlice};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;

fn save<'py>(document: &Value<'py>) -> PyResult<Value<'py>> {
    let output = document.py().import("io")?.call_method0("BytesIO")?;
    document.call_method1("save", (&output,))?;
    output.call_method0("getvalue")
}

#[pyfunction]
fn document_cues<'py>(py: Python<'py>, text: &str, vtt: bool) -> PyResult<Value<'py>> {
    let result = subtitle_cues(text, vtt, &py.import("html")?.getattr("unescape")?);
    let cues = checked(result, &py.import("documents")?.getattr("DocumentError")?)?;
    Ok(PyList::new(py, cues)?.into_any())
}

#[pyfunction]
fn document_vtt(py: Python<'_>, text: &str) -> PyResult<String> {
    let result = vtt_to_srt(text, &py.import("html")?.getattr("unescape")?);
    checked(result, &py.import("documents")?.getattr("DocumentError")?)
}

#[pyfunction]
fn document_readability(
    py: Python<'_>,
    text: &str,
) -> PyResult<std::collections::HashMap<&'static str, usize>> {
    let result = readability(text, &py.import("html")?.getattr("unescape")?);
    checked(result, &py.import("documents")?.getattr("DocumentError")?)
}

#[pyfunction]
#[pyo3(signature=(text, width=42, *, vtt=false, reflow=false))]
fn document_subtitles(
    py: Python<'_>,
    text: &str,
    width: i64,
    vtt: bool,
    reflow: bool,
) -> PyResult<String> {
    let result = reflow_subtitles(
        text,
        width,
        vtt,
        reflow,
        &py.import("html")?.getattr("unescape")?,
        &py.import("textwrap")?.getattr("wrap")?,
    );
    checked(result, &py.import("documents")?.getattr("DocumentError")?)
}

#[pyfunction]
fn office_workbook<'py>(
    rows: &Value<'py>,
    chart: &Value<'py>,
    first_value: usize,
    title: &str,
    settings: &Value<'py>,
    maximum: usize,
    error: &Value<'py>,
) -> PyResult<Value<'py>> {
    let book = rows.py().import("openpyxl")?.call_method0("Workbook")?;
    let (rows, widths) = checked(sheet_plan(rows, title, maximum), error)?;
    office_sheet(&book, &rows, widths, chart, first_value, title, settings)?;
    save(&book)
}

#[pyfunction]
fn office_presentation<'py>(
    text: &str,
    heading: &str,
    images: &Value<'py>,
    picture: &Value<'py>,
    maximum: usize,
    error: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = images.py();
    let deck = py.import("pptx")?.call_method0("Presentation")?;
    let available = py
        .get_type::<PyDict>()
        .call1((images,))?
        .cast_into::<PyDict>()?;
    if images.len()? != available.len() {
        return Err(PyErr::from_value(
            error.call1(("укажите разные имена иллюстраций",))?,
        ));
    }
    let wrap = py.import("textwrap")?.getattr("wrap")?;
    let plan = checked(slide_plan(text, heading, &available, &wrap), error)?;
    office_slides(
        &deck,
        PyList::new(py, plan)?.as_any(),
        &available,
        picture,
        maximum,
        error,
    )?;
    save(&deck)
}

type Redline<'py> = (Value<'py>, usize, Vec<Vec<String>>);
#[pyfunction]
fn office_revisions<'py>(before: &str, after: &str, error: &Value<'py>) -> PyResult<Redline<'py>> {
    let py = error.py();
    let (body, count, pairs) = match revision_xml(py, before, after) {
        Err(err)
            if err.is_instance_of::<PyValueError>(py)
                && !err.value(py).str()?.eq("недопустимый знак XML") =>
        {
            return Err(PyErr::from_value(error.call1((err.value(py).str()?,))?));
        }
        other => other?,
    };
    let doc = py.import("docx")?.call_method0("Document")?;
    let nodes = py.import("docx.oxml")?.call_method1("parse_xml", (body,))?;
    let children = PyList::new(py, nodes.try_iter()?.collect::<PyResult<Vec<_>>>()?)?;
    doc.getattr("_element")?
        .getattr("body")?
        .set_item(PySlice::new(py, 0, 0, 1), children)?;
    Ok((save(&doc)?, count, pairs))
}

#[pyclass(module = "studio_native._core")]
struct TemplateWriter {
    fields: Py<PyDict>,
    found: Py<PySet>,
    preview: bool,
}

#[pymethods]
impl TemplateWriter {
    #[new]
    fn new(py: Python<'_>, fields: Py<PyDict>, preview: bool) -> PyResult<Self> {
        Ok(Self {
            fields,
            found: PySet::empty(py)?.unbind(),
            preview,
        })
    }

    fn __call__(&self, nodes: &Bound<'_, PyList>, text: &str) -> PyResult<()> {
        let py = nodes.py();
        fill_nodes(
            nodes,
            text,
            self.fields.bind(py),
            self.found.bind(py),
            self.preview,
        )
    }

    fn finish<'py>(&self, body: &Value<'py>) -> PyResult<Value<'py>> {
        let py = body.py();
        filled_document(
            self.found.bind(py),
            self.fields.bind(py),
            self.preview,
            body,
        )
    }
}

#[pyfunction]
#[pyo3(signature=(data, fields, *, preview=false))]
fn office_fill_template<'py>(
    data: &Value<'py>,
    fields: Py<PyDict>,
    preview: bool,
) -> PyResult<Value<'py>> {
    let py = data.py();
    let app = py.import("document_layout")?;
    let writer = Bound::new(py, TemplateWriter::new(py, fields, preview)?)?;
    let body = app.call_method1("office", (data, ".docx", &writer))?;
    checked(
        writer.try_borrow()?.finish(&body),
        &app.getattr("documents")?.getattr("DocumentError")?,
    )
}

// Не держим распакованные документы всей рассылки одновременно.
#[pyclass(module = "studio_native._core")]
pub(super) struct TemplateMerge {
    rows: Py<PyList>,
    template: Py<PyBytes>,
    pattern: String,
    fill: Py<PyAny>,
    index: usize,
}

#[pymethods]
impl TemplateMerge {
    #[new]
    pub(super) fn new(
        template: &Bound<'_, PyBytes>,
        rows: &Bound<'_, PyList>,
        pattern: String,
        fill: Py<PyAny>,
        maximum: usize,
        error: &Value<'_>,
    ) -> PyResult<Self> {
        if rows.len() > 1000 || rows.len().saturating_mul(template.as_bytes().len()) > maximum {
            return Err(PyErr::from_value(
                error.call1(("разделите таблицу на части",))?,
            ));
        }
        Ok(Self {
            rows: rows.clone().unbind(),
            template: template.clone().unbind(),
            pattern,
            fill,
            index: 0,
        })
    }

    fn __iter__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __next__<'py>(&mut self, py: Python<'py>) -> PyResult<Option<(String, Value<'py>)>> {
        let rows = self.rows.bind(py);
        if self.index >= rows.len() {
            return Ok(None);
        }
        let row = rows.get_item(self.index)?;
        self.index += 1;
        let name = merge_name(self.index, &row, &self.pattern)?;
        let data = self.fill.bind(py).call1((self.template.bind(py), row))?;
        Ok(Some((name, data)))
    }
}

#[pyfunction]
pub(super) fn file_subtitles<'py>(
    text: &str,
    suffix: &str,
    opts: &Dict<'py>,
    report: &Value<'py>,
    error: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = opts.py();
    let unescape = py.import("html")?.getattr("unescape")?;
    let wrap = py.import("textwrap")?.getattr("wrap")?;
    let source;
    let text = if suffix == ".vtt"
        || text
            .trim_start_matches(crate::text::space)
            .starts_with("WEBVTT")
    {
        source = checked(vtt_to_srt(text, &unescape), error)?;
        &source
    } else {
        text
    };
    let width = opts.call_method1("get", ("width", 42))?;
    let width = py.get_type::<PyInt>().call1((width,))?.extract()?;
    let result = checked(
        reflow_subtitles(text, width, false, true, &unescape, &wrap),
        error,
    )?;
    let bytes = PyBytes::new(py, result.as_bytes());
    if !opts.call_method1("get", ("summary",))?.is_truthy()? {
        return Ok(bytes.into_any());
    }
    let data = report.call1((PyList::new(py, [("subtitles.srt", bytes)])?,))?;
    data.set_item("before", checked(readability(text, &unescape), error)?)?;
    data.set_item("after", checked(readability(&result, &unescape), error)?)?;
    Ok(data)
}

#[pyfunction]
pub(super) fn file_workflow<'py>(
    action: &str,
    name: &Value<'py>,
    opts: &Dict<'py>,
    pairs: &Value<'py>,
) -> PyResult<(String, String, Value<'py>)> {
    let py = name.py();
    let suffix = py
        .import("pathlib")?
        .call_method1("PurePosixPath", (name.call_method0("lower")?,))?
        .getattr("suffix")?
        .extract::<String>()?;
    let sheet = opts.call_method1("get", ("sheet", ""))?.str()?.into_any();
    let selected = if action == "convert" {
        let target = opts.call_method1("get", ("target",))?;
        let ext = pyo3::types::PyString::new(py, ".").add(&target)?;
        if pairs.contains((&suffix, ext))? {
            "converter"
        } else {
            match target.extract::<&str>()? {
                "pptx" => "slides",
                "xlsx" => "table",
                "docx" => "convert_docx",
                "txt" => "convert_txt",
                _ => "unsupported",
            }
        }
    } else if matches!(action, "converter" | "convert_docx" | "convert_txt") {
        "unsupported"
    } else {
        action
    };
    Ok((selected.into(), suffix, sheet))
}

#[pyfunction]
pub(super) fn file_upload_count(action: &str) -> usize {
    match action {
        "python" => 52,
        "pack" | "slides" => 51,
        _ => 3,
    }
}

#[pyfunction]
pub(super) fn file_action_valid(
    action: &str,
    files: &Value<'_>,
    options: &Value<'_>,
) -> PyResult<bool> {
    Ok(files.is_truthy()? && options.is_instance_of::<PyDict>() && action != "djvu_layer")
}

#[pyfunction]
pub(super) fn file_markdown(
    text: &Value<'_>,
    options: &Dict<'_>,
    maximum: usize,
    error: &Value<'_>,
) -> PyResult<bool> {
    if !text.call_method0("strip")?.is_truthy()? || text.len()? > maximum {
        return Err(PyErr::from_value(
            error.call1(("введите текст до 80 000 знаков",))?,
        ));
    }
    options.call_method1("get", ("format",))?.eq("pdf")
}

pub(crate) fn file_sheets<'py>(book: &Value<'py>) -> PyResult<Dict<'py>> {
    let mut titles = vec![];
    for tab in book.getattr("worksheets")?.try_iter()? {
        titles.push(tab?.getattr("title")?);
    }
    Ok(obj!(book.py(),"sheets"=>titles))
}

#[pyfunction]
pub(super) fn isolated_python_job<'py>(
    files: &Value<'py>,
    opts: &Dict<'py>,
    clean: &Value<'py>,
    env: &Value<'py>,
    command: &Value<'py>,
) -> PyResult<PythonJob<'py>> {
    let py = files.py();
    // Проверяем согласие до выбора образа и подготовки запуска.
    let (timeout, payload) = isolated_python_packet(files, opts, clean)?;
    let ident = py.import("uuid")?.call_method0("uuid4")?.getattr("hex")?;
    let image = env.call_method1("get", ("STUDIO_PYTHON_IMAGE", ""))?;
    let argv = command.call1((image, format!("studio-file-{ident}"), &timeout))?;
    let environment = crate::project_commands::isolated_python_env(env)?;
    Ok((argv, payload, timeout.add(15)?, environment))
}

type PythonJob<'py> = (Value<'py>, Bound<'py, PyBytes>, Value<'py>, Dict<'py>);

#[pyfunction]
fn isolated_python_packet<'py>(
    files: &Value<'py>,
    opts: &Dict<'py>,
    clean: &Value<'py>,
) -> PyResult<(Value<'py>, Bound<'py, PyBytes>)> {
    let py = files.py();
    if !opts
        .call_method1("get", ("confirmed",))?
        .is(pyo3::types::PyBool::new(py, true))
        || !files.is_truthy()?
    {
        return Err(PyValueError::new_err(()));
    }
    let (code, inputs) = python_inputs(files, clean)?;
    let source = code.call_method1("decode", ("utf-8-sig",))?;
    let data = obj!(py, "code"=>source,"files"=>inputs);
    let timeout = opts.call_method1("get", ("timeout", 60))?;
    Ok((timeout, json_bytes(&data, true, false, None, true)?))
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(document_cues, m)?)?;
    m.add_function(wrap_pyfunction!(document_vtt, m)?)?;
    m.add_function(wrap_pyfunction!(document_readability, m)?)?;
    m.add_function(wrap_pyfunction!(document_subtitles, m)?)?;
    m.add_function(wrap_pyfunction!(office_workbook, m)?)?;
    m.add_function(wrap_pyfunction!(office_presentation, m)?)?;
    m.add_function(wrap_pyfunction!(office_revisions, m)?)?;
    m.add_function(wrap_pyfunction!(file_subtitles, m)?)?;
    m.add_function(wrap_pyfunction!(file_workflow, m)?)?;
    m.add_function(wrap_pyfunction!(file_upload_count, m)?)?;
    m.add_function(wrap_pyfunction!(file_action_valid, m)?)?;
    m.add_function(wrap_pyfunction!(file_markdown, m)?)?;
    m.add_function(wrap_pyfunction!(isolated_python_packet, m)?)?;
    m.add_function(wrap_pyfunction!(isolated_python_job, m)?)?;
    m.add_class::<TemplateWriter>()?;
    m.add_function(wrap_pyfunction!(office_fill_template, m)?)?;
    m.add_class::<TemplateMerge>()?;
    Ok(())
}
