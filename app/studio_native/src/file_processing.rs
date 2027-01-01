//! Выполнение локальных операций над документами в сервере и изолированном обработчике.
use crate::document_input::{joined_files, pdf_content};
use crate::document_readers::{document_text, pdf_page_layers};
use crate::document_worker::{office_reader, table_output};
use crate::editions::reading_text;
use crate::excel::sheet_text;
use crate::file_outputs::file_subtitles;
use crate::file_packages::{file_comparison, file_template, office_tab_names};
use crate::office_xml::csv_sample;
use crate::pdf::layer_text;
use crate::pdf_batches::{pdf_png_result, pdf_split_result};
use crate::pdf_operations::{pdf_describe, pdf_edit};
use crate::project_commands::file_table_preview;
use crate::templates::sheet_reports;
use pyo3::IntoPyObjectExt;
use pyo3::exceptions::{PyException, PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyInt, PyList, PyString};

type Value<'py> = Bound<'py, PyAny>;
type Dict<'py> = Bound<'py, PyDict>;
type List<'py> = Bound<'py, PyList>;
type Pair<'py> = (Value<'py>, Value<'py>);
type Adapters<'py> = (Value<'py>, Value<'py>, Value<'py>, Value<'py>);

fn checked<T>(result: PyResult<T>, error: &Value<'_>) -> PyResult<T> {
    let py = error.py();
    match result {
        Err(e) if e.is_instance_of::<PyValueError>(py) && !e.matches(py, error)? => {
            Err(PyErr::from_value(error.call1((e.value(py).str()?,))?))
        }
        other => other,
    }
}

#[pyfunction]
pub(super) fn document_pages<'py>(
    data: &Value<'py>,
    reader: &Value<'py>,
    probe: &Value<'py>,
    limit: usize,
    threshold: Option<usize>,
    scans: bool,
) -> PyResult<Option<List<'py>>> {
    let stream = data.py().import("io")?.call_method1("BytesIO", (data,))?;
    let pages = reader.call1((stream,))?.getattr("pages")?;
    if probe.is_none() {
        pdf_page_layers(&pages, limit, threshold, scans)
    } else {
        pdf_content(&pages, probe, limit)
    }
}

#[pyfunction]
pub(super) fn document_parse<'py>(
    reader: &str,
    data: &Value<'py>,
    suffix: &str,
    handlers: Adapters<'py>,
    limit: usize,
    error: &Value<'py>,
    messages: (&str, &str, &str),
) -> PyResult<Value<'py>> {
    let (office, pdf, docx, plain) = handlers;
    let (broken, scan, too_long) = messages;
    let py = data.py();
    let value = match reader {
        "office" => match office.call1((suffix, data)) {
            Err(e) if e.is_instance_of::<PyException>(py) && !e.matches(py, error)? => {
                return Err(PyErr::from_value(error.call1((broken,))?));
            }
            result => result?,
        },
        "pdf" => pdf.call1((data,))?,
        "docx" => docx.call1((data,))?,
        _ => plain.call1((data,))?,
    };
    document_text(reader, &value, limit, error, scan, too_long)
}

#[pyfunction]
fn office_reading(
    name: &Value<'_>,
    data: &Value<'_>,
    opts: &Dict<'_>,
    documents: &Value<'_>,
    office: &Value<'_>,
    handlers: (Value<'_>, Value<'_>, Value<'_>),
) -> PyResult<String> {
    let py = name.py();
    let (word, slides, metadata) = handlers;
    let error = documents.getattr("DocumentError")?;
    let (suffix, first) = office_reader(name, opts, &error)?;
    let text = match (suffix.as_str(), first) {
        (".docx", _) => word.call1((
            data,
            opts.call_method1("get", ("annotations",))?.is_truthy()?,
        ))?,
        (".pptx", _) => {
            PyString::new(py, "\n\n").call_method1("join", (slides.call1((data,))?,))?
        }
        (".xlsx", Some(n)) => {
            let rows =
                office.call_method("sheet_rows", (data,), Some(&obj!(py,"all_sheets"=>true)))?;
            sheet_text(&rows, Some(n))?.into_bound_py_any(py)?
        }
        (_, Some(n)) => {
            let rows =
                office.call_method1("text_rows", (documents.call_method1("_plain", (data,))?,))?;
            csv_sample(&rows, n)?.into_bound_py_any(py)?
        }
        _ => documents.call_method1("extract", (name, data))?,
    };
    let meta = if matches!(suffix.as_str(), ".epub" | ".fb2") {
        metadata.call1((suffix, data))?.extract::<String>()?
    } else {
        String::new()
    };
    let maximum = documents.getattr("TEXT_MAX_CHARS")?.extract::<i64>()?;
    let requested = opts.call_method1("get", ("max_chars",))?;
    let limit = if requested.is_truthy()? {
        py.get_type::<PyInt>().call1((requested,))?.extract::<i64>()
    } else {
        Ok(maximum)
    };
    let djvu = opts.call_method1("get", ("djvu",))?.is_truthy()?;
    match limit.and_then(|n| reading_text(text.extract()?, &meta, djvu, n, maximum)) {
        Err(e)
            if e.is_instance_of::<PyValueError>(py) || e.is_instance_of::<PyOverflowError>(py) =>
        {
            Err(PyErr::from_value(
                error.call1(("проверьте предел символов",))?,
            ))
        }
        result => result,
    }
}

#[pyfunction]
fn table_filter_request<'py>(filters: &Value<'py>, width: usize) -> PyResult<Value<'py>> {
    let py = filters.py();
    let app = py.import("table_analysis")?;
    let conditions = crate::analysis::table_conditions(filters, width, &app.getattr("number")?);
    checked(conditions, &app.getattr("Error")?)?.into_bound_py_any(py)
}

#[pyfunction]
fn table_input_rows<'py>(text: &Value<'py>, delimiter: &Value<'py>) -> PyResult<Value<'py>> {
    let app = text.py().import("table_analysis")?;
    let office = app.getattr("office")?;
    let result = crate::document_worker::table_objects(
        text,
        delimiter,
        office.getattr("MAX_CELLS")?.extract()?,
    );
    if let Some(rows) = checked(result, &app.getattr("Error")?)? {
        return Ok(rows.into_any());
    }
    office.call_method1("text_rows", (text, delimiter))
}

#[pyfunction]
fn table_aggregate_request<'py>(values: &List<'py>, operation: &str) -> PyResult<Value<'py>> {
    let py = values.py();
    let app = py.import("table_analysis")?;
    let result = crate::reports::aggregate(py, values, operation, &app.getattr("number")?);
    checked(result, &app.getattr("Error")?)
}

#[pyfunction]
fn table_index_request<'py>(text: &str, opts: &Value<'py>) -> PyResult<Dict<'py>> {
    let py = opts.py();
    let app = py.import("table_analysis")?;
    let result = crate::analysis::indexed_sheet(py, text, opts, &app.getattr("number")?);
    checked(result, &app.getattr("Error")?)
}

#[pyfunction]
fn report_download<'py>(files: &Value<'py>) -> PyResult<Value<'py>> {
    files
        .py()
        .import("file_tools")?
        .call_method1("collection", (files,))
}

#[pyfunction]
#[pyo3(signature=(data, suffix, opts, inspect=false))]
fn table_analysis_request<'py>(
    data: &Value<'py>,
    suffix: &str,
    opts: &Dict<'py>,
    inspect: bool,
) -> PyResult<Value<'py>> {
    let py = data.py();
    let app = py.import("table_analysis")?;
    office_report(
        data,
        suffix,
        opts,
        inspect,
        &app.getattr("office")?,
        &app.getattr("documents")?,
        (
            app.getattr("number")?,
            wrap_pyfunction!(report_download, py)?.into_any(),
        ),
    )
}

#[pyfunction]
fn office_report<'py>(
    data: &Value<'py>,
    suffix: &str,
    opts: &Dict<'py>,
    inspect: bool,
    office: &Value<'py>,
    documents: &Value<'py>,
    callbacks: Pair<'py>,
) -> PyResult<Value<'py>> {
    let py = data.py();
    let (number, collection) = callbacks;
    let error = documents.getattr("DocumentError")?;
    let maximum = office.getattr("MAX_CELLS")?.extract()?;
    let sheet = opts.call_method1("get", ("sheet", ""))?.str()?;
    let workbook = !matches!(suffix, ".csv" | ".tsv");
    if inspect && opts.call_method1("get", ("all_sheets",))?.is_truthy()? && workbook {
        let options = obj!(py,"all_sheets"=>true,"check_formulas"=>true);
        let rows = checked(
            office.call_method("sheet_rows", (data,), Some(&options)),
            &error,
        )?;
        return checked(sheet_reports(&rows, maximum, &number), &error).map(Bound::into_any);
    }
    let rows = if workbook {
        office.call_method(
            "sheet_rows",
            (data, sheet),
            Some(&obj!(py,"check_formulas"=>true)),
        )
    } else {
        office.call_method1(
            "text_rows",
            (
                documents.call_method1("_plain", (data,))?,
                opts.call_method1("get", ("delimiter",))?,
            ),
        )
    };
    let values = checked(rows, &error)?;
    let (summary, output) = checked(
        table_output(&values, workbook, opts, inspect, maximum, &number),
        &error,
    )?;
    let Some(output) = output else {
        return Ok(summary.into_any());
    };
    let body = office.call_method("spreadsheet", (), Some(&output))?;
    if !opts.call_method1("get", ("summary",))?.is_truthy()? {
        return Ok(body);
    }
    let report = collection.call1((PyList::new(py, [("report.xlsx", body)])?,))?;
    report.call_method1("update", (summary,))?;
    Ok(report)
}

fn file_result<'py>(name: &str, value: Value<'py>) -> PyResult<Value<'py>> {
    if value.is_instance_of::<PyDict>() {
        return Ok(value);
    }
    let py = value.py();
    (name, value).into_bound_py_any(py)
}

#[pyfunction]
pub(super) fn file_dispatch<'py>(
    workflow: (&str, &str, Value<'py>),
    files: &List<'py>,
    opts: &Dict<'py>,
    readers: Adapters<'py>,
    writers: Adapters<'py>,
    collection: &Value<'py>,
) -> PyResult<Value<'py>> {
    let py = files.py();
    let (action, suffix, sheet) = workflow;
    let (documents, office, book, tables) = readers;
    let (merge, fill, minutes, docx) = writers;
    let first = files.get_item(0)?;
    let name = first.get_item(0)?;
    let data = first.get_item(1)?;
    let error = documents.getattr("DocumentError")?;
    let other_text = || {
        let second = files.get_item(1)?;
        documents.call_method1("extract", (second.get_item(0)?, second.get_item(1)?))
    };
    match action {
        "djvu_layer" => file_result(
            "document.pdf",
            book.call_method1("djvu_pdf", (data, files.get_item(1)?.get_item(1)?))?,
        ),
        "pack" => file_result("files.zip", office.call_method1("packed", (files,))?),
        "write" => {
            let unreadable = documents.getattr("UNREADABLE_TEXT")?;
            let threshold = documents.getattr("UTF16_ZEROS")?.extract()?;
            let body = checked(
                joined_files(files.extract()?, threshold, 16 << 20, unreadable.extract()?),
                &error,
            )?;
            file_result("text.txt", PyBytes::new(py, &body).into_any())
        }
        "unpack" => collection.call1((office.call_method1("unpack", (name, data))?,)),
        "mail" => {
            let (text, attachments): Pair = office.call_method1("mail", (name, data))?.extract()?;
            if attachments.is_truthy()? {
                collection.call1((attachments, text))
            } else {
                Ok(obj!(py,"text"=>text).into_any())
            }
        }
        "sheets" => {
            Ok(office_tab_names(suffix, &data, &office.getattr("workbook_data")?)?.into_any())
        }
        "report" | "inspect" => {
            let inspect = obj!(py,"inspect"=>action=="inspect");
            file_result(
                "report.xlsx",
                tables.call_method("analyze", (data, suffix, opts), Some(&inspect))?,
            )
        }
        "merge" => file_result(
            "documents.zip",
            merge.call1((
                data,
                files.get_item(1)?,
                sheet,
                opts.call_method1("get", ("pattern",))?,
            ))?,
        ),
        "fill" => {
            let text = if files.len() > 1 {
                other_text()?
            } else {
                PyString::new(py, "").into_any()
            };
            file_result(
                "minutes.docx",
                file_template(&data, text.extract()?, opts, &fill, &error)?,
            )
        }
        "subtitles" => {
            let plain = documents.call_method1("_plain", (data,))?;
            file_result(
                "subtitles.srt",
                file_subtitles(plain.extract()?, suffix, opts, collection, &error)?,
            )
        }
        "converter" => Ok(py.None().into_bound(py)),
        "extract" => Ok(obj!(py,"text"=>book.call_method1("read",(name,data,opts))?).into_any()),
        _ => {
            let text = documents.call_method1("extract", (name, data))?;
            match action {
                "minutes" => {
                    let kind = opts.call_method1("get", ("minutes_kind", "meeting"))?;
                    let mark = opts.call_method1("get", ("mark", "none"))?;
                    collection.call1((minutes.call1((text, kind, mark))?,))
                }
                "compare" => file_result(
                    "changes.docx",
                    file_comparison(
                        &text,
                        &other_text()?,
                        opts,
                        &office.getattr("redline")?,
                        collection,
                    )?,
                ),
                "slides" => file_result(
                    "presentation.pptx",
                    office.call_method1(
                        "slides",
                        (
                            text,
                            opts.call_method1("get", ("title", ""))?,
                            files.get_slice(1, files.len()),
                        ),
                    )?,
                ),
                "table" => {
                    let rows = tables.call_method1(
                        "input_rows",
                        (text, opts.call_method1("get", ("delimiter",))?),
                    )?;
                    if opts.call_method1("get", ("preview",))?.is_truthy()? {
                        return Ok(file_table_preview(rows.cast()?)?.into_any());
                    }
                    file_result(
                        "table.xlsx",
                        office.call_method(
                            "spreadsheet",
                            (rows,),
                            Some(&obj!(py,"title"=>sheet)),
                        )?,
                    )
                }
                "convert_docx" => file_result(
                    "document.docx",
                    docx.call((text, ""), Some(&obj!(py,"markdown"=>false)))?,
                ),
                "convert_txt" => file_result("document.txt", text.call_method0("encode")?),
                _ => Err(PyErr::from_value(
                    error.call1(("эта пара форматов недоступна",))?,
                )),
            }
        }
    }
}

type Batch<'py> = (List<'py>, List<'py>, usize, String, Dict<'py>);
type Settings<'a> = (i32, bool, bool, &'a str, usize, i64, bool);

#[pyfunction]
pub(super) fn pdf_execute<'py>(
    operation: &str,
    batch: Batch<'py>,
    settings: Settings<'_>,
    encoders: Adapters<'py>,
    layers: Pair<'py>,
    error: &Value<'py>,
) -> PyResult<Value<'py>> {
    let (files, readers, total, stem, plan) = batch;
    let (angle, right_first, details, quality, max_chars, dpi, single) = settings;
    let (write, output, tables, spread) = encoders;
    let (layer_pages, render_page) = layers;
    let py = files.py();
    let picks = plan.as_any().get_item("picks")?;
    let parts = plan.as_any().get_item("parts")?;
    let name = parts.get_item(0)?.get_item(0)?;
    let reader = readers.get_item(0)?;
    let data = files.get_item(0)?.get_item(1)?;
    let result = match operation {
        "info" => {
            return Ok(pdf_describe(
                &reader,
                layer_pages.call1((&data,))?.extract()?,
                data.len()?,
                details,
            )?
            .into_any());
        }
        "tables" => tables.call1((reader, picks))?,
        "text" => {
            let layer = layer_pages.call1((data,))?;
            checked(layer_text(&layer, picks.extract()?, max_chars), error)?.into_any()
        }
        "split" => {
            return pdf_split_result(&reader, parts.cast()?, &stem, &write, &output)?
                .into_bound_py_any(py);
        }
        "png" => {
            return pdf_png_result(
                &data,
                &stem,
                picks.extract()?,
                name.extract()?,
                (dpi, single),
                &render_page,
                &output,
            )?
            .into_bound_py_any(py);
        }
        "spread" => {
            let original = (picks.len()? < total).then_some(data);
            spread.call1((original, reader, right_first, picks))?
        }
        _ => pdf_edit(operation, &readers, &plan, angle, quality, &data, &write)?,
    };
    (result, name).into_bound_py_any(py)
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(document_pages, m)?)?;
    m.add_function(wrap_pyfunction!(document_parse, m)?)?;
    m.add_function(wrap_pyfunction!(office_reading, m)?)?;
    m.add_function(wrap_pyfunction!(office_report, m)?)?;
    m.add_function(wrap_pyfunction!(table_filter_request, m)?)?;
    m.add_function(wrap_pyfunction!(table_input_rows, m)?)?;
    m.add_function(wrap_pyfunction!(table_aggregate_request, m)?)?;
    m.add_function(wrap_pyfunction!(table_index_request, m)?)?;
    m.add_function(wrap_pyfunction!(table_analysis_request, m)?)?;
    m.add_function(wrap_pyfunction!(file_dispatch, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_execute, m)?)?;
    Ok(())
}
