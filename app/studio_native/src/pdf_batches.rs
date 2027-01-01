//! План операции, сборка PDF со слоем и последовательная запись выбранных страниц.
//! Контейнер результата передаёт сервер, чтобы ограничение размера действовало при каждой записи.
use crate::document_steps::{pdf_inputs, pdf_png_names};
use crate::pages::pdf_rows;
use crate::pdf::plan_pages;
use crate::pdf_layers::{pdf_combine, pdf_overlay};
use crate::pdf_operations::{pdf_readers, pdf_selection};
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};
type Value<'py> = Bound<'py, PyAny>;
type List<'py> = Bound<'py, PyList>;
type Batch<'py> = (List<'py>, List<'py>, usize, String, Bound<'py, PyDict>);

#[pyfunction]
pub(super) fn pdf_batch<'py>(
    operation: &str,
    files: &List<'py>,
    pages: &str,
    limits: (usize, usize),
    convert: &Value<'py>,
    error: &Value<'py>,
    messages: (&str, &str, &str, &str),
) -> PyResult<Batch<'py>> {
    let py = files.py();
    if let Some(issue) = pdf_inputs(operation, files.len()) {
        return Err(PyErr::from_value(error.call1((issue,))?));
    }
    let files = if operation == "merge" {
        let Some(merged) = pdf_combine(files, convert, limits.1)? else {
            return Err(PyErr::from_value(
                error.call1(("Слишком много данных для объединения", 413))?,
            ));
        };
        merged
    } else {
        files.clone()
    };
    let (password, broken, invalid, many) = messages;
    let (readers, counts, stem) = pdf_readers(&files, error, password, broken)?;
    let total = counts[0];
    let dimensions = |index: usize| {
        let page = readers.get_item(0)?.getattr("pages")?.get_item(index)?;
        let crop = page.getattr("cropbox")?;
        Ok((
            crop.getattr("width")?.extract()?,
            crop.getattr("height")?.extract()?,
            page.getattr("rotation")?.extract()?,
        ))
    };
    let plan = match plan_pages(py, operation, counts, pages, &stem, limits.0, dimensions) {
        Err(err) if err.is_instance_of::<PyValueError>(py) => {
            let reason = err.value(py).str()?;
            let text = match reason.to_str()? {
                "pages" => invalid,
                "many" => many,
                other => other,
            };
            return Err(PyErr::from_value(error.call1((text,))?));
        }
        result => result?,
    };
    Ok((files, readers, total, stem, plan))
}

fn zip_pages<'py>(
    output: &Value<'py>,
    append: impl FnOnce(&Value<'py>) -> PyResult<()>,
) -> PyResult<Value<'py>> {
    let buffer = output.call0()?;
    let result = (|| {
        let archive = output
            .py()
            .import("zipfile")?
            .call_method1("ZipFile", (&buffer, "w"))?;
        let written = append(&archive);
        archive.call_method0("close")?;
        written?;
        buffer.call_method0("getvalue")
    })();
    buffer.call_method0("close")?;
    result
}

#[pyfunction]
pub(super) fn pdf_split_result<'py>(
    reader: &Value<'py>,
    parts: &List<'py>,
    stem: &str,
    write: &Value<'py>,
    output: &Value<'py>,
) -> PyResult<(Value<'py>, String)> {
    let render = |item: &Value<'py>| {
        let indices = PyList::empty(reader.py());
        for pair in item.get_item(1)?.try_iter()? {
            indices.append(pair?.get_item(1)?)?;
        }
        write.call1((pdf_selection(reader, &indices)?,))
    };
    if parts.len() == 1 {
        let item = parts.get_item(0)?;
        return Ok((render(&item)?, item.get_item(0)?.extract()?));
    }
    let bytes = zip_pages(output, |zip| {
        for item in parts.iter() {
            zip.call_method1("writestr", (item.get_item(0)?, render(&item)?))?;
        }
        Ok(())
    })?;
    Ok((bytes, format!("{stem}-parts.zip")))
}

#[pyfunction]
pub(super) fn pdf_png_result<'py>(
    data: &Value<'py>,
    stem: &str,
    picks: Vec<usize>,
    name: String,
    settings: (i64, bool),
    render: &Value<'py>,
    output: &Value<'py>,
) -> PyResult<(Value<'py>, String)> {
    let (dpi, single) = settings;
    let names = pdf_png_names(stem, picks);
    if single && names.len() == 1 {
        let (index, filename) = &names[0];
        return Ok((render.call1((data, *index, dpi))?, filename.clone()));
    }
    let bytes = zip_pages(output, |zip| {
        for (index, filename) in names {
            let png = render.call1((data, index, dpi))?;
            zip.call_method1("writestr", (filename, png))?;
        }
        Ok(())
    })?;
    Ok((bytes, name))
}

#[pyfunction]
fn pdf_document<'py>(
    source: &Value<'py>,
    pages: &Value<'py>,
    output: &Value<'py>,
    raster: &Value<'py>,
    settings: (i64, f64, f64, i64),
) -> PyResult<Value<'py>> {
    let py = source.py();
    let pdf = py.import("pypdf")?;
    let stream = py.import("io")?.getattr("BytesIO")?;
    let writer = pdf.call_method0("PdfWriter")?;
    let reader = if source.is_none() {
        py.None().into_bound(py)
    } else {
        pdf.call_method1("PdfReader", (stream.call1((source,))?,))?
    };
    pdf_overlay(&writer, &reader, pages, output, raster, settings)?;
    let result = if output.is_none() {
        stream.call0()?
    } else {
        output.clone()
    };
    writer.call_method1("write", (&result,))?;
    result.call_method0("getvalue")
}

#[pyfunction]
pub(super) fn pdf_table_rows<'py>(
    reader: &Value<'py>,
    picks: Vec<usize>,
    limit: usize,
    number: &Value<'py>,
    error: &Value<'py>,
) -> PyResult<List<'py>> {
    let py = reader.py();
    let settings = obj!(py, "extraction_mode"=>"layout", "layout_mode_space_vertically"=>false);
    let pages = reader.getattr("pages")?;
    let layers = picks.into_iter().map(|n| {
        let text = pages
            .get_item(n)?
            .call_method("extract_text", (), Some(&settings))?;
        Ok((n + 1, text.cast_into::<PyString>()?))
    });
    let rows = match pdf_rows(layers, limit, number) {
        Err(err) if err.is_instance_of::<PyValueError>(py) && err.value(py).str()?.eq("cells") => {
            return Err(PyErr::from_value(
                error.call1(("Слишком большая таблица, выберите меньше страниц",))?,
            ));
        }
        other => other?,
    };
    if rows.is_empty() {
        return Err(PyErr::from_value(
            error.call1(("В текстовом слое нет строк с разделёнными столбцами",))?,
        ));
    }
    Ok(rows)
}

#[pyfunction]
pub(super) fn pdf_result_type(py: Python<'_>, name: &str) -> PyResult<&'static str> {
    let path = py
        .import("pathlib")?
        .call_method1("PurePosixPath", (name,))?;
    let suffix = path.getattr("suffix")?;
    match suffix.extract::<&str>()? {
        ".zip" => Ok("application/zip"),
        ".pdf" => Ok("application/pdf"),
        ".png" => Ok("image/png"),
        ".txt" => Ok("text/plain"),
        ".xlsx" => Ok("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        unknown => Err(PyKeyError::new_err(unknown.to_owned())),
    }
}

pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pdf_batch, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_split_result, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_png_result, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_document, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_table_rows, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_result_type, m)?)?;
    Ok(())
}
