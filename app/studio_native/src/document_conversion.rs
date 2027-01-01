//! Обработчик документов, получение изображений из PDF и проверка входных изображений.
use crate::{
    delimited::{Rows, text_rows},
    document_readers::document_handler,
    document_worker::{document_job_input, document_job_output},
    file_processing::pdf_execute,
    gallery_inputs::{bomb, photo_upload, photo_upload_mask, with_image},
    pdf_batches::pdf_batch,
    pdf_layers::{pdf_bitmap, pdf_layout_pages},
    sqlite::Obj as V,
};
use pyo3::exceptions::{PyException, PyOSError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList, PyString};
type Pair<'py> = (V<'py>, V<'py>);
type Quad<'py> = (V<'py>, V<'py>, V<'py>, V<'py>);
type Settings<'a> = (i32, bool, bool, &'a str, usize, i64, bool);

// Синхронные контексты библиотек не подавляют исключений. Не держим
// блокировку PDFium во время уменьшения или кодирования готового растра.
fn managed<'py, T>(context: &V<'py>, run: impl FnOnce(&V<'py>) -> PyResult<T>) -> PyResult<T> {
    let py = context.py();
    let value = context.call_method0("__enter__")?;
    let result = run(&value);
    match &result {
        Err(e) => {
            context.call_method1("__exit__", (e.get_type(py), e.value(py), e.traceback(py)))?
        }
        Ok(_) => context.call_method1("__exit__", (py.None(), py.None(), py.None()))?,
    };
    result
}

#[pyfunction]
fn pdf_scan_count(data: &V<'_>) -> PyResult<usize> {
    let app = data.py().import("ocr_render")?;
    managed(&app.getattr("PDFIUM")?, |_| {
        pdf_count_scan(data, &app.getattr("_open")?)
    })
}

#[pyfunction]
fn pdf_render_scan<'py>(data: &V<'py>, index: &V<'py>, dpi: f64) -> PyResult<V<'py>> {
    let app = data.py().import("ocr_render")?;
    let side = app.getattr("MAX_SIDE")?.extract::<usize>()?;
    let image = managed(&app.getattr("PDFIUM")?, |_| {
        pdf_read_bitmap(
            data,
            index,
            dpi,
            side as f64,
            &app.getattr("_open")?,
            (
                app.getattr("pypdfium2")?.getattr("PdfiumError")?,
                app.getattr("ScanError")?,
            ),
            &app.getattr("BROKEN")?,
        )
    })?;
    crate::scan_images::scan_thumbnail(&image, side)
}

#[pyfunction]
fn pdf_scan_candidate(page: &V<'_>, text: &str) -> PyResult<bool> {
    let py = page.py();
    let minimum = py
        .import("ocr_render")?
        .getattr("LAYER_MIN_CHARS")?
        .extract()?;
    if crate::pages::has_layer(py, text, minimum) {
        return Ok(false);
    }
    crate::page_images::pdf_has_image(
        &page.call_method1("get", ("/Resources",))?,
        0,
        py.None().bind(py),
    )
}

#[pyfunction]
fn pdf_layout_input<'py>(data: &V<'py>, translate: bool, editor: &V<'py>) -> PyResult<V<'py>> {
    let py = data.py();
    let pdfium = py.import("pypdfium2")?;
    let app = py.import("ocr_render")?;
    let fonts = vec![
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf".to_owned(),
        "C:/Windows/Fonts/arial.ttf".to_owned(),
    ];
    managed(&app.getattr("PDFIUM")?, |_| {
        managed(&pdfium.call_method1("PdfDocument", (data,))?, |doc| {
            pdf_layout_document(
                doc,
                editor,
                translate,
                fonts,
                &py.import("documents")?.getattr("DocumentError")?,
            )
        })
    })
}

#[pyfunction]
#[pyo3(signature=(data, suffix, edit, *, rich=false))]
fn office_edit_layout<'py>(
    data: &V<'py>,
    suffix: &str,
    edit: &V<'py>,
    rich: bool,
) -> PyResult<Bound<'py, PyBytes>> {
    let py = data.py();
    let package = py
        .import("office_tools")?
        .call_method1("package", (data,))?;
    managed(&package, |archive| {
        crate::file_packages::office_zip_edit(
            archive,
            suffix,
            rich,
            edit,
            py.import("documents")?.getattr("W")?.extract()?,
        )
    })
}

#[pyfunction]
fn pdf_save_writer<'py>(writer: &V<'py>) -> PyResult<V<'py>> {
    let app = writer.py().import("pdf_tools")?;
    managed(&app.call_method0("_Output")?, |out| {
        writer.call_method1("write", (out,))?;
        out.call_method0("getvalue")
    })
}

#[pyfunction]
fn pdf_export_tables<'py>(reader: &V<'py>, picks: Vec<usize>) -> PyResult<V<'py>> {
    let py = reader.py();
    let office = py.import("office_tools")?;
    let rows = crate::pdf_batches::pdf_table_rows(
        reader,
        picks,
        office.getattr("MAX_CELLS")?.extract()?,
        &py.import("table_analysis")?.getattr("number")?,
        &py.import("pdf_tools")?.getattr("PdfToolError")?,
    )?;
    office.call_method1("spreadsheet", (rows,))
}

#[pyfunction]
fn pdf_spread_request<'py>(
    source: &V<'py>,
    reader: &V<'py>,
    right_first: bool,
    picks: &V<'py>,
) -> PyResult<V<'py>> {
    let py = reader.py();
    let app = py.import("pdf_tools")?;
    let output = app.getattr("_Output")?;
    let data = managed(&output.call0()?, |out| {
        let pages = app.getattr("core")?.call_method1(
            "PdfSpreads",
            (
                reader.getattr("pages")?,
                picks,
                right_first,
                app.getattr("_write")?,
            ),
        )?;
        app.getattr("ocr_pdf")?.call_method(
            "build",
            (source, pages),
            Some(&obj!(py, "output"=>out)),
        )
    })?;
    output.call_method1("check_size", (data.len()?,))?;
    Ok(data)
}

fn image_warnings<'py, T>(app: &V<'py>, run: impl FnOnce() -> PyResult<T>) -> PyResult<T> {
    let warnings = app.getattr("warnings")?;
    managed(&warnings.call_method0("catch_warnings")?, |_| {
        let warning = app.getattr("Image")?.getattr("DecompressionBombWarning")?;
        warnings.call_method1("simplefilter", ("error", warning))?;
        run()
    })
}

#[pyfunction]
fn image_upload_normalize<'py>(raw: &V<'py>, max_pixels: u64, fit: bool) -> PyResult<V<'py>> {
    let app = raw.py().import("image_upload")?;
    image_warnings(&app, || {
        image_normalized(
            raw,
            max_pixels,
            fit,
            app.getattr("MAX_PIXELS")?.extract()?,
            &app.getattr("ImageOps")?.getattr("exif_transpose")?,
            &app.getattr("UploadError")?,
        )
    })
}

#[pyfunction]
fn image_upload_mask<'py>(raw: &V<'py>, source: &V<'py>) -> PyResult<V<'py>> {
    let app = raw.py().import("image_upload")?;
    image_warnings(&app, || {
        image_mask_input(
            raw,
            source,
            &app.getattr("image_size")?,
            &app.getattr("UploadError")?,
        )
    })
}

#[pyfunction]
pub(super) fn document_child_request<'py>(
    stream: &V<'py>,
    documents: &V<'py>,
    response: &V<'py>,
) -> PyResult<(Vec<u8>, V<'py>)> {
    let py = stream.py();
    let (kind, args) =
        document_job_input(&stream.call_method0("readline")?, &stream.getattr("read")?)?;
    let execute = || {
        let (module, handler) = document_handler(&kind)?;
        let provider = if module == "documents" {
            documents.clone()
        } else {
            py.import(module)?.into_any()
        };
        let result = provider.call_method1(handler, args)?;
        document_job_output(&kind, &result, response)
    };
    match execute() {
        Err(e) if e.is_instance_of::<PyException>(py) && e.value(py).hasattr("status")? => {
            document_job_output("error", e.value(py), response)
        }
        other => other,
    }
}

#[pyfunction]
fn pdf_open_scan<'py>(
    data: &V<'py>,
    pdfium: &V<'py>,
    password: &V<'py>,
    error: &V<'py>,
    messages: Pair<'py>,
) -> PyResult<V<'py>> {
    let py = data.py();
    match pdfium.call_method1("PdfDocument", (data,)) {
        Err(e) if e.is_instance(py, &pdfium.getattr("PdfiumError")?) => {
            let words = if e.value(py).getattr("err_code")?.eq(password)? {
                messages.0
            } else {
                messages.1
            };
            Err(PyErr::from_value(error.call1((words,))?))
        }
        other => other,
    }
}

#[pyfunction]
fn pdf_count_scan(data: &V<'_>, open_pdf: &V<'_>) -> PyResult<usize> {
    let pdf = open_pdf.call1((data,))?;
    let count = pdf.len();
    pdf.call_method0("close")?;
    count
}

#[pyfunction]
fn pdf_read_bitmap<'py>(
    data: &V<'py>,
    index: &V<'py>,
    dpi: f64,
    maximum: f64,
    open_pdf: &V<'py>,
    errors: Pair<'py>,
    broken: &V<'py>,
) -> PyResult<V<'py>> {
    let py = data.py();
    let pdf = open_pdf.call1((data,))?;
    let image = pdf_bitmap(&pdf, index, dpi, maximum);
    pdf.call_method0("close")?;
    match image {
        Err(e) if !e.is_instance(py, &errors.0) => Err(e),
        Ok(Some(image)) => Ok(image),
        _ => Err(PyErr::from_value(errors.1.call1((broken,))?)),
    }
}

#[pyfunction]
fn pdf_layout_document<'py>(
    doc: &V<'py>,
    editor: &V<'py>,
    translate: bool,
    fonts: Vec<String>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let py = doc.py();
    let metrics = py.import("reportlab.pdfbase.pdfmetrics")?;
    let reader = py.import("reportlab.lib.utils")?.getattr("ImageReader")?;
    let output = py.import("io")?.call_method0("BytesIO")?;
    let canvas = if translate {
        let font = fonts
            .into_iter()
            .find(|f| std::path::Path::new(f).is_file())
            .unwrap_or_else(|| "Vera.ttf".to_owned());
        let face = py
            .import("reportlab.pdfbase.ttfonts")?
            .call_method1("TTFont", ("Studio", font))?;
        metrics.call_method1("registerFont", (face,))?;
        py.import("reportlab.pdfgen.canvas")?
            .call_method1("Canvas", (&output,))?
    } else {
        py.None().into_bound(py)
    };
    match pdf_layout_pages(
        doc,
        editor,
        &canvas,
        &reader,
        &metrics.getattr("stringWidth")?,
    ) {
        Err(e) if e.is_instance_of::<PyValueError>(py) && !e.is_instance(py, error) => {
            return Err(PyErr::from_value(error.call1((e.value(py).str()?,))?));
        }
        other => other?,
    }
    output.call_method0("getvalue")
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn pdf_dispatch<'py>(
    operation: &str,
    files: &Bound<'py, PyList>,
    pages: &str,
    limits: (usize, usize),
    actions: Pair<'py>,
    settings: Settings<'_>,
    encoders: Quad<'py>,
    layers: Pair<'py>,
    error: &V<'py>,
    messages: (&str, &str, &str, &str),
) -> PyResult<V<'py>> {
    let (merge, preview) = actions;
    let batch = pdf_batch(operation, files, pages, limits, &merge, error, messages)?;
    if !preview.is_none() {
        return preview.call1((operation, batch.0, batch.4, settings.1, settings.0));
    }
    pdf_execute(operation, batch, settings, encoders, layers, error)
}

#[pyfunction]
fn office_csv_rows<'a>(text: &'a str, delimiter: &V<'_>, error: &V<'_>) -> PyResult<Rows<'a>> {
    let py = delimiter.py();
    let csv = py.import("csv")?;
    let delimiter = if delimiter.is_instance_of::<PyString>() {
        delimiter.extract::<&str>()?
    } else {
        ""
    };
    match text_rows(
        py,
        text,
        delimiter,
        csv.call_method0("field_size_limit")?.extract()?,
    ) {
        Err(e) if e.is_instance(py, &csv.getattr("Error")?) => Err(PyErr::from_value(
            error.call1(("проверьте разделитель и число столбцов в каждой строке",))?,
        )),
        Err(e) if e.is_instance_of::<PyValueError>(py) => {
            Err(PyErr::from_value(error.call1((e.value(py).str()?,))?))
        }
        result => result,
    }
}

#[pyfunction]
pub(super) fn office_sheet_books<'py>(
    data: &V<'py>,
    check_formulas: bool,
    load: &V<'py>,
) -> PyResult<Pair<'py>> {
    let py = data.py();
    let bytes = py.import("io")?.getattr("BytesIO")?;
    let options = obj!(py,"read_only"=>true,"data_only"=>true,"keep_links"=>false);
    let book = load.call((bytes.call1((data,))?,), Some(&options))?;
    if !check_formulas {
        return Ok((book, py.None().into_bound(py)));
    }
    let formulas = || {
        options.del_item("data_only")?;
        load.call((bytes.call1((data,))?,), Some(&options))
    };
    match formulas() {
        Ok(other) => Ok((book, other)),
        Err(e) => {
            book.call_method0("close")?;
            Err(e)
        }
    }
}

#[pyfunction]
fn office_read_budget<'py>(archive: &V<'py>, name: &V<'py>, read: &V<'py>) -> PyResult<V<'py>> {
    let remaining = archive.getattr("remaining")?;
    let raw = read.call1((archive, name, &remaining))?;
    archive.setattr("remaining", archive.getattr("remaining")?.sub(raw.len()?)?)?;
    Ok(raw)
}

#[pyfunction]
pub(super) fn office_find_converter<'py>(
    root: &V<'py>,
    socket: &V<'py>,
    which: &V<'py>,
    access: &V<'py>,
    execute: &V<'py>,
) -> PyResult<Option<Pair<'py>>> {
    let py = root.py();
    let launcher = which.call1(("soffice",))?;
    if !launcher.is_truthy()? {
        return Ok(None);
    }
    let binary = py
        .import("pathlib")?
        .call_method1("Path", (launcher,))?
        .call_method0("resolve")?
        .call_method1("with_name", ("soffice.bin",))?;
    if !access.call1((&binary, execute))?.is_truthy()? {
        return Ok(None);
    }
    let path = root.call_method1("joinpath", (socket,))?;
    path.call_method("unlink", (), Some(&obj!(py,"missing_ok"=>true)))?;
    Ok(Some((binary, path)))
}

#[pyfunction]
fn image_dimensions<'py>(data: &V<'py>) -> PyResult<V<'py>> {
    with_image(data, None, |image| image.getattr("size"))
}

fn image_error(py: Python<'_>, err: &PyErr) -> PyResult<bool> {
    Ok(err.is_instance_of::<PyOSError>(py)
        || err.is_instance_of::<PyValueError>(py)
        || bomb(py, err)?)
}

#[pyfunction]
fn image_normalized<'py>(
    data: &V<'py>,
    maximum: u64,
    fit: bool,
    normal: u64,
    transpose: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let limit = maximum / 1_000_000;
    let message = match photo_upload(data, maximum, fit, normal, transpose) {
        Ok(Some(image)) => return Ok(image),
        Ok(None) => format!("нужен PNG, JPEG или WebP не больше {limit} Мп"),
        Err(e) if image_error(data.py(), &e)? => {
            format!("не удалось прочитать фото: нужен PNG, JPEG или WebP до {limit} Мп")
        }
        Err(e) => return Err(e),
    };
    Err(PyErr::from_value(error.call1((message,))?))
}

#[pyfunction]
fn image_mask_input<'py>(
    raw: &V<'py>,
    source: &V<'py>,
    size: &V<'py>,
    error: &V<'py>,
) -> PyResult<V<'py>> {
    let py = raw.py();
    match photo_upload_mask(raw, source, size, error) {
        Err(e) if !e.is_instance(py, error) && image_error(py, &e)? => Err(PyErr::from_value(
            error.call1(("не удалось прочитать маску",))?,
        )),
        other => other,
    }
}
pub fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(pdf_scan_count, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_render_scan, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_scan_candidate, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_layout_input, m)?)?;
    m.add_function(wrap_pyfunction!(office_edit_layout, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_save_writer, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_export_tables, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_spread_request, m)?)?;
    m.add_function(wrap_pyfunction!(image_upload_normalize, m)?)?;
    m.add_function(wrap_pyfunction!(image_upload_mask, m)?)?;
    m.add_function(wrap_pyfunction!(document_child_request, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_open_scan, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_count_scan, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_read_bitmap, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_layout_document, m)?)?;
    m.add_function(wrap_pyfunction!(pdf_dispatch, m)?)?;
    m.add_function(wrap_pyfunction!(office_csv_rows, m)?)?;
    m.add_function(wrap_pyfunction!(office_sheet_books, m)?)?;
    m.add_function(wrap_pyfunction!(office_read_budget, m)?)?;
    m.add_function(wrap_pyfunction!(office_find_converter, m)?)?;
    m.add_function(wrap_pyfunction!(image_dimensions, m)?)?;
    m.add_function(wrap_pyfunction!(image_normalized, m)?)?;
    m.add_function(wrap_pyfunction!(image_mask_input, m)?)?;
    Ok(())
}
